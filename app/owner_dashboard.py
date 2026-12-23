"""Owner landing figures from the store-health feeds already in the repo.

Nothing here invents a number. A missing cell stays blank and the page says
no data. Gross is Posist gross. APB is summed gross divided by summed bills.
"""

import calendar
import csv
from datetime import date, timedelta
from pathlib import Path

from markupsafe import Markup

from app.procurement import procurement_tiles
from app.store_health.contract import data_directory, load_feeds, parse_number
from app.food_courts import MALL_BILL_NOTE, is_mall_food_court
from app.store_health.day_notes import (
    OUTAGE,
    badge_for,
    badges_on,
    excluded_from_comparisons,
    is_closed_sales_row,
    is_outage_row,
    quality_note_for,
    store_closed_on,
)
from app.store_health.present import (
    POSIST_WINDOW_DAYS,
    _sum_present,
    _window_apb,
    _window_bounds,
    business_today,
    format_count,
    format_date,
    format_inr,
    format_owner_rupee,
    format_pct,
    list_stores,
)
from app.view_filters import city_region, resolve_bounds

LAKH = 100_000
LOW_BILL_DROP = -15
LOW_RATING = 4


def _rows_on(feeds, day, region=None):
    found = []
    for (_store, row_day), row in feeds["posist"].items():
        if row_day != day:
            continue
        if region and (row.get("region") or "") != region:
            continue
        found.append(row)
    return found


def _wow_rows(pairs, end, compare_day, skip_mall=False):
    rows = []
    for name, row in pairs:
        if skip_mall and is_mall_food_court(name):
            continue
        if is_closed_sales_row(row) or store_closed_on(name, row.get("date")):
            continue
        if excluded_from_comparisons(name, end) or excluded_from_comparisons(name, compare_day):
            continue
        rows.append(row)
    return rows


def _change(new, old):
    if new is None or old is None or old == 0:
        return None
    return ((float(new) - float(old)) / float(old)) * 100


def _metric(rows, field, kind):
    return _sum_present(rows, field, kind)


def _named_rows(feeds, start, end, region=None, store=None):
    keys = store.match_keys() if store is not None else None
    found = []
    for (name, day), row in feeds["posist"].items():
        if day < start or day > end:
            continue
        if region and (row.get("region") or "") != region:
            continue
        if keys is not None and name not in keys:
            continue
        found.append((name, row))
    return found


def _prior_span(start, end):
    """The comparison window. A month-to-date range uses the same days last month."""
    if start.day == 1 and (start.year, start.month) == (end.year, end.month):
        year = start.year if start.month > 1 else start.year - 1
        month = start.month - 1 if start.month > 1 else 12
        last = calendar.monthrange(year, month)[1]
        prev_start = date(year, month, 1)
        prev_end = date(year, month, min(end.day, last))
        return prev_start, prev_end, f"vs same days in {prev_start.strftime('%B')}"
    span = (end - start).days
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span)
    return prev_start, prev_end, f"vs the previous {span + 1} days"


def _extend_with_daily_sales(feeds):
    """Add store days from the daily sales files that the rolled-up file does not have yet."""
    from app.store_master import posist_code

    posist = dict(feeds.get("posist") or {})
    latest = max((day for (_name, day) in posist), default=None)
    by_code = {}
    for (name, _day), row in posist.items():
        region = row.get("region") or ""
        code = posist_code(name, region)
        if not code:
            continue
        tail = code.split("/")[-1]
        for key in {code, tail, tail.lstrip("0") or "0"}:
            by_code.setdefault(key, (name, region))
    folder = Path(__file__).resolve().parents[1] / "data" / "posist" / "daily_sales"
    if not folder.is_dir():
        return feeds
    for path in sorted(folder.glob("sales_*.csv")):
        try:
            file_day = date.fromisoformat(path.stem.replace("sales_", ""))
        except ValueError:
            continue
        if latest is not None and file_day <= latest:
            continue
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for raw in csv.DictReader(handle):
                code = (raw.get("store_code") or "").strip()
                label = (raw.get("store") or "").strip()
                day = _parse_day(raw.get("date")) or file_day
                if latest is not None and day <= latest:
                    continue
                tail = code.split("/")[-1]
                known = by_code.get(code) or by_code.get(tail) or by_code.get(tail.lstrip("0") or "0")
                name = known[0] if known else label
                region = (known[1] if known else "") or (
                    "North" if code.startswith("02/") else "East" if code.startswith("01/") or code[:1].isdigit() else ""
                )
                if not name or (name, day) in posist:
                    continue
                posist[(name, day)] = {
                    "store": name,
                    "date": day,
                    "gross": _number(raw.get("gross")),
                    "bills": _number(raw.get("bills")),
                    "region": region or None,
                    "notes": "",
                    "source": "daily-sales",
                }
    copied = dict(feeds)
    copied["posist"] = posist
    return copied


def _number(value):
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_day(value):
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _region_block(feeds, region, start, end, compare_day, store=None, label=None, compare_start=None):
    named = _named_rows(feeds, start, end, region, store)
    comparable = [(name, row) for name, row in named if not is_mall_food_court(name)]
    window_rows = [row for _name, row in named]
    comparable_rows = [row for _name, row in comparable]
    gross = _metric(window_rows, "gross", "money")
    bills = _metric(comparable_rows, "bills", "count")
    comparable_gross = _metric(comparable_rows, "gross", "money")
    apb = _window_apb(comparable_gross, bills)
    if compare_start is not None:
        prior_named = _named_rows(feeds, compare_start, compare_day, region, store)
        prior_comp = [(name, row) for name, row in prior_named if not is_mall_food_court(name)]
        latest_gross = gross
        prior_gross = _metric([row for _name, row in prior_named], "gross", "money")
        latest_bills = bills
        prior_bills = _metric([row for _name, row in prior_comp], "bills", "count")
        latest_apb = apb
        prior_apb = _window_apb(
            _metric([row for _name, row in prior_comp], "gross", "money"),
            prior_bills,
        )
    else:
        latest = _named_rows(feeds, end, end, region, store)
        prior = _named_rows(feeds, compare_day, compare_day, region, store)
        latest_gross = _metric(_wow_rows(latest, end, compare_day), "gross", "money")
        prior_gross = _metric(_wow_rows(prior, end, compare_day), "gross", "money")
        latest_bills = _metric(_wow_rows(latest, end, compare_day, skip_mall=True), "bills", "count")
        prior_bills = _metric(_wow_rows(prior, end, compare_day, skip_mall=True), "bills", "count")
        latest_apb = _window_apb(
            _metric(_wow_rows(latest, end, compare_day, skip_mall=True), "gross", "money"),
            latest_bills,
        )
        prior_apb = _window_apb(
            _metric(_wow_rows(prior, end, compare_day, skip_mall=True), "gross", "money"),
            prior_bills,
        )
    return {
        "key": region or "all",
        "label": label or region or "All",
        "gross_value": gross,
        "bills_value": bills,
        "apb_value": apb,
        "comparable_gross": comparable_gross,
        "comparable_bills": bills,
        "gross": format_owner_rupee(gross) if gross is not None else "",
        "gross_exact": format_inr(gross) if gross is not None else "",
        "bills": format_count(bills) if bills is not None else "",
        "bills_exact": "",
        "apb": format_owner_rupee(apb) if apb is not None else "",
        "apb_exact": format_inr(apb) if apb is not None else "",
        "gross_change": format_pct(_change(latest_gross, prior_gross)) if _change(latest_gross, prior_gross) is not None else "",
        "bills_change": format_pct(_change(latest_bills, prior_bills)) if _change(latest_bills, prior_bills) is not None else "",
        "apb_change": format_pct(_change(latest_apb, prior_apb)) if _change(latest_apb, prior_apb) is not None else "",
    }


def _store_rows(feeds, store, start, end):
    rows = []
    for (name, day), row in feeds["posist"].items():
        if name not in store.match_keys():
            continue
        if start <= day <= end:
            rows.append(row)
    return rows


def _store_on(feeds, store, day):
    for key in store.match_keys():
        row = feeds["posist"].get((key, day))
        if row is not None:
            return row
    return None


def _league(feeds, stores, start, end, region, low_only):
    from app.store_master import is_trading

    ranked = []
    for store in stores:
        if not is_trading(store.label):
            continue
        if region and store.region != region:
            continue
        rows = _store_rows(feeds, store, start, end)
        gross = _metric(rows, "gross", "money")
        mall = is_mall_food_court(store.label)
        bills = None if mall else _metric(rows, "bills", "count")
        apb = None if mall else _window_apb(gross, bills)
        compare = end - timedelta(days=7)
        latest = _store_on(feeds, store, end)
        prior = _store_on(feeds, store, compare)
        tagged = (
            excluded_from_comparisons(store, end)
            or excluded_from_comparisons(store, compare)
            or store_closed_on(store, end)
            or store_closed_on(store, compare)
            or is_closed_sales_row(latest)
            or is_closed_sales_row(prior)
            or is_outage_row(latest)
            or is_outage_row(prior)
            or _partially_operational(latest)
            or _partially_operational(prior)
        )
        row_badge = badge_for(store, end)
        if not row_badge and (store_closed_on(store, end) or is_closed_sales_row(latest)):
            row_badge = "Closed"
        elif not row_badge and is_outage_row(latest):
            row_badge = OUTAGE
        elif not row_badge and _partially_operational(latest):
            row_badge = "Partly open"
        latest_bills = None if mall or latest is None else latest.get("bills")
        prior_bills = None if mall or prior is None else prior.get("bills")
        bills_change = None if tagged else _change(latest_bills, prior_bills)
        low = (not mall) and bills_change is not None and bills_change <= LOW_BILL_DROP
        if low_only and not low:
            continue
        if gross is None and bills is None:
            continue
        ranked.append({
            "id": store.id,
            "label": store.label,
            "region": store.region,
            "gross_value": gross,
            "gross": format_owner_rupee(gross) if gross is not None else "",
            "gross_exact": format_inr(gross) if gross is not None else "",
            "bills_change": format_pct(bills_change) if bills_change is not None else "",
            "apb": format_owner_rupee(apb) if apb is not None else "",
            "mall_bills": mall,
            "low": low,
            "day_badge": row_badge,
        })
    ranked.sort(
        key=lambda item: (
            item["gross_value"] is None,
            -(item["gross_value"] or 0),
            item["label"].casefold(),
        )
    )
    for index, item in enumerate(ranked, start=1):
        item["rank"] = index
    return ranked


def _daily_gross(feeds, start, end):
    points = []
    day = start
    while day <= end:
        gross = _metric(_rows_on(feeds, day), "gross", "money")
        points.append({"date": day, "gross": gross})
        day += timedelta(days=1)
    return points


def _sum_band(feeds, day):
    lows, mids, highs = [], [], []
    for (_store, row_day), row in feeds["calendar"].items():
        if row_day != day:
            continue
        if row.get("pred_low") is not None:
            lows.append(row["pred_low"])
        if row.get("pred_mid") is not None:
            mids.append(row["pred_mid"])
        if row.get("pred_high") is not None:
            highs.append(row["pred_high"])
    def total(values):
        if not values:
            return None
        cents = sum(int(round(float(value) * 100)) for value in values)
        return cents / 100.0
    return total(lows), total(mids), total(highs)


def _network_file(directory):
    repo = Path(__file__).resolve().parents[1]
    candidates = [
        repo / "data" / "posist" / "sales_pred_vs_actual.csv",
        Path(directory) / "network_sales_pred_vs_actual.csv",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _read_network(path):
    import csv
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for raw in csv.DictReader(handle):
            rows.append(raw)
    return rows


def _network_by_day(path):
    """Network band in rupees. A *_L column, or a whole file of small lakhs, is converted."""
    table = _read_network(path)
    if not table:
        return {}, "no rows"
    sample = table[0]
    lakh_columns = any(name.endswith("_L") for name in sample)
    by_day = {}
    mids = []
    for raw in table:
        from app.store_health.contract import parse_date
        day = parse_date(raw.get("date"))
        if day is None:
            continue
        def take(name):
            if name + "_L" in raw and (raw.get(name + "_L") or "").strip():
                number = parse_number(raw.get(name + "_L"))
                return None if number is None else number * LAKH
            number = parse_number(raw.get(name))
            return number
        low, mid, high = take("pred_low"), take("pred_mid"), take("pred_high")
        if mid is not None:
            mids.append(mid)
        by_day[day] = (low, mid, high)
    note = path.name
    if not lakh_columns and mids and max(mids) < 500:
        scaled = {}
        for day, (low, mid, high) in by_day.items():
            scaled[day] = tuple(None if value is None else value * LAKH for value in (low, mid, high))
        by_day = scaled
        note = f"{path.name} (values under 500 read as lakhs)"
    elif lakh_columns:
        note = f"{path.name} (lakh columns)"
    return by_day, note


def _chart(feeds, directory, start, end):
    actual = {point["date"]: point["gross"] for point in _daily_gross(feeds, start, end)}
    network_path = _network_file(directory)
    band_note = "Sum of store shares in sales_pred_vs_actual.csv. A blank share is not treated as zero."
    band = {}
    if network_path is not None:
        try:
            band, band_note = _network_by_day(network_path)
            band_note = f"Network file {band_note}"
        except OSError:
            band = {}
            band_note = f"{network_path.name} could not be read"
    else:
        last_calendar = max((row_day for (_store, row_day) in feeds["calendar"]), default=None)
        stop = max(end, last_calendar) if last_calendar else end
        cursor = start
        while cursor <= stop:
            band[cursor] = _sum_band(feeds, cursor)
            cursor += timedelta(days=1)
        # _sum_band returns a tuple even when all None. Drop empty days from the domain
        # only after we know the last day that has a number.
    dates = set(actual)
    last_band = None
    window_end = end + timedelta(days=7) if end else None
    for day, values in band.items():
        if any(value is not None for value in values):
            if last_band is None or day > last_band:
                last_band = day
            if (start is None or day >= start) and (window_end is None or day <= window_end):
                dates.add(day)
    if not dates:
        return {"points": [], "source": band_note, "last_band": "", "svg": "", "spark": ""}
    first, final = min(dates), max(dates)
    points = []
    cursor = first
    while cursor <= final:
        low, mid, high = band.get(cursor, (None, None, None))
        points.append({
            "iso": cursor.isoformat(),
            "label": format_date(cursor),
            "gross": actual.get(cursor),
            "low": low,
            "mid": mid,
            "high": high,
        })
        cursor += timedelta(days=1)
    return {
        "points": points,
        "source": band_note,
        "last_band": format_date(last_band) if last_band else "",
        "svg": Markup(_svg(points)),
        "spark": _spark(points),
    }


def _spark(points):
    """A small polyline of the loaded daily gross. Empty when there is no series."""
    values = [point["gross"] for point in points if point.get("gross") is not None]
    if len(values) < 2:
        return ""
    low, high = min(values), max(values)
    span = high - low or 1
    coords = []
    last = len(values) - 1
    for index, value in enumerate(values):
        x = 2 + (96 * index / last)
        y = 24 - ((value - low) / span) * 20
        coords.append(f"{x:.1f},{y:.1f}")
    return " ".join(coords)


def _svg(points):
    nums = []
    for point in points:
        for key in ("gross", "low", "high"):
            if point[key] is not None:
                nums.append(point[key])
    if not nums:
        return ""
    lo, hi = min(nums), max(nums)
    if hi == lo:
        hi = lo + 1
    span = hi - lo
    lo = max(0.0, lo - span * 0.08)
    hi = hi + span * 0.08
    width, height = 420, 178
    pad_l, pad_r, pad_t, pad_b = 46, 12, 12, 22
    inner_w = width - pad_l - pad_r
    inner_h = height - pad_t - pad_b
    count = len(points)

    def x_at(index):
        if count == 1:
            return pad_l + inner_w / 2
        return pad_l + inner_w * index / (count - 1)

    def y_at(value):
        return pad_t + inner_h * (1 - (value - lo) / (hi - lo))

    def poly(key):
        parts = []
        for index, point in enumerate(points):
            value = point[key]
            if value is None:
                if parts:
                    parts.append(None)
                continue
            parts.append(f"{x_at(index):.1f},{y_at(value):.1f}")
        segments = []
        current = []
        for part in parts:
            if part is None:
                if len(current) > 1:
                    segments.append(" ".join(current))
                current = []
            else:
                current.append(part)
        if len(current) > 1:
            segments.append(" ".join(current))
        return segments

    band_shapes = []
    current_low = []
    current_high = []

    def flush():
        if len(current_low) < 2 or len(current_high) < 2:
            return
        forward = " ".join(current_low)
        back = " ".join(reversed(current_high))
        band_shapes.append(f"{forward} {back}")

    for index, point in enumerate(points):
        if point["low"] is None or point["high"] is None:
            flush()
            current_low = []
            current_high = []
            continue
        current_low.append(f"{x_at(index):.1f},{y_at(point['low']):.1f}")
        current_high.append(f"{x_at(index):.1f},{y_at(point['high']):.1f}")
    flush()

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Daily gross and forecast band">',
    ]
    # Horizontal gridlines and Y-axis labels
    mid_val = (lo + hi) / 2.0
    for val in (lo, mid_val, hi):
        y = y_at(val)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" class="chart-grid"></line>')
        parts.append(f'<text x="{pad_l - 6}" y="{y + 3:.1f}" text-anchor="end" class="chart-axis">{format_owner_rupee(val)}</text>')

    for shape in band_shapes:
        parts.append(f'<polygon points="{shape}" class="chart-band"></polygon>')
    for key, css in (("mid", "chart-mid"), ("gross", "chart-gross")):
        for segment in poly(key):
            parts.append(f'<polyline points="{segment}" class="{css}"></polyline>')

    # Last actual marker
    last_actual_idx = None
    for index, point in enumerate(points):
        if point.get("gross") is not None:
            last_actual_idx = index
    if last_actual_idx is not None:
        lx = x_at(last_actual_idx)
        ly = y_at(points[last_actual_idx]["gross"])
        parts.append(f'<line x1="{lx:.1f}" y1="{pad_t}" x2="{lx:.1f}" y2="{height - pad_b}" class="chart-last-line"></line>')
        parts.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.5" class="chart-dot"></circle>')

    # X-axis labels (start, mid, end)
    if points:
        parts.append(f'<text x="{pad_l}" y="{height - 5}" class="chart-label">{points[0]["label"]}</text>')
        if count >= 5:
            mid_idx = count // 2
            parts.append(f'<text x="{x_at(mid_idx):.1f}" y="{height - 5}" text-anchor="middle" class="chart-label">{points[mid_idx]["label"]}</text>')
        parts.append(f'<text x="{width - pad_r}" y="{height - 5}" text-anchor="end" class="chart-label">{points[-1]["label"]}</text>')
    parts.append("</svg>")
    return "".join(parts)

def _next_days(feeds, today):
    days = []
    for offset in range(8):
        day = today + timedelta(days=offset)
        tiers = set()
        drivers = set()
        seen = False
        for (_store, row_day), row in feeds["calendar"].items():
            if row_day != day:
                continue
            seen = True
            if row.get("tier"):
                tiers.add(row["tier"])
            if row.get("drivers"):
                drivers.add(row["drivers"])
        item = {
            "iso": day.isoformat(),
            "label": format_date(day),
            "weekday": day.strftime("%a"),
            "tier": "",
            "driver": "",
        }
        if not seen:
            days.append(item)
            continue
        if len(tiers) == 1:
            item["tier"] = next(iter(tiers))
        elif len(tiers) > 1:
            item["tier"] = "Varies by store"
        if len(drivers) == 1:
            item["driver"] = next(iter(drivers))
        elif len(drivers) > 1:
            item["driver"] = "Varies by store"
        days.append(item)
    return days


def _one_row(value):
    if isinstance(value, list):
        return value[-1] if value else None
    return value


def _rating(row):
    if not row:
        return None, None
    rating = parse_number(row.get("rating"))
    reviews = parse_number(row.get("review_count"))
    if rating is not None and reviews is not None:
        return rating, reviews
    # Fallback for newer famepilot.csv files that populate per-channel ratings/counts
    weighted_sum = 0.0
    total_reviews = 0.0
    unweighted = []
    for r_col, c_col in (
        ("google_rating", "google_reviews"),
        ("swiggy_rating", "swiggy_reviews"),
        ("zomato_rating", "zomato_reviews"),
    ):
        ch_r = parse_number(row.get(r_col))
        ch_c = parse_number(row.get(c_col))
        if ch_c is not None and ch_c > 0:
            total_reviews += ch_c
            if ch_r is not None:
                weighted_sum += ch_r * ch_c
        elif ch_r is not None:
            unweighted.append(ch_r)
    if rating is None:
        if total_reviews > 0 and weighted_sum > 0:
            rating = weighted_sum / total_reviews
        elif unweighted:
            rating = sum(unweighted) / len(unweighted)
    if reviews is None and total_reviews > 0:
        reviews = total_reviews
    return rating, reviews


def _reputation(feeds, stores):
    by_label = {store.label: store for store in stores}
    weighted_sum = 0.0
    weight = 0.0
    review_total = 0.0
    have_reviews = False
    rated = []
    for label, rows in (feeds.get("famepilot_by_store") or {}).items():
        if not rows:
            continue
        row = _one_row(rows)
        rating, reviews = _rating(row)
        if reviews is not None:
            review_total += reviews
            have_reviews = True
        if rating is None or reviews is None or reviews <= 0:
            continue
        from app.owner_names import hidden_store, public_name

        weighted_sum += rating * reviews
        weight += reviews
        if hidden_store(label):
            continue
        store = by_label.get(label)
        rated.append({
            "label": public_name(label),
            "id": store.id if store else "",
            "rating": f"{rating:.2f}",
            "reviews": format_count(reviews),
            "rating_value": rating,
        })
    rated.sort(key=lambda item: (item["rating_value"], item["label"].casefold()))
    return {
        "source": "famepilot.csv",
        "period": next(
            (
                str(_one_row(rows).get("period") or "").strip()
                for rows in (feeds.get("famepilot_by_store") or {}).values()
                if rows and str(_one_row(rows).get("period") or "").strip()
            ),
            "Latest Famepilot capture.",
        ),
        "rating": f"{weighted_sum / weight:.2f}" if weight else "",
        "rating_note": "Review-weighted. A store with no rating is left out, not scored as zero.",
        "reviews": format_count(review_total) if have_reviews else "",
        "worst": rated[:3],
    }


def _reelo(feeds):
    visits = []
    redeemed = []
    ranges = []
    skipped = 0
    for row in feeds.get("reelo") or []:
        status = (row.get("match_status") or "").strip().casefold()
        if status == "not in reelo":
            skipped += 1
            continue
        visit = parse_number(row.get("visits_last30d"))
        times = parse_number(row.get("times_rewards_redeemed"))
        if visit is not None:
            visits.append(visit)
        if times is not None:
            redeemed.append(times)
        span = (row.get("date_range") or "").strip()
        if span and span not in ranges:
            ranges.append(span)
    return {
        "source": "reelo.csv",
        "period": ranges[0] if len(ranges) == 1 else "",
        "periods": ranges,
        "visits": format_count(sum(visits)) if visits else "",
        "redeemed": format_count(sum(redeemed)) if redeemed else "",
        "not_in_reelo": skipped,
    }


def _rosedale_note(feeds):
    days = [
        day for name, day in (feeds.get("posist") or {})
        if "rosedale" in str(name).casefold()
    ]
    if not days:
        return ""
    if max(days) >= date(2026, 12, 3):
        return "Rosedale Plaza is closed from 3 Dec. Through 2 Dec it was partly open."
    return "Rosedale Plaza is partly open."


def _partially_operational(row):
    """Tony's note, not a guessed status. Keep the day out of softness alerts."""
    return "partially operational" in str((row or {}).get("notes") or "").casefold()


def _latest_drop(end):
    folder = Path(__file__).resolve().parents[1] / "data" / "posist" / "daily_sales"
    marks = sorted(folder.glob("_DONE_*"))
    if not marks or end is None:
        return ""
    try:
        closed = date.fromisoformat(marks[-1].name.replace("_DONE_", ""))
    except ValueError:
        return ""
    if closed <= end:
        return ""
    return f"Daily sales are in through {closed.day} {closed.strftime('%b')}."


def _day_badges(feeds, end):
    """Notes for the latest day, plus a close the file marks with no separate note."""
    if end is None:
        return []
    found = badges_on(end)
    labels = {item["label"] for item in found}
    for (name, day), row in (feeds.get("posist") or {}).items():
        if day == end and name not in labels and is_closed_sales_row(row):
            found.append({"label": name, "badge": "Closed", "iso": end.isoformat()})
            labels.add(name)
        elif day == end and name not in labels and _partially_operational(row):
            found.append({"label": name, "badge": "Partially operational", "iso": end.isoformat()})
            labels.add(name)
        elif day == end and name not in labels and is_outage_row(row):
            found.append({"label": name, "badge": OUTAGE, "iso": end.isoformat()})
            labels.add(name)
    for (name, day), row in (feeds.get("calendar") or {}).items():
        if day == end and name not in labels and (is_closed_sales_row(row) or store_closed_on(name, end)):
            found.append({"label": name, "badge": "Closed", "iso": end.isoformat()})
            labels.add(name)
    from app.owner_names import hidden_store

    kept = []
    for item in found:
        if hidden_store(item.get("label")):
            continue
        if "rosedale" in str(item.get("label") or "").casefold():
            continue
        if str(item.get("badge") or "").casefold() == "partially operational":
            continue
        kept.append(item)
    kept.sort(key=lambda item: item["label"].casefold())
    return kept


def _alerts(feeds, stores, end):
    from app.owner_names import hidden_store, public_name

    alerts = []
    compare = end - timedelta(days=7) if end else None
    for store in stores:
        if end is None:
            break
        if is_mall_food_court(store.label):
            continue
        latest = _store_on(feeds, store, end)
        prior = _store_on(feeds, store, compare)
        if (
            excluded_from_comparisons(store, end)
            or excluded_from_comparisons(store, compare)
            or store_closed_on(store, end)
            or store_closed_on(store, compare)
            or is_closed_sales_row(latest)
            or is_closed_sales_row(prior)
            or _partially_operational(latest)
            or is_outage_row(latest)
            or is_outage_row(prior)
        ):
            continue
        latest_bills = latest.get("bills") if latest else None
        prior_bills = prior.get("bills") if prior else None
        change = _change(latest_bills, prior_bills)
        if change is not None and change <= LOW_BILL_DROP and not hidden_store(store.label):
            alerts.append({
                "kind": "Bills",
                "store": public_name(store.label),
                "text": f"Bills {format_pct(change)} versus the same weekday last week.",
                "href": store.id,
            })
    for label, rows in (feeds.get("famepilot_by_store") or {}).items():
        if not rows:
            continue
        rating, reviews = _rating(_one_row(rows))
        if rating is None or rating >= LOW_RATING:
            continue
        if hidden_store(label):
            continue
        review_bit = f" from {format_count(reviews)} reviews" if reviews is not None else ""
        alerts.append({
            "kind": "Rating",
            "store": public_name(label),
            "text": f"Public rating {rating:.2f}{review_bit}.",
            "href": "",
        })
    return alerts


def _window_copy(start, end, days_in_window, feeds=None, compare_label=""):
    if start is None or end is None:
        return "", ""
    left = f"{start.day} {start.strftime('%b')}"
    right = f"{end.day} {end.strftime('%b')}"
    if start.year != end.year:
        left = f"{left} {start.year}"
        right = f"{right} {end.year}"
    subtitle = f"{left} – {right}"
    if compare_label:
        subtitle = f"{subtitle} · {compare_label}"
    note = (
        f"{days_in_window} days in the window. "
        f"{compare_label[:1].upper()}{compare_label[1:]}." if compare_label else
        f"{days_in_window} days in the window."
    )
    note += " Calculated. Gross divided by bills. A blank day is left out."
    if feeds and _window_has_mall(feeds):
        note += f" {MALL_BILL_NOTE}. Those bills and APB are left out of rankings and comparisons."
    return subtitle, note


def _window_has_mall(feeds):
    for name, _day in feeds.get("posist") or {}:
        if is_mall_food_court(name):
            return True
    return False


def build_owner_dashboard(feeds=None, today=None, region="", low_only=False, procurement_dir=None, view_filters=None):
    feeds = _extend_with_daily_sales(feeds if feeds is not None else load_feeds())
    today = today or business_today()
    view_filters = view_filters or {}
    if view_filters.get("cc_city"):
        region = city_region(view_filters) or region
    start, end = _window_bounds(feeds)
    if end is not None and not (view_filters.get("cc_range") or ""):
        month_start = end.replace(day=1)
        earliest = min((day for (_store, day) in feeds.get("posist") or {}), default=month_start)
        start = month_start if month_start >= earliest else earliest
    start, end = resolve_bounds(view_filters, start, end)
    regions = []
    compare_label = ""
    window_label = ""
    stores = list_stores(feeds)
    chosen = None
    wanted = (view_filters.get("cc_store") or "").strip()
    if wanted:
        for store in stores:
            if wanted == store.id or wanted in store.match_keys():
                chosen = store
                break
    if start is not None and end is not None:
        window_label = f"{format_date(start)} through {format_date(end)}"
        compare_start, compare_end, compare_phrase = _prior_span(start, end)
        compare_day = end - timedelta(days=7)
        compare_label = f"{format_date(end)} vs {format_date(compare_day)}"
        city_name = {"East": "Kolkata", "North": "Delhi NCR"}.get(region, "")
        names = (region,) if region else (None, "East", "North")
        for name in names:
            label = city_name if name == region and city_name else None
            regions.append(_region_block(
                feeds, name, start, end, compare_end, chosen, label, compare_start=compare_start,
            ))
    if chosen is not None:
        stores = [chosen]
    league = _league(feeds, stores, start, end, region, low_only) if start else []
    chart = _chart(feeds, feeds.get("directory") or data_directory(), start, end) if start else {
        "points": [], "source": "", "last_band": "", "svg": "", "spark": "",
    }
    days_in_window = 0
    if start and end:
        days_in_window = sum(1 for offset in range((end - start).days + 1) if _rows_on(feeds, start + timedelta(days=offset)))
    compare_phrase = ""
    if start and end:
        _cs, _ce, compare_phrase = _prior_span(start, end)
    subtitle, window_note = _window_copy(start, end, days_in_window, feeds, compare_phrase)
    if len(league) > 10:
        league_top, league_bottom = league[:5], league[-5:]
    else:
        league_top, league_bottom = league, []
    chart_note = "The line is gross. The dashed line is the middle of the band. The shade runs from low to high."
    if chart.get("last_band"):
        chart_note = f"{chart_note} The band runs through {chart['last_band']}."
    return {
        "window_label": window_label,
        "window_subtitle": subtitle,
        "window_note": window_note,
        "compare_label": compare_label,
        "days_with_rows": days_in_window,
        "league_top": league_top,
        "league_bottom": league_bottom,
        "chart_note": chart_note,
        "window_days": POSIST_WINDOW_DAYS,
        "regions": regions,
        "league": league,
        "region_filter": region,
        "low_only": low_only,
        "low_rule": "Low performers: bills on the latest day are 15% or more below the same weekday last week. A store missing either day is left off this list.",
        "chart": chart,
        "next_days": _next_days(feeds, today),
        "reputation": _reputation(feeds, stores),
        "reelo": _reelo(feeds),
        "alerts": _alerts(feeds, stores, end),
        "quality_note": quality_note_for(feeds) if start and end and start <= date(2026, 10, 10) <= end else "",
        "day_badges": _day_badges(feeds, end),
        "rosedale_note": _rosedale_note(feeds),
        "latest_drop": (
            f"Daily sales are in through {end.day} {end.strftime('%b')}." if end else ""
        ),
        "procurement": procurement_tiles(procurement_dir),
        "today": today,
    }
