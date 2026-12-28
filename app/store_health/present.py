"""Turn contract rows into display strings. Missing values stay empty strings."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.store_health.contract import (
    AUDIT_COLUMNS,
    AUDIT_FILE,
    FAMEPILOT_COLUMNS,
    FAMEPILOT_FILE,
    CALENDAR_COLUMNS,
    CALENDAR_MONEY,
    CALENDAR_PERCENTS,
    CALENDAR_VALUE_COLUMNS,
    KEKA_ACTIVE_COLUMNS,
    KEKA_ACTIVE_FILE,
    KEKA_COLUMNS,
    KEKA_FILE,
    REELO_COLUMNS,
    REELO_FILE,
    POSIST_COLUMNS,
    POSIST_COUNTS,
    POSIST_MONEY,
    POSIST_PERCENTS,
    describe_feeds,
    parse_number,
)
from app.store_health.day_notes import (
    OUTAGE,
    badge_for,
    is_closed_sales_row,
    is_outage_row,
    notes_between,
    quality_note_for,
    show_closed_zero,
    store_closed_on,
)
from app.store_health.stores import Store, extra_store_labels, store_from_label


IST = ZoneInfo("Asia/Kolkata")
MAX_RANGE_DAYS = 93

STATUS_LABELS = {
    "pending": "Pending",
    "actual": "Actual",
    "actual_provisional_eod": "Actual, provisional end of day",
    "share_of_network_band": "Share of the network band",
    "not_on_deployment_report": "Not on the deployment report",
    "actual_gross_filled": "Gross is in",
    "actual_gross_filled_provisional": "Gross is in, provisional",
    "provisional": "Provisional",
    "closed": "Closed",
    "awaiting_alfred_drop": "Not in yet",
}
SALES_DATA_LINE = {
    date(2026, 10, 25): "26 Oct 2026, 10:25 am IST (sales through 25 Oct)",
    date(2026, 10, 29): "2 Nov 2026, 11:40 am IST (sales through 29 Oct)",
    date(2026, 11, 3): "4 Nov 2026, 3:58 pm IST (sales through 3 Nov)",
    date(2026, 11, 8): "9 Nov 2026, 11:34 am IST (sales through 8 Nov)",
    date(2026, 11, 15): "16 Nov 2026, 10:32 am IST (sales through 15 Nov)",
    date(2026, 11, 22): "23 Nov 2026, 10:35 am IST (sales through 22 Nov)",
    date(2026, 11, 29): "30 Nov 2026, 10:29 am IST (sales through 29 Nov)",
    date(2026, 12, 6): "7 Dec 2026, 11:01 am IST (sales through 6 Dec)",
    date(2026, 12, 13): "16 Dec 2026, 10:40 am IST (store sales through 13 Dec; network net through 15 Dec)",
    date(2026, 12, 22): "23 Dec 2026, 8:36 am IST (store sales and network net through 22 Dec)",
    date(2026, 12, 27): "28 Dec 2026, 11:37 am IST (store sales through 27 Dec; network net through 22 Dec)",
}
# File arrived 5 Nov 2026, 05:12 UTC. October has no one-pager brand row.
AUDIT_UPDATED = {(2026, 10): "5 Nov 2026, 10:42 am IST"}
CALENDAR_SHARE_LABEL = (
    "Low, mid, and high are this store's share of the network judgment band, not a separate model."
)
# Same border class for a tier on every store. Colour is a border, not a cell fill.
TIER_BORDER_CLASS = {
    "Weather caution": "tier-weather-caution",
    "Puja / festive": "tier-puja-festive",
    "Holiday": "tier-holiday",
    "Weekend": "tier-weekend",
    "Working weekday": "tier-working-weekday",
    "Festive": "tier-festive",
}

KEKA_CAVEAT = (
    "Active employees as of 3 Oct 2026. Keka has no Active flag. "
    "The count is the Org Locations employee count minus people on the Relieved Employees report. "
    "People still in notice stay in the count. A blank is unmatched, not zero. "
    "Primary lead is the largest reporting line, not a confirmed single store manager."
)
REELO_PHONE_CAVEAT = "Phone capture is valid visits / (valid + blocked) x 100."
REELO_WINDOW = "Last 30 Days, 03 Sep 2026 to 03 Oct 2026."
FAMEPILOT_WINDOW = "30 Nov–6 Dec 2026"
# These files were not in the 30 Nov–6 Dec drop. Show the real as-of, not this week.
HELD_SOURCE_DATE = "24 Nov 2026"
NOT_UPDATED_THIS_WEEK = "Not yet updated for 30 Nov–6 Dec."
SALT_LAKE_FAMEPILOT_LOCATION = "01/0002 / Dosa Coffee- Saltlake Sec-3"
SALT_LAKE_FAMEPILOT_NOTE = 'Matched "01/0002 / Dosa Coffee- Saltlake Sec 3" by code 0002.'


def business_today():
    return datetime.now(IST).date()


def format_ist(value):
    if value is None:
        return ""
    local = value.astimezone(IST)
    hour = int(local.strftime("%I"))
    minute = local.strftime("%M")
    ampm = local.strftime("%p").lower()
    return f"{local.day} {local.strftime('%b %Y')}, {hour}:{minute} {ampm} IST"


def _period_freshness(shown, period):
    """Label a refreshed feed with its coverage, not the file's save time."""
    shown = dict(shown)
    if shown.get("state") == "saved":
        shown["saved_at"] = period
    return shown


def _held_freshness(shown):
    """Replace a file-save time with the date the source was actually current."""
    if shown.get("state") != "saved":
        return shown
    shown = dict(shown)
    shown["saved_at"] = HELD_SOURCE_DATE
    return shown


def present_freshness(status):
    sales_line = SALES_DATA_LINE.get(status.get("newest_date"), "")
    if status["state"] == "saved":
        return {
            "state": "saved",
            "detail": "",
            "saved_at": format_ist(status["saved_at"]),
            "newest_date": "",
            "sales_line": "",
        }
    if status["state"] != "ready":
        return {
            "state": status["state"],
            "detail": status["detail"],
            "saved_at": "",
            "newest_date": "",
            "sales_line": "",
        }
    return {
        "state": "ready",
        "detail": "",
        "saved_at": format_ist(status["saved_at"]),
        "newest_date": format_date(status["newest_date"]),
        "sales_line": sales_line,
    }


def group_indian(digits):
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while head:
        parts.append(head[-2:])
        head = head[:-2]
    return ",".join(reversed(parts)) + "," + tail


def format_owner_rupee(value):
    """Owner pages. No paise. Lakhs and crores when the amount is large."""
    if value is None:
        return ""
    number = float(value)
    if number == 0:
        return "₹0"
    sign = "-" if number < 0 else ""
    amount = abs(number)
    if amount >= 10_000_000:
        body = f"{amount / 10_000_000:.2f}".rstrip("0").rstrip(".")
        return f"{sign}₹{body}Cr"
    if amount >= 100_000:
        body = f"{amount / 100_000:.1f}".rstrip("0").rstrip(".")
        return f"{sign}₹{body}L"
    return f"{sign}₹{group_indian(str(int(round(amount))))}"


def format_inr(value):
    negative = float(value) < 0
    cents = int(round(abs(float(value)) * 100))
    whole, frac = divmod(cents, 100)
    body = group_indian(str(whole))
    if frac:
        body = f"{body}.{frac:02d}"
    sign = "-" if negative else ""
    return f"{sign}₹{body}"


def format_lakhs(value):
    """A *_L column is already expressed in lakhs. Do not convert it."""
    negative = float(value) < 0
    number = abs(float(value))
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    sign = "-" if negative else ""
    return f"{sign}{text} L"


def format_money(value, field_name):
    if value is None:
        return ""
    if field_name.endswith("_L"):
        return format_lakhs(value)
    return format_inr(value)


def format_count(value):
    if value is None:
        return ""
    number = float(value)
    if number.is_integer():
        sign = "-" if number < 0 else ""
        return sign + group_indian(str(abs(int(number))))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def format_pct(value):
    if value is None:
        return ""
    hundredths = int(round(float(value) * 100))
    if hundredths == 0:
        return "0%"
    sign = "+" if hundredths > 0 else "-"
    whole, frac = divmod(abs(hundredths), 100)
    if frac == 0:
        body = str(whole)
    else:
        body = f"{whole}.{frac:02d}".rstrip("0")
    return f"{sign}{body}%"


def format_date(value):
    if not isinstance(value, date):
        return ""
    return f"{value.day} {value.strftime('%b %Y')}"


def _posist_field(row, field):
    if row is None:
        return ""
    value = row.get(field)
    if field in POSIST_MONEY or field.endswith("_L"):
        return format_money(value, field)
    if field in POSIST_COUNTS:
        return format_count(value)
    if field in POSIST_PERCENTS:
        return format_pct(value)
    if value is None:
        return ""
    return str(value)


def _sum_present(rows, field, kind):
    """Sum cells that exist. A blank cell is not zero, and an all-blank column stays blank."""
    values = [row.get(field) for row in rows if row.get(field) is not None]
    if not values:
        return None
    if kind == "money":
        cents = 0
        for value in values:
            cents += int(round(float(value) * 100))
        return cents / 100.0
    total = 0
    for value in values:
        number = float(value)
        if not number.is_integer():
            return sum(float(item) for item in values)
        total += int(number)
    return total


POSIST_WINDOW_DAYS = 30


def _window_bounds(feeds):
    """The last 30 days ending at the newest date in posist_daily.csv.

    The window follows the file. It is never pinned to fixed dates.
    """
    days = [day for (_store, day) in feeds["posist"]]
    if not days:
        return None, None
    end = max(days)
    start = max(min(days), end - timedelta(days=POSIST_WINDOW_DAYS - 1))
    return start, end


def _dates_in_window(start, end):
    days = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _window_apb(gross, bills):
    """Window APB is summed gross divided by summed bills.

    The daily apb column is that day's gross divided by that day's bills.
    Averaging those days is a different number, so the window does not use it.
    No bills means there is no APB. Do not invent one.
    """
    if gross is None or bills is None or bills == 0:
        return None
    return float(gross) / float(bills)


def posist_window(feeds, store, bounds=None):
    """One total per store across the dates that store actually has."""
    from app.food_courts import MALL_BILL_NOTE, is_mall_food_court

    display = {field: "" for field in POSIST_COLUMNS if field not in {"store", "date"}}
    display["source_label"] = ""
    display["provisional_label"] = ""
    start, end = bounds if bounds else _window_bounds(feeds)
    window_label = ""
    if start is not None and end is not None:
        window_label = f"{format_date(start)} through {format_date(end)}"
    result = {
        "has_row": False,
        "not_on_report": False,
        "window_label": window_label,
        "days_summed": "",
        "missing_label": "",
        "fields": display,
        "bills_note": "",
    }
    if store is not None and is_mall_food_court(store.label):
        result["bills_note"] = MALL_BILL_NOTE
    if store is None:
        return result
    all_rows = []
    for (store_name, _day), row in feeds["posist"].items():
        if store_name in store.match_keys():
            all_rows.append(row)
    if not all_rows:
        result["not_on_report"] = True
        return result
    rows = [row for row in all_rows if start <= row["date"] <= end]
    result["has_row"] = True
    # A closed day is on the file. It is not a missing day and not a trading day
    # in the window total, so a ₹0 close does not pull the average down.
    closed_days = {row["date"] for row in rows if is_closed_sales_row(row)}
    if start is not None and end is not None:
        cursor = start
        while cursor <= end:
            calendar_row = _row_for_store(feeds["calendar"], store, cursor)
            if store_closed_on(store, cursor) or is_closed_sales_row(calendar_row):
                closed_days.add(cursor)
            cursor += timedelta(days=1)
    trading = [row for row in rows if row["date"] not in closed_days]
    summed = {
        "net": _sum_present(trading, "net", "money"),
        "gross": _sum_present(trading, "gross", "money"),
        "bills": _sum_present(trading, "bills", "count"),
        "unsettled_bills": _sum_present(trading, "unsettled_bills", "count"),
        "unsettled_amount": _sum_present(trading, "unsettled_amount", "money"),
        "void_bills": _sum_present(trading, "void_bills", "count"),
    }
    for field, value in summed.items():
        display[field] = _posist_field({field: value}, field)
    display["apb"] = _posist_field({"apb": _window_apb(summed["gross"], summed["bills"])}, "apb")
    store_days = sorted({row["date"] for row in trading})
    result["days_summed"] = str(len(store_days))
    if start is not None and end is not None:
        covered = set(store_days) | closed_days
        missing = [day for day in _dates_in_window(start, end) if day not in covered]
        if missing:
            listed = ", ".join(format_date(day) for day in missing)
            result["missing_label"] = f"Not a full window. Missing {listed}."
    return result


def posist_for_day(feeds, store, day):
    display = {field: "" for field in POSIST_COLUMNS if field not in {"store", "date"}}
    display["source_label"] = ""
    display["provisional_label"] = ""
    if store is None or day is None:
        return {"has_row": False, "fields": display}
    row = _row_for_store(feeds["posist"], store, day)
    if row is None:
        return {"has_row": False, "fields": display}
    for field in display:
        if field in {"source_label", "provisional_label"}:
            continue
        display[field] = _posist_field(row, field)
    source = row.get("source")
    if source == "live":
        display["source_label"] = "Live"
    elif source == "historical":
        display["source_label"] = "Historical"
    elif source == "posist insights":
        display["source_label"] = "Posist Insights"
    elif source:
        display["source_label"] = str(source)
    provisional = row.get("provisional")
    if provisional is True:
        display["provisional_label"] = "Provisional"
    elif provisional is False:
        display["provisional_label"] = "Not provisional"
    return {"has_row": True, "fields": display}


def _row_for_store(table, store, day):
    for key in store.match_keys():
        row = table.get((key, day))
        if row is not None:
            return row
    return None


def _calendar_field(row, field):
    if row is None:
        return ""
    value = row.get(field)
    if field in CALENDAR_MONEY or field.endswith("_L"):
        return format_money(value, field)
    if field in CALENDAR_PERCENTS:
        return format_pct(value)
    if field == "status":
        if not value:
            return ""
        return STATUS_LABELS.get(value, str(value))
    if value is None:
        return ""
    return str(value)


def _posist_daily_gross(row):
    """Figure to show as Actual Gross: that day's Posist gross, including a real zero.

    This is always gross. Posist net is never swapped in, even when a day has it,
    and gross is never written into a net field.
    """
    if row is None or row.get("gross") is None:
        return None, ""
    return row.get("gross"), "posist_gross"


def calendar_days(feeds, store, start, end):
    """One cell per day in the window.

    A calendar row is shown as written, including a real zero. Actual Gross is
    that same day's Posist gross. A real Actual Net from the calendar file is kept
    under its own Net label. A later day never reuses an earlier day's gross.
    """
    if start is None or end is None:
        return []
    days = []
    cursor = start
    while cursor <= end:
        row = _row_for_store(feeds["calendar"], store, cursor) if store else None
        fields = {field: _calendar_field(row, field) for field in CALENDAR_VALUE_COLUMNS if field != "date"}
        posist_row = _row_for_store(feeds["posist"], store, cursor) if store else None
        amount, actual_source = _posist_daily_gross(posist_row)
        closed = is_closed_sales_row(posist_row) or is_closed_sales_row(row) or store_closed_on(store, cursor)
        if closed and show_closed_zero(store, cursor) and amount is not None:
            fields["actual_gross"] = format_money(amount, "gross")
            fields["status"] = "Closed"
            actual_source = "posist_gross"
        elif closed:
            fields["actual_gross"] = ""
            fields["status"] = "Closed"
            actual_source = ""
        else:
            fields["actual_gross"] = format_money(amount, "gross") if actual_source else ""
        figure_fields = ("pred_low", "pred_high", "pred_mid", "actual_gross", "actual_net")
        has_figure = any(fields[name] for name in figure_fields)
        tier = row.get("tier") if row else ""
        badge = "Closed" if closed else (badge_for(store, cursor) if store else "")
        if not badge and is_outage_row(posist_row):
            badge = OUTAGE
        elif not badge and posist_row and "partially operational" in str(posist_row.get("notes") or "").casefold():
            badge = "Partly open"
        days.append(
            {
                "date": cursor,
                "iso": cursor.isoformat(),
                "label": format_date(cursor),
                "chrome_weekday": cursor.strftime("%a"),
                "tier_class": TIER_BORDER_CLASS.get(tier or "", ""),
                "fields": fields,
                "has_figure": has_figure or closed,
                "actual_source": actual_source,
                "variance_negative": bool(row and row.get("variance_vs_mid") is not None and row["variance_vs_mid"] < 0 and not closed),
                "variance_positive": bool(row and row.get("variance_vs_mid") is not None and row["variance_vs_mid"] > 0 and not closed),
                "badge": badge,
            }
        )
        cursor += timedelta(days=1)
    return days


def calendar_weeks(days):
    if not days:
        return []
    cells = [None] * days[0]["date"].weekday()
    cells.extend(days)
    while len(cells) % 7:
        cells.append(None)
    return [cells[index : index + 7] for index in range(0, len(cells), 7)]


def _with_free_id(candidate, ids):
    if candidate.id not in ids:
        return candidate
    suffix = 2
    while True:
        new_id = f"{candidate.id}-{suffix}"[:80]
        if new_id not in ids:
            return Store(id=new_id, label=candidate.label, region=candidate.region)
        suffix += 1


def list_stores(feeds):
    """Picker entries are the exact store cells in posist_daily.csv.

    A store that is on Keka, Reelo, or Famepilot but missing from the Posist
    report stays in the list under the exact label from those files.
    """
    latest = {}
    for (store_name, day), row in feeds["posist"].items():
        current = latest.get(store_name)
        if current is None or day >= current[0]:
            region = row.get("region") or ""
            latest[store_name] = (day, region.strip() if isinstance(region, str) else "")
    stores = []
    used_ids = set()
    for store_name in sorted(latest, key=str.casefold):
        _day, region = latest[store_name]
        store = _with_free_id(store_from_label(store_name, region), used_ids)
        used_ids.add(store.id)
        stores.append(store)
    outside_rows = (
        (feeds.get("keka") or [])
        + (feeds.get("keka_active") or [])
        + (feeds.get("reelo") or [])
        + (feeds.get("famepilot") or [])
    )
    for store_name in extra_store_labels(outside_rows, list(latest)):
        store = _with_free_id(store_from_label(store_name, ""), used_ids)
        used_ids.add(store.id)
        stores.append(store)
    return stores


def grouped_stores(stores):
    buckets = {}
    for store in stores:
        buckets.setdefault(store.region or "", []).append(store)
    for items in buckets.values():
        items.sort(key=lambda store: store.label.casefold())
    groups = []
    for name in ("East", "North"):
        if name in buckets:
            groups.append((name, buckets.pop(name)))
    for name in sorted(key for key in buckets if key):
        groups.append((name, buckets[name]))
    if "" in buckets:
        groups.append(("Region not in the file", buckets[""]))
    return groups


def resolve_store(stores, token):
    if not token:
        return None
    wanted = token.strip()
    for store in stores:
        if wanted == store.id or wanted in store.match_keys():
            return store
    return None


def calendar_bounds(feeds):
    """First and last dates in the store calendar, when the file has any."""
    days = [day for (_store, day) in feeds.get("calendar") or {}]
    if not days:
        return None
    return min(days), max(days)


FORWARD_CALENDAR_DAYS = 30


def forward_calendar_bounds(today):
    """The next 30 days from today in Asia/Kolkata, including today."""
    if today is None:
        return None
    return today, today + timedelta(days=FORWARD_CALENDAR_DAYS - 1)


def parse_range(args, today, default_span=None):
    raw_start = (args.get("start") or "").strip()
    raw_end = (args.get("end") or "").strip()
    raw_day = (args.get("day") or "").strip()
    error = None
    start = end = None
    if not raw_start and not raw_end:
        if (
            default_span
            and default_span[0]
            and default_span[1]
            and (default_span[1] - default_span[0]).days + 1 <= MAX_RANGE_DAYS
        ):
            start, end = default_span
        else:
            end = today
            start = today - timedelta(days=13)
        raw_start = start.isoformat()
        raw_end = end.isoformat()
    else:
        try:
            start = date.fromisoformat(raw_start)
            end = date.fromisoformat(raw_end)
        except ValueError:
            error = "Enter a start date and an end date."
            start = end = None
        else:
            if end < start:
                error = "The end date is before the start date."
                start = end = None
            elif (end - start).days + 1 > MAX_RANGE_DAYS:
                error = f"Choose {MAX_RANGE_DAYS} days or fewer."
                start = end = None
    day = None
    if raw_day:
        try:
            day = date.fromisoformat(raw_day)
        except ValueError:
            error = error or "The Posist day is not a valid date."
            raw_day = ""
    elif end is not None:
        if start is not None and start <= today <= end:
            day = today
        else:
            day = end
        raw_day = day.isoformat()
    return {
        "start": start,
        "end": end,
        "day": day,
        "error": error,
        "start_input": raw_start,
        "end_input": raw_end,
        "day_input": raw_day,
    }


def _file_state(directory, filename, rows):
    if not (directory / filename).exists():
        return "missing"
    if not rows:
        return "empty"
    return "ready"


def _text(row, field):
    if row is None:
        return ""
    value = row.get(field)
    if value is None:
        return ""
    return str(value).strip()


def _staff_unmatched(status):
    text = (status or "").strip().casefold()
    return text == "no keka match" or text.startswith("unmatched")


def _staff_status(status):
    text = (status or "").strip()
    if text.casefold() == "no keka match":
        return "unmatched"
    return text


def present_keka(feeds, store):
    lead_row = feeds["keka_by_store"].get(store.label) if store else None
    active_row = (feeds.get("keka_active_by_store") or {}).get(store.label) if store else None
    status = _text(active_row, "match_status")
    unmatched = active_row is not None and _staff_unmatched(status)
    active = ""
    location = ""
    if active_row is not None and status.casefold() == "matched":
        raw_active = _text(active_row, "active_employees")
        if parse_number(raw_active) is not None:
            active = raw_active
        raw_location = _text(active_row, "keka_location")
        if raw_location.casefold() not in {"", "no keka location"}:
            location = raw_location
    primary = ""
    other = ""
    lead_status = _text(lead_row, "match_status").casefold()
    if lead_row is not None and lead_status != "no keka match":
        raw_primary = _text(lead_row, "primary_lead")
        if raw_primary.casefold() not in {"", "no keka match"}:
            primary = raw_primary
        raw_other = _text(lead_row, "other_leads")
        if raw_other.casefold() not in {"", "no keka match"}:
            other = raw_other
    return {
        "active_state": _file_state(feeds["directory"], KEKA_ACTIVE_FILE, feeds.get("keka_active") or []),
        "lead_state": _file_state(feeds["directory"], KEKA_FILE, feeds.get("keka") or []),
        "caveat": KEKA_CAVEAT,
        "source_date": HELD_SOURCE_DATE,
        "has_row": active_row is not None or lead_row is not None,
        "unmatched": unmatched,
        "fields": {
            "keka_location": location,
            "active_employees": active,
            "primary_lead": primary,
            "other_leads": other,
            "match_status": _staff_status(status),
        },
    }


def _audit_score_text(value):
    """A closed visit is Closed. It is not zero and not a fail."""
    text = (value or "").strip()
    if text.casefold() == "closed":
        return "Closed"
    return text


def _audit_display(row, prefix):
    mapping = (
        ("period", "period"),
        ("avg_score", "avg"),
        ("weekday_score", "weekday"),
        ("weekend_score", "weekend"),
        ("note", "note"),
        ("status", "status"),
    )
    shown = {f"{prefix}_{name}": _text(row, source) for source, name in mapping}
    for side in ("weekday", "weekend"):
        key = f"{prefix}_{side}"
        shown[key] = _audit_score_text(shown.get(key))
    if row and prefix == "audit":
        shown["audit_status"] = audit_status_label(row)
    return shown


def audit_status_label(row):
    """Status text for the page. Scores stay as written in the file."""
    if not row:
        return ""
    status = (row.get("status") or "").strip()
    folded = status.casefold()
    weekend = (row.get("weekend_score") or "").strip().casefold()
    if folded == "not in cycle":
        return "not in cycle"
    if folded == "missing":
        return "missing this month"
    if weekend == "not provided":
        return "weekend not provided"
    return status


def _audit_number(row):
    text = (row.get("avg_score") or "").strip().replace("%", "").replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _prior_text(prior):
    if not prior:
        return ""
    period = (prior.get("period") or "").strip()
    average = (prior.get("avg_score") or "").strip()
    if average:
        return f"{period} · {average}" if period else average
    status = audit_status_label(prior)
    if period and status:
        return f"{period} · {status}"
    return period or status


def _rank_line(current, prior):
    status = audit_status_label(current)
    average = (current.get("avg_score") or "").strip()
    parts = []
    if _audit_number(current) is not None:
        parts.append(average)
        if status.casefold() != "scored":
            parts.append(status)
    else:
        parts.append(status or average)
    prior_text = _prior_text(prior)
    if prior_text:
        parts.append(prior_text)
    return " · ".join(part for part in parts if part)


def _audit_ranking(feeds):
    from app.store_health.stores import period_sort_key, store_from_label
    from app.store_master import find_store

    latest = feeds.get("audit_by_store") or {}
    prior = feeds.get("audit_prior_by_store") or {}
    rows = []
    latest_key = (0, 0)
    prior_key = (0, 0)
    for label, row in latest.items():
        master = find_store(label)
        name = (master or {}).get("display_name") or row.get("store") or label
        key = period_sort_key(row.get("period"))
        if key > latest_key:
            latest_key = key
        previous = prior.get(label)
        if previous:
            prior_key = max(prior_key, period_sort_key(previous.get("period")))
        rows.append({
            "name": name,
            "store": label,
            "href": "/store-health/" + store_from_label(label).id,
            "line": _rank_line(row, previous),
            "score": _audit_number(row),
        })
    rows.sort(key=lambda row: (
        0 if row["score"] is not None else 1,
        row["score"] if row["score"] is not None else 0,
        row["name"].casefold(),
    ))
    note = ""
    if rows and latest_key > (0, 0):
        note = _period_note(latest_key, prior_key)
    return rows, note


def _period_note(latest_key, prior_key):
    from app.store_health.stores import period_label

    text = f"{period_label(latest_key)}, lowest first."
    if prior_key > (0, 0):
        text = f"{text} {period_label(prior_key)} is the prior period."
    return text


def _latest_brand(feeds):
    """The brand figure for the latest store period.

    A one-pager Brand row is used when it is that period. October 2026 has no
    one-pager row, so the figure is the mean of the store averages in the file.
    """
    from app.store_health.stores import period_label, period_sort_key

    latest = feeds.get("audit_by_store") or {}
    keys = [period_sort_key(row.get("period")) for row in latest.values()]
    latest_key = max(keys) if keys else (0, 0)
    brand = feeds.get("audit_brand")
    brand_key = period_sort_key((brand or {}).get("period")) if brand else (0, 0)
    if brand and brand_key >= latest_key and latest_key > (0, 0):
        return brand
    if latest_key <= (0, 0):
        return brand
    numbers = []
    for row in latest.values():
        if period_sort_key(row.get("period")) != latest_key:
            continue
        number = _audit_number(row)
        if number is None:
            continue
        numbers.append(number)
    if not numbers:
        return brand
    mean = round(sum(numbers) / len(numbers), 1)
    return {
        "store": "Brand",
        "period": period_label(latest_key),
        "avg_score": f"{mean:.1f}%",
        "weekday_score": "",
        "weekend_score": "",
        "note": f"Mean of {len(numbers)} store averages.",
        "status": "brand aggregate",
    }


def present_audit(feeds, store):
    row = feeds["audit_by_store"].get(store.label) if store else None
    prior = (feeds.get("audit_prior_by_store") or {}).get(store.label) if store else None
    brand = _latest_brand(feeds)
    fields = {}
    fields.update(_audit_display(row, "audit"))
    fields.update(_audit_display(brand, "brand"))
    fields["audit_prior"] = _prior_text(prior)
    ranking, ranking_note = _audit_ranking(feeds)
    from app.store_health.stores import period_sort_key

    latest_key = (0, 0)
    for item in (feeds.get("audit_by_store") or {}).values():
        latest_key = max(latest_key, period_sort_key(item.get("period")))
    return {
        "state": _file_state(feeds["directory"], AUDIT_FILE, feeds["audit"]),
        "has_row": row is not None,
        "has_brand": brand is not None,
        "updated": AUDIT_UPDATED.get(latest_key, ""),
        "source_date": HELD_SOURCE_DATE,
        "fields": fields,
        "ranking": ranking,
        "ranking_note": ranking_note,
    }


_REELO_MONEY = {
    "redemption_revenue_inr",
    "avg_revenue_per_redemption_inr",
    "sales_total_inr_last30d",
}


def _reelo_value(row, field):
    raw = _text(row, field)
    if raw.casefold() == "not in reelo":
        return ""
    if field in _REELO_MONEY:
        number = parse_number(raw)
        if number is None:
            return ""
        return format_money(number, field)
    if field == "phone_capture_pct":
        if not raw or parse_number(raw) is None:
            return ""
        if raw.endswith("%"):
            return raw
        return f"{raw}%"
    return raw


def present_reelo(feeds, store):
    row = feeds["reelo_by_store"].get(store.label) if store else None
    status = _text(row, "match_status")
    not_in = status.casefold() == "not in reelo"
    fields = {
        "reelo_store": _text(row, "reelo_store"),
        "reelo_date_range": _text(row, "date_range"),
        "reelo_match_status": status,
        "times_redeemed": _reelo_value(row, "times_rewards_redeemed"),
        "redemption_rate": _reelo_value(row, "redemption_rate"),
        "redemption_revenue": _reelo_value(row, "redemption_revenue_inr"),
        "avg_redemption_revenue": _reelo_value(row, "avg_revenue_per_redemption_inr"),
        "points_issued": _reelo_value(row, "points_issued"),
        "sales_total": _reelo_value(row, "sales_total_inr_last30d"),
        "visits": _reelo_value(row, "visits_last30d"),
        "phones_valid": _reelo_value(row, "phones_valid_visits"),
        "phones_blocked": _reelo_value(row, "phones_blocked_visits"),
        "phone_capture": _reelo_value(row, "phone_capture_pct"),
        "customers_with_purchase": _reelo_value(row, "customers_with_purchase"),
        "active_customers": _reelo_value(row, "active_customers"),
        "inactive_customers": _reelo_value(row, "inactive_customers"),
        "reelo_note": _text(row, "note"),
    }
    return {
        "state": _file_state(feeds["directory"], REELO_FILE, feeds["reelo"]),
        "phone_caveat": REELO_PHONE_CAVEAT,
        "window": REELO_WINDOW,
        "has_row": row is not None,
        "not_in_reelo": not_in,
        "fields": fields,
    }


def present_famepilot(feeds, store):
    row = feeds["famepilot_by_store"].get(store.label) if store else None
    location = _text(row, "famepilot_location")
    no_location = row is not None and not location
    note = ""
    if location == SALT_LAKE_FAMEPILOT_LOCATION:
        note = SALT_LAKE_FAMEPILOT_NOTE
    blank = no_location or row is None
    fields = {
        "famepilot_location": location,
        "rating": "" if blank else _text(row, "rating"),
        "review_count": "" if blank else _text(row, "review_count"),
        "main_threat": "" if blank else _text(row, "main_threat"),
        "private_rating": "" if blank else _text(row, "private_rating"),
        "private_review_count": "" if blank else _text(row, "private_review_count"),
        "overall_reviews": "" if blank else _text(row, "overall_reviews"),
        "famepilot_note": note,
        "google_rating": "" if blank else _text(row, "google_rating"),
        "google_reviews": "" if blank else _text(row, "google_reviews"),
        "swiggy_rating": "" if blank else _text(row, "swiggy_rating"),
        "swiggy_reviews": "" if blank else _text(row, "swiggy_reviews"),
        "zomato_rating": "" if blank else _text(row, "zomato_rating"),
        "zomato_reviews": "" if blank else _text(row, "zomato_reviews"),
        "positive": "" if blank else _text(row, "positive"),
        "positive_pct": "" if blank else _text(row, "positive_pct"),
        "neutral": "" if blank else _text(row, "neutral"),
        "neutral_pct": "" if blank else _text(row, "neutral_pct"),
        "negative": "" if blank else _text(row, "negative"),
        "negative_pct": "" if blank else _text(row, "negative_pct"),
        "tickets": "" if blank else _text(row, "tickets"),
        "open_tickets": "" if blank else _text(row, "open_tickets"),
        "closed_tickets": "" if blank else _text(row, "closed_tickets"),
        "open_pct": "" if blank else _text(row, "open_pct"),
        "avg_closure": "" if blank else _text(row, "avg_closure"),
        "open_over_24h": "" if blank else _text(row, "open_over_24h"),
        "open_over_48h": "" if blank else _text(row, "open_over_48h"),
        "open_over_7d": "" if blank else _text(row, "open_over_7d"),
    }
    totals = {"tickets": 0, "open": 0, "closed": 0, "shown": False}
    for item in feeds.get("famepilot") or []:
        text = _text(item, "tickets")
        if text == "":
            continue
        totals["shown"] = True
        totals["tickets"] += int(float(text))
        totals["open"] += int(float(_text(item, "open_tickets") or 0))
        totals["closed"] += int(float(_text(item, "closed_tickets") or 0))
    return {
        "state": _file_state(feeds["directory"], FAMEPILOT_FILE, feeds["famepilot"]),
        "window": FAMEPILOT_WINDOW,
        "source_date": FAMEPILOT_WINDOW,
        "totals": totals,
        "has_row": row is not None,
        "no_location": no_location,
        "fields": fields,
    }


def calendar_story(feeds, store):
    """How to label this store's calendar bands. Does not invent a figure."""
    share = False
    absent_note = ""
    if store is not None:
        for (name, _day), row in feeds["calendar"].items():
            if name not in store.match_keys():
                continue
            if row.get("status") == "share_of_network_band":
                share = True
            elif row.get("status") == "not_on_deployment_report" and row.get("notes") and not absent_note:
                absent_note = row["notes"]
    return {
        "share_label": CALENDAR_SHARE_LABEL if share else "",
        "absent_note": "" if share else absent_note,
    }


MENU_MIX_LIMIT = 10
MENU_MIX_DAYS = 30


def _period_days(start, end):
    days = set()
    if start is None or end is None or end < start:
        return days
    cursor = start
    while cursor <= end:
        days.add(cursor)
        cursor += timedelta(days=1)
    return days


def menu_mix_window(rows):
    """Latest 30 days that actually appear in the menu-mix file.

    The label is those dates. A file that is one calendar month is not renamed
    to a rolling 30 days.
    """
    days = set()
    for row in rows or []:
        days.update(_period_days(row.get("period_start"), row.get("period_end")))
    if not days:
        return None, None, set()
    kept = sorted(days)[-MENU_MIX_DAYS:]
    return kept[0], kept[-1], set(kept)


def _period_inside(row, kept):
    covered = _period_days(row.get("period_start"), row.get("period_end"))
    return bool(covered) and covered <= kept


def menu_period_label(start, end):
    if start is None or end is None:
        return ""
    if start.year == end.year and start.month == end.month:
        return f"{start.day}–{end.day} {start.strftime('%b %Y')}"
    if start.year == end.year:
        return f"{start.day} {start.strftime('%b')}–{end.day} {end.strftime('%b %Y')}"
    return f"{format_date(start)}–{format_date(end)}"


def format_share(value):
    if value is None:
        return ""
    return f"{float(value):.2f}%"


def _inside_window(row, start, end):
    row_start = row.get("period_start")
    row_end = row.get("period_end")
    if row_start is None or row_end is None or start is None or end is None:
        return False
    return row_start >= start and row_end <= end


def _mix_entries(rows):
    """Top items. One row keeps its contribution. Several days are summed."""
    buckets = {}
    order = []
    for row in rows:
        item = row.get("item") or ""
        if item not in buckets:
            buckets[item] = {
                "item": item,
                "sales": None,
                "orders": None,
                "contribution": None,
                "rows": 0,
            }
            order.append(item)
        bucket = buckets[item]
        bucket["rows"] += 1
        if row.get("total_sales") is not None:
            bucket["sales"] = (bucket["sales"] or 0) + float(row["total_sales"])
        if row.get("total_orders") is not None:
            bucket["orders"] = (bucket["orders"] or 0) + float(row["total_orders"])
        if bucket["rows"] == 1 and row.get("contribution_pct") is not None:
            bucket["contribution"] = row.get("contribution_pct")
        elif bucket["rows"] > 1:
            bucket["contribution"] = None
    total_sales = sum(bucket["sales"] for bucket in buckets.values() if bucket["sales"] is not None)
    ranked = sorted(
        (buckets[item] for item in order),
        key=lambda bucket: (
            -(bucket["sales"] if bucket["sales"] is not None else float("-inf")),
            bucket["item"].casefold(),
        ),
    )
    items = []
    for bucket in ranked[:MENU_MIX_LIMIT]:
        contribution = bucket["contribution"]
        if contribution is None and bucket["sales"] is not None and total_sales:
            contribution = bucket["sales"] / total_sales * 100.0
        items.append(
            {
                "item": bucket["item"],
                "sales": format_owner_rupee(bucket["sales"]),
                "orders": format_count(bucket["orders"]),
                "contribution": format_share(contribution),
            }
        )
    return items


def _store_unallocated(store_label):
    """Bill total minus item total for one store. Not a dish."""
    from app.menu_ops.loader import _same_store, load_recon, load_regions, region_for_store

    regions, _warnings = load_regions()
    labels = list(regions)
    for row in load_recon():
        label, _region = region_for_store(row["store"], regions)
        label = label or row["store"]
        if not _same_store(label, store_label, labels or [store_label, label]):
            continue
        if row.get("items_gross") is None or row.get("channel_gross") is None:
            return "", False
        return format_owner_rupee(row["channel_gross"] - row["items_gross"]), bool(row.get("flag"))
    return "", False


def _ops_menu_rows(store_label):
    """Item rows from the per-store Posist export, matched to one store."""
    from collections import defaultdict

    from app.menu_ops.loader import _same_store, load_regions, load_sales

    regions, _warnings = load_regions()
    rows, _warnings, _sources = load_sales(posist_labels=list(regions))
    pool = list(regions) or [store_label]
    by_store = defaultdict(list)
    for row in rows:
        by_store[row.get("store")].append(row)
    chosen = []
    for name, group in by_store.items():
        if not _same_store(name, store_label, pool):
            continue
        for row in group:
            chosen.append({
                "item": row.get("item") or "",
                "total_sales": row.get("gross"),
                "total_orders": row.get("orders"),
                "contribution_pct": row.get("contribution_pct"),
                "period_start": row.get("period_start"),
                "period_end": row.get("period_end"),
            })
    return chosen


def present_menu_mix(feeds, store, window=None):
    """Top items for one store.

    With a window, only per-store item sales that sit inside that window are
    shown. The September menu-mix file is not relabelled as a later window.
    Without a window, the dates in menu_mix.csv are used as they stand.
    """
    directory = feeds.get("directory")
    state = _file_state(directory, "menu_mix.csv", feeds.get("menu_mix") or []) if directory else "missing"
    result = {
        "state": state,
        "has_items": False,
        "period_label": "",
        "empty": "Menu mix is not on file.",
        "entries": [],
    }
    if store is None:
        return result
    if window:
        start, end = window
        result["period_label"] = menu_period_label(start, end)
        sales = (feeds.get("item_sales_by_store") or {}).get(store.label) or []
        chosen = [row for row in sales if _inside_window(row, start, end)]
        period_rows = [] if chosen else _ops_menu_rows(store.label)
        if not chosen:
            chosen = [row for row in period_rows if _inside_window(row, start, end)]
        if chosen:
            result["has_items"] = True
            result["empty"] = ""
            result["entries"] = _mix_entries(chosen)
            amount, flagged = _store_unallocated(store.label)
            result["unallocated"] = amount
            result["unallocated_flagged"] = flagged
            return result
        item_rows = feeds.get("item_sales") or []
        mix_rows = feeds.get("menu_mix") or []
        if period_rows or item_rows or mix_rows:
            result["empty"] = "Data coming"
            return result
        result["period_label"] = ""
        result["empty"] = "Menu mix is not on file."
        return result
    if state in {"missing", "empty"}:
        return result
    rows = (feeds.get("menu_mix_by_store") or {}).get(store.label) or []
    start, end, kept = menu_mix_window(feeds.get("menu_mix") or [])
    chosen = [row for row in rows if _period_inside(row, kept)]
    if not chosen:
        result["empty"] = "Menu mix is not on file for this store."
        return result
    result["has_items"] = True
    result["period_label"] = menu_period_label(start, end)
    result["empty"] = ""
    result["entries"] = _mix_entries(chosen)
    return result


def _present_delivery(store, window):
    from app.menu_ops.channels import store_delivery

    if store is None:
        return {
            "has_rows": False,
            "coming": False,
            "empty": "Delivery versus dine-in is not on file.",
            "period_label": "",
            "mall_bulk": False,
            "mall_note": "",
            "dine_gross": "",
            "dine_orders": "",
            "dine_apb": "",
            "delivery_gross": "",
            "delivery_orders": "",
            "delivery_apb": "",
            "others": [],
        }
    return store_delivery(store.label, window)


def _day_badges(feeds, store, start, end):
    """Closed and noted days in the Posist window, including a close with no sales row."""
    found = dict(notes_between(store, start, end))
    if store is not None and start is not None and end is not None:
        cursor = start
        while cursor <= end:
            if cursor not in found:
                posist_row = _row_for_store(feeds["posist"], store, cursor)
                calendar_row = _row_for_store(feeds["calendar"], store, cursor)
                if is_closed_sales_row(posist_row) or is_closed_sales_row(calendar_row) or store_closed_on(store, cursor):
                    found[cursor] = "Closed"
                elif is_outage_row(posist_row):
                    found[cursor] = OUTAGE
                elif posist_row and "partially operational" in str(posist_row.get("notes") or "").casefold():
                    found[cursor] = "Partly open"
            cursor += timedelta(days=1)
    return [
        {"iso": day.isoformat(), "date_label": format_date(day), "badge": found[day]}
        for day in sorted(found)
    ]


def build_view(feeds, store, selection, today, menu_window=None, posist_bounds=None):
    # The calendar is the next 30 days from today, not the dates in the file.
    span = forward_calendar_bounds(today) if store else None
    if span:
        days = calendar_days(feeds, store, span[0], span[1])
    else:
        days = []
    filled = sum(1 for day in days if day["fields"]["actual_gross"] or day["fields"]["actual_net"])
    predicted = sum(1 for day in days if day["fields"]["pred_mid"] or day["fields"]["pred_low"] or day["fields"]["pred_high"])
    story = calendar_story(feeds, store)
    described = describe_feeds(feeds["directory"])
    window_start, window_end = posist_bounds if posist_bounds and posist_bounds[0] else _window_bounds(feeds)
    day_badges = _day_badges(feeds, store, window_start, window_end)
    return {
        "posist": posist_window(feeds, store, posist_bounds),
        "days": days,
        "weeks": calendar_weeks(days),
        "filled_actual_days": filled,
        "filled_prediction_days": predicted,
        "calendar_closed_days": sum(1 for day in days if day["fields"].get("status") == "Closed"),
        "calendar_share_label": story["share_label"],
        "calendar_absent_note": story["absent_note"],
        "posist_actual_days": sum(1 for day in days if str(day.get("actual_source", "")).startswith("posist")),
        "day_count": len(days),
        "today_iso": today.isoformat() if today else "",
        "posist_columns": POSIST_COLUMNS,
        "calendar_columns": CALENDAR_COLUMNS,
        "keka_columns": KEKA_COLUMNS,
        "keka_active_columns": KEKA_ACTIVE_COLUMNS,
        "audit_columns": AUDIT_COLUMNS,
        "reelo_columns": REELO_COLUMNS,
        "famepilot_columns": FAMEPILOT_COLUMNS,
        "keka": present_keka(feeds, store),
        "menu_mix": present_menu_mix(feeds, store, menu_window),
        "delivery": _present_delivery(store, menu_window),
        "audit": present_audit(feeds, store),
        "reelo": present_reelo(feeds, store),
        "fame": present_famepilot(feeds, store),
        "freshness": {
            "posist": present_freshness(described["posist"]),
            "calendar": present_freshness(described["calendar"]),
            "reelo": present_freshness(described["reelo"]),
            "famepilot": _period_freshness(present_freshness(described["famepilot"]), FAMEPILOT_WINDOW),
        },
        "quality_note": quality_note_for(feeds),
        "day_badges": day_badges,
        "not_updated_this_week": NOT_UPDATED_THIS_WEEK,
    }
