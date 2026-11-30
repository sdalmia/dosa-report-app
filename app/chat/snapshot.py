"""Compact figures cached in memory.

A question reads this snapshot. CSVs are parsed again only when a file changes.
Replacing data/store_health/sales_pred_vs_actual_summary.json, or the daily
sales files, is enough for the next answer to see them. No code change.
"""

import json
from datetime import timedelta
from pathlib import Path

from app.access import is_owner
from app.chat.reelo_storewise import PERIOD as REELO_PERIOD
from app.chat.reelo_storewise import load_storewise
from app.food_courts import is_mall_food_court
from app.store_health.contract import load_feeds
from app.store_health.day_notes import FARIDABAD_CLOSED_FROM

_CACHE = {"stamp": None, "data": None}
_ROOT = Path(__file__).resolve().parents[2]


def summary_path():
    return _ROOT / "data" / "store_health" / "sales_pred_vs_actual_summary.json"


def _mtime(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _stamp():
    names = [
        summary_path(),
        _ROOT / "data" / "store_health" / "posist_daily.csv",
        _ROOT / "data" / "store_health" / "sales_pred_vs_actual.csv",
        _ROOT / "data" / "store_health" / "famepilot.csv",
        _ROOT / "data" / "store_health" / "mystery_audit.csv",
        _ROOT / "data" / "famepilot" / "tickets.csv",
        _ROOT / "data" / "famepilot" / "tickets_source_detail.csv",
        _ROOT / "data" / "famepilot" / "tickets_2026-11-16_to_22.csv",
        _ROOT / "data" / "store_health" / "tickets.csv",
        _ROOT / "data" / "store_health" / "tickets_source_detail.csv",
        _ROOT / "data" / "store_health" / "weekly_summary_2026-11-30.csv",
        _ROOT / "data" / "store_health" / "keka.csv",
        _ROOT / "data" / "reelo" / "reelo_storewise_latest.csv",
        _ROOT / "data" / "finance" / "grand_economics" / "summary.json",
        _ROOT / "data" / "procurement" / "procurement_summary.json",
    ]
    return tuple(_mtime(path) for path in names)


def _out_of_base(store, day):
    text = (store or "").casefold()
    if "chattarpur" in text or "gk1" in text or "gk 1" in text:
        return True
    if "faridabad" in text and day is not None and day >= FARIDABAD_CLOSED_FROM:
        return True
    return False


def procurement_path():
    return _ROOT / "data" / "procurement" / "procurement_summary.json"


def _load_procurement():
    """One file. A daily load replaces it. Every field is optional."""
    path = procurement_path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _load_summary():
    path = summary_path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _num(value):
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "").replace("%", "").replace("₹", ""))
    except (TypeError, ValueError):
        return None


def _movers(feeds):
    grouped = {}
    for (store, day), row in (feeds.get("posist") or {}).items():
        if _out_of_base(store, day):
            continue
        gross = row.get("gross")
        if gross is None:
            continue
        grouped.setdefault(store, []).append((day, float(gross)))
    found = []
    for store, points in grouped.items():
        points.sort()
        last_day, last_gross = points[-1]
        prior_day = last_day - timedelta(days=7)
        prior = next((gross for day, gross in points if day == prior_day), None)
        if prior in (None, 0):
            continue
        pct = (last_gross - prior) / prior * 100
        note = ""
        if "rosedale" in store.casefold():
            note = "Partially operational, not unexplained softness"
        found.append({
            "store": store,
            "date": last_day.isoformat(),
            "prior_date": prior_day.isoformat(),
            "gross": round(last_gross, 2),
            "prior_gross": round(prior, 2),
            "pct": round(pct, 1),
            "note": note,
        })
    found.sort(key=lambda row: row["pct"])
    return found


def _forecast_gaps(feeds, summary):
    wanted = summary.get("actuals_through") or summary.get("as_of_date")
    rows = []
    for (store, day), row in (feeds.get("calendar") or {}).items():
        if wanted and day.isoformat() != wanted:
            continue
        if _out_of_base(store, day):
            continue
        actual = _num(row.get("actual_gross"))
        mid = _num(row.get("pred_mid"))
        if actual is None or mid in (None, 0):
            continue
        gap = (actual - mid) / mid * 100
        rows.append({
            "store": store,
            "date": day.isoformat(),
            "actual": round(actual, 2),
            "mid": round(mid, 2),
            "pct": round(gap, 1),
        })
    if rows:
        rows.sort(key=lambda row: row["pct"])
        return rows
    # Deeper fallback: latest day that has both figures.
    best = {}
    for (store, day), row in (feeds.get("calendar") or {}).items():
        if _out_of_base(store, day):
            continue
        actual = _num(row.get("actual_gross"))
        mid = _num(row.get("pred_mid"))
        if actual is None or mid in (None, 0):
            continue
        current = best.get(store)
        if current is None or day > current[0]:
            best[store] = (day, actual, mid)
    built = []
    for store, (day, actual, mid) in best.items():
        built.append({
            "store": store,
            "date": day.isoformat(),
            "actual": round(actual, 2),
            "mid": round(mid, 2),
            "pct": round((actual - mid) / mid * 100, 1),
        })
    built.sort(key=lambda row: row["pct"])
    return built


def _inr_row(store, region, gross, bills, apb, mall):
    return {
        "store": store,
        "region": region or "",
        "gross": None if gross is None else round(float(gross), 2),
        "bills": None if bills is None else round(float(bills), 2),
        "apb": None if mall or apb is None else round(float(apb), 2),
        "mall_bulk": bool(mall),
    }


def _store_windows(feeds):
    """Latest day, last 7 days, and month-to-date for each open store."""
    from app.food_courts import is_mall_food_court

    grouped = {}
    regions = {}
    for (store, day), row in (feeds.get("posist") or {}).items():
        if _out_of_base(store, day):
            continue
        if row.get("gross") is None:
            continue
        grouped.setdefault(store, []).append((day, row))
        if row.get("region"):
            regions[store] = row.get("region")
    if not grouped:
        return {"latest": "", "week_start": "", "month_start": "", "latest_rows": [], "week_rows": [], "mtd_rows": []}
    latest = max(day for series in grouped.values() for day, _row in series)
    week_start = latest - timedelta(days=6)
    month_start = latest.replace(day=1)
    latest_rows = []
    week_rows = []
    mtd_rows = []
    for store, series in grouped.items():
        mall = is_mall_food_court(store)
        region = regions.get(store) or ""
        last = next((row for day, row in series if day == latest), None)
        if last is not None:
            apb = last.get("apb")
            if apb is None and last.get("bills"):
                apb = float(last["gross"]) / float(last["bills"])
            latest_rows.append(_inr_row(store, region, last.get("gross"), last.get("bills"), apb, mall))
        def total(start):
            gross = bills = 0.0
            bill_n = 0
            for day, row in series:
                if day < start or day > latest:
                    continue
                gross += float(row.get("gross") or 0)
                if row.get("bills"):
                    bills += float(row["bills"])
                    bill_n += 1
            apb = (gross / bills) if bill_n and bills and not mall else None
            return gross, bills if bill_n else None, apb
        week_gross, week_bills, week_apb = total(week_start)
        mtd_gross, mtd_bills, mtd_apb = total(month_start)
        week_rows.append(_inr_row(store, region, week_gross, week_bills, week_apb, mall))
        mtd_rows.append(_inr_row(store, region, mtd_gross, mtd_bills, mtd_apb, mall))
    latest_rows.sort(key=lambda row: row["gross"] or 0, reverse=True)
    week_rows.sort(key=lambda row: row["gross"] or 0, reverse=True)
    mtd_rows.sort(key=lambda row: row["gross"] or 0, reverse=True)
    daily_dates = [latest - timedelta(days=offset) for offset in range(13, -1, -1)]
    daily_rows = []
    for store, series in grouped.items():
        by_day = {day: row for day, row in series}
        values = []
        for day in daily_dates:
            row = by_day.get(day)
            gross = None if row is None else row.get("gross")
            values.append(None if gross is None else round(float(gross), 2))
        if any(value is not None for value in values):
            daily_rows.append({
                "store": store,
                "region": regions.get(store) or "",
                "gross": values,
            })
    daily_rows.sort(key=lambda row: row["store"].casefold())
    return {
        "latest": latest.isoformat(),
        "week_start": week_start.isoformat(),
        "month_start": month_start.isoformat(),
        "latest_rows": latest_rows,
        "week_rows": week_rows,
        "mtd_rows": mtd_rows,
        "daily_dates": [day.isoformat() for day in daily_dates],
        "daily_rows": daily_rows,
    }


def _famepilot(feeds):
    rows = []
    for store, group in (feeds.get("famepilot_by_store") or {}).items():
        if isinstance(group, dict):
            row = group
        elif isinstance(group, (list, tuple)) and group:
            row = group[-1]
        else:
            continue
        rating = _num(row.get("rating"))
        if rating is None:
            continue
        rows.append({
            "store": store,
            "rating": rating,
            "reviews": _num(row.get("review_count")),
        })
    rows.sort(key=lambda row: row["rating"])
    return rows[:8]


def _october_audit(feeds):
    """Scored October mystery-audit rows, lowest first. Names come from the store list."""
    from app.store_health.contract import is_brand_audit
    from app.store_health.stores import match_audit_store, period_sort_key

    labels = sorted({store for store, _day in (feeds.get("posist") or {})})
    october = [
        row for row in (feeds.get("audit") or [])
        if not is_brand_audit(row) and "october" in str(row.get("period") or "").casefold()
    ]
    if not october:
        return []
    latest_key = max(period_sort_key(row.get("period")) for row in october)
    rows = []
    for raw in october:
        if period_sort_key(raw.get("period")) != latest_key:
            continue
        score = _num(str(raw.get("avg_score") or "").replace("%", ""))
        if score is None:
            continue
        label = match_audit_store(raw.get("store"), labels) or (raw.get("store") or "")
        rows.append({
            "store": str(label).split("(")[0].strip() or raw.get("store"),
            "period": (raw.get("period") or "").strip(),
            "score": score,
        })
    rows.sort(key=lambda row: (row["score"], row["store"].casefold()))
    return rows


def _tickets():
    """Famepilot ticket totals. Stale is the keyword, not the age of the alert."""
    from datetime import datetime

    from app.menu_ops.tickets import IST, load_cases, ticket_directory
    from app.store_health.present import business_today

    try:
        loaded = load_cases(ticket_directory(), datetime.now(IST))
    except Exception:
        return {}
    cases = loaded.get("cases") or []
    if not cases:
        return {}

    def pack(group):
        count = len(group)
        stale = sum(1 for case in group if str(case.get("keyword") or "").casefold() == "stale")
        channels = {}
        for case in group:
            name = str(case.get("platform") or "").strip().casefold() or "other"
            bucket = channels.setdefault(name, {"tickets": 0, "stale": 0})
            bucket["tickets"] += 1
            if str(case.get("keyword") or "").casefold() == "stale":
                bucket["stale"] += 1
        return {
            "count": count,
            "stale": stale,
            "stale_share": round(stale / count * 100, 1) if count else None,
            "channels": channels,
        }

    dated = [case.get("date_time") or case.get("post_time") for case in cases]
    dated = [stamp for stamp in dated if stamp is not None]
    newest = max(dated) if dated else None
    newest_day = newest.date() if newest is not None else None
    age_days = (business_today() - newest_day).days if newest_day is not None else None
    by_store = {}
    for case in cases:
        by_store.setdefault(case.get("store") or "", []).append(case)
    stores = []
    for name, group in by_store.items():
        if not name:
            continue
        stores.append({"store": name, **pack(group)})
    stores.sort(key=lambda row: row["store"].casefold())
    return {
        "as_of": newest_day.isoformat() if newest_day else "",
        "age_days": age_days,
        "older_than_7": age_days is not None and age_days > 7,
        "coverage": "Famepilot tickets through 29 Nov 2026",
        "weekly": _weekly_ticket_rows(),
        "all": pack(cases),
        "stores": stores,
    }


def _weekly_ticket_rows():
    path = _ROOT / "data" / "store_health" / "weekly_summary_2026-11-30.csv"
    if not path.is_file():
        return []
    import csv

    with path.open(newline="", encoding="utf-8-sig") as handle:
        return [
            {
                "window": (row.get("window") or "").strip(),
                "split": (row.get("split") or "").strip(),
                "key": (row.get("key") or "").strip(),
                "tickets": (row.get("tickets") or "").strip(),
                "stale": (row.get("stale") or "").strip(),
            }
            for row in csv.DictReader(handle)
        ]


def _audit(feeds):
    rows = []
    for store, row in (feeds.get("audit_by_store") or {}).items():
        if not row:
            continue
        score = _num(str(row.get("avg_score") or "").replace("%", ""))
        if score is None:
            continue
        rows.append({
            "store": store,
            "period": (row.get("period") or "").strip(),
            "score": score,
        })
    rows.sort(key=lambda row: row["score"])
    return rows[:8]


def _finance():
    path = _ROOT / "data" / "finance" / "grand_economics" / "summary.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    cards = payload.get("cards") if isinstance(payload, dict) else None
    if not isinstance(cards, list):
        return []
    kept = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        label = str(card.get("label") or "")
        if "EBITDA" not in label:
            continue
        kept.append({
            "kicker": str(card.get("kicker") or ""),
            "value": str(card.get("value") or ""),
            "label": label,
        })
    return kept


def _aliases():
    from app.store_master import get_index

    pairs = []
    for row in get_index().rows:
        code = (row.get("posist_code") or "").strip()
        if not code:
            continue
        names = [
            row.get("posist_name"),
            row.get("display_name"),
            row.get("reelo_name"),
            row.get("famepilot_name"),
            row.get("keka_location"),
            code,
        ]
        notes = row.get("notes") or ""
        if "Known names:" in notes:
            names.extend(part.strip() for part in notes.split("Known names:", 1)[1].split("|"))
        for name in names:
            text = " ".join(str(name or "").split())
            if text:
                pairs.append((text, code, row))
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    return pairs


def _food_index():
    try:
        from app.procurement.food_cost import build_food_cost, store_key
        from app.procurement.loader import load_procurement

        view = build_food_cost(load_procurement())
    except Exception:
        return {}
    found = {}
    for store in view.get("stores") or []:
        stated = (store.get("food_cost_pct") or {}).get("value")
        found[store.get("key") or ""] = {
            "name": store.get("posist_name") or store.get("name") or "",
            "pct": stated,
            "text": (store.get("food_cost_pct") or {}).get("text") or "",
            "packaging_pct": (store.get("packaging_pct") or {}).get("text") or "",
            "total_pct": (store.get("total_pct") or {}).get("text") or "",
            "raw": (store.get("consumption") or {}).get("text") or "",
            "semi": (store.get("semi") or {}).get("text") or "",
            "other": (store.get("packaging") or {}).get("text") or "",
            "gross": (store.get("gross") or {}).get("text") or "",
            "basis": store.get("basis") or "",
            "sanity": store.get("sanity") or "",
            "city_median": (store.get("city_median") or {}).get("text") or "",
            "exclude_compare": bool(store.get("exclude_compare")),
            "period": view.get("week_label") or view.get("period_label") or "",
        }
    return found


def _one(rows, store):
    for row in rows or []:
        if row.get("store") == store:
            return row
    return None


def _dossiers(feeds, movers, forecast, reviews, audit, reelo):
    import re

    from app.procurement.food_cost import store_key

    food = _food_index()
    by_name = {}
    dossiers = {}
    aliases = []
    for name, code, master in _aliases():
        posist = (master.get("posist_name") or name).strip()
        if code not in dossiers:
            mover = _one(movers, posist)
            gap = _one(forecast, posist)
            review = _one(reviews, posist)
            audited = _one(audit, posist)
            reelo_name = (master.get("reelo_name") or "").casefold()
            reelo_row = next((row for row in reelo if row["store"].casefold() == reelo_name), None) if reelo_name else None
            hr_rows = (feeds.get("keka_by_store") or {}).get(posist)
            if isinstance(hr_rows, dict):
                hr = hr_rows
            elif isinstance(hr_rows, (list, tuple)) and hr_rows:
                hr = hr_rows[-1]
            else:
                hr = None
            food_row = food.get(store_key(posist))
            dossiers[code] = {
                "code": code,
                "name": (master.get("display_name") or posist).strip(),
                "posist": posist,
                "sales": mover,
                "forecast": gap,
                "review": review,
                "audit": audited,
                "reelo": reelo_row,
                "food": food_row,
                "hr": {
                    "lead": (hr.get("primary_lead") or "").strip(),
                    "headcount": hr.get("headcount"),
                } if isinstance(hr, dict) else None,
            }
        aliases.append((name, code))
        by_name[name.casefold()] = code
    return {"by_code": dossiers, "aliases": aliases, "_re": re}


def named_store(question, data):
    """Longest store name or code that appears in the question."""
    import re

    folded = " ".join((question or "").casefold().split())
    best = None
    for name, code in data.get("aliases") or []:
        token = " ".join(name.casefold().split())
        if len(token) < 3:
            continue
        if len(token) < 5:
            if not re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", folded):
                continue
        elif token not in folded:
            continue
        if best is None or len(token) > best[0]:
            best = (len(token), code)
    if not best:
        return None
    return (data.get("dossiers") or {}).get(best[1])


def _build():
    summary = _load_summary()
    try:
        feeds = load_feeds()
    except Exception:
        feeds = {}
    reelo = load_storewise()
    movers = _movers(feeds)
    forecast = _forecast_gaps(feeds, summary)
    reviews = _famepilot(feeds)
    audit = _audit(feeds)
    october_audit = _october_audit(feeds)
    windows = _store_windows(feeds)
    joined = _dossiers(feeds, movers, forecast, reviews, audit, reelo)
    return {
        "summary": summary,
        "movers": movers,
        "forecast": forecast,
        "reviews": reviews,
        "audit": audit,
        "october_audit": october_audit,
        "attention": {"october_audit": october_audit[:3]},
        "tickets": _tickets(),
        "finance": _finance(),
        "reelo": reelo,
        "reelo_period": REELO_PERIOD,
        "reelo_loaded": bool(reelo),
        "sales_loaded": bool(summary) or bool(feeds.get("posist")),
        "sales_windows": windows,
        "procurement": _load_procurement(),
        "dossiers": joined["by_code"],
        "aliases": joined["aliases"],
    }


def snapshot():
    """The in-memory snapshot. Rebuilt only when a source file changes."""
    stamp = _stamp()
    if _CACHE["stamp"] == stamp and _CACHE["data"] is not None:
        return _CACHE["data"]
    data = _build()
    _CACHE["stamp"] = stamp
    _CACHE["data"] = data
    return data


def reset_snapshot():
    _CACHE["stamp"] = None
    _CACHE["data"] = None


def view_for(email=None, role=None):
    """Accounts for finance or owner. HR for HR or owner. Everyone else gets ops."""
    if role is None:
        role = "owner" if is_owner(email) else "ops"
    data = snapshot()
    out = dict(data)
    dossiers = {}
    for code, row in (data.get("dossiers") or {}).items():
        copy = dict(row)
        if role not in {"owner", "hr"}:
            copy["hr"] = None
        dossiers[code] = copy
    out["dossiers"] = dossiers
    if role not in {"owner", "finance"}:
        out["finance"] = []
    out["role"] = role
    return out
