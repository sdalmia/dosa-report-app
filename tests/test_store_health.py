import csv
import html as html_lib
import io
import os
import re
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader

_DB = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.name
os.environ["SECRET_KEY"] = "test-secret"

from app import create_app
from app.store_health.contract import (
    AUDIT_COLUMNS,
    CALENDAR_COLUMNS,
    FAMEPILOT_COLUMNS,
    KEKA_COLUMNS,
    MENU_MIX_COLUMNS,
    POSIST_COLUMNS,
    REELO_COLUMNS,
    load_calendar,
    load_feeds,
    load_menu_mix,
    load_posist,
    parse_number,
)
from app.store_health.stores import store_from_label, unique_store_label
from app.store_master import find_store, store_gaps
from app.store_health.context_slots import (
    HOLIDAY_DISCONNECTED,
    NEWS_DISCONNECTED,
    WEATHER_NO_CITY,
    parse_holiday_ics,
    parse_news_rss,
    published_within_days,
    weather_from_payload,
)
from app.store_health.insights import build_insights
from app.store_health.present import (
    IST,
    business_today,
    format_count,
    format_money,
    format_pct,
    forward_calendar_bounds,
    list_stores,
    present_menu_mix,
)
POSIST_HEADER = ",".join(POSIST_COLUMNS)
CALENDAR_HEADER = ",".join(CALENDAR_COLUMNS)
# The shipped calendar has Actual Gross beside Actual Net. Fixtures keep CALENDAR_COLUMNS.
SHIPPED_CALENDAR_COLUMNS = (
    "store",
    "date",
    "weekday",
    "tier",
    "pred_low",
    "pred_high",
    "pred_mid",
    "actual_net",
    "actual_gross",
    "variance_vs_mid",
    "variance_pct",
    "status",
    "drivers",
    "notes",
)

SAMPLE_POSIST = (
    "Gurgaon Sec-15 (02/0010),2026-10-02,62912.34,67393.99,105,599.17,"
    "+6.54,-4.55,+11.62,59049.24,110,536.81,5,4048,0,live,true,North"
)
GURGAON_SLUG = "gurgaon-sec-15-02-0010"


def cell(html, field, day=None):
    if day:
        pattern = rf'data-field="{field}" data-date="{day}">([^<]*)</'
    else:
        pattern = rf'data-field="{field}">([^<]*)</'
    match = re.search(pattern, html)
    if not match:
        raise AssertionError(f"missing field {field} {day or ''}")
    return match.group(1).strip()


def has_field(html, field, day):
    return f'data-field="{field}" data-date="{day}"' in html


def calendar_cell_class(html, day):
    marker = f'data-field="tier" data-date="{day}"'
    index = html.index(marker)
    start = html.rfind('class="cal-cell', 0, index)
    end = html.find('"', start + 7)
    return html[start + 7 : end]


class StoreHealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        self.data = tempfile.TemporaryDirectory()
        os.environ["STORE_HEALTH_DATA_DIR"] = self.data.name
        with self.client.session_transaction() as sess:
            sess["user"] = {"name": "Asha Rao", "email": "asha@dosacoffee.com"}
            for key in ("cc_store", "cc_city", "cc_range", "cc_start", "cc_end"):
                sess.pop(key, None)
        self.context = patch(
            "app.store_health.context_slots.fetch_city_context",
            return_value=None,
        )
        self.context.start()
        # The calendar is the next 30 days from today. Pin today so these checks
        # do not drift as the real date moves past the fixtures.
        self.today = patch("app.routes.store_health.business_today", return_value=date(2026, 10, 3))
        self.today.start()

    def tearDown(self):
        self.today.stop()
        self.context.stop()
        os.environ.pop("STORE_HEALTH_DATA_DIR", None)
        self.data.cleanup()

    def get(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.data[:500])
        from tests.stitch import stitch
        return stitch(self.client, response.get_data(as_text=True))

    def write(self, name, text):
        Path(self.data.name, name).write_text(text, encoding="utf-8")

    def test_formats_rupees_percents_and_real_zero(self):
        self.assertEqual(format_money(62912.34, "net"), "₹62,912.34")
        self.assertEqual(format_money(67393.99, "gross"), "₹67,393.99")
        self.assertEqual(format_money(4048, "unsettled_amount"), "₹4,048")
        self.assertEqual(format_money(100000, "net"), "₹1,00,000")
        self.assertEqual(format_money(1.5, "net_L"), "1.5 L")
        self.assertEqual(format_money(None, "net"), "")
        self.assertEqual(format_money(0, "actual_net"), "₹0")
        self.assertEqual(format_count(0), "0")
        self.assertEqual(format_count(None), "")
        self.assertEqual(format_pct(6.54), "+6.54%")
        self.assertEqual(format_pct(-4.55), "-4.55%")
        self.assertEqual(format_pct(11.62), "+11.62%")
        self.assertIsNone(parse_number(""))
        self.assertIsNone(parse_number("abc"))
        self.assertEqual(parse_number("0"), 0.0)
        self.assertEqual(parse_number("0.00"), 0.0)
        self.assertEqual(parse_number("+6.54"), 6.54)
        self.assertEqual(parse_number("152,678.98"), 152678.98)
        self.assertEqual(parse_number("47.66%"), 47.66)
        self.assertEqual(format_money(152678.98, "net"), "₹1,52,678.98")
        self.assertIsNone(parse_number(""))

    def test_shipped_files_keep_tony_headers(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        with (root / "posist_daily.csv").open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            self.assertEqual(tuple(next(reader)), POSIST_COLUMNS)
            rows = list(reader)
            self.assertEqual(len(rows), 3373)
            stores = {row[0] for row in rows}
            dates = {row[1] for row in rows}
            self.assertEqual(len(stores), 30)
            self.assertEqual(min(dates), "2026-09-04")
            self.assertEqual(max(dates), "2026-12-27")
            self.assertTrue(all(row[2] == "" for row in rows))
            sep30 = [row for row in rows if row[1] == "2026-09-30"]
            self.assertEqual(len(sep30), 30)
            region_at = POSIST_COLUMNS.index("region")
            east = [row for row in sep30 if row[region_at] == "East"]
            self.assertEqual(len(east), 16)
            self.assertEqual(round(sum(float(row[3]) for row in east), 2), 755019.97)
            self.assertEqual(sum(int(float(row[4])) for row in east), 1555)
        with (root / "sales_pred_vs_actual.csv").open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            self.assertEqual(tuple(reader.fieldnames), SHIPPED_CALENDAR_COLUMNS)
            calendar_rows = list(reader)
            self.assertEqual(len(calendar_rows), 2600)
            stores = {row["store"] for row in calendar_rows}
            self.assertEqual(len(stores), 31)
            self.assertNotIn("GK1 Cloud Kitchen (02/0002)", stores)
            self.assertNotIn("Chattarpur (02/0005)", stores)
            self.assertEqual(min(row["date"] for row in calendar_rows), "2026-10-03")
            self.assertEqual(max(row["date"] for row in calendar_rows), "2026-12-27")
            self.assertTrue(all(row["actual_net"] == "" for row in calendar_rows))
            self.assertTrue(all(row["variance_vs_mid"] == "" for row in calendar_rows))
            self.assertTrue(all(row["variance_pct"] == "" for row in calendar_rows))
            self.assertEqual(sum(1 for row in calendar_rows if row["pred_mid"]), 2512)
            absent = [row for row in calendar_rows if row["status"] == "not_on_deployment_report"]
            self.assertEqual(len(absent), 78)
            self.assertEqual({row["store"] for row in absent}, {"Dosa Coffee - Events & Catering"})
            events_filled = [
                (row["date"], row["actual_gross"])
                for row in calendar_rows
                if row["store"] == "Dosa Coffee - Events & Catering" and row["actual_gross"]
            ]
            self.assertEqual(events_filled, [
                ("2026-11-08", "29999.71"),
                ("2026-11-19", "34999.98"),
                ("2026-11-26", "180598.12"),
                ("2026-12-06", "18219.11"),
                ("2026-12-07", "34278.24"),
                ("2026-12-08", "46757.74"),
                ("2026-12-09", "42137.88"),
                ("2026-12-17", "18219.21"),
            ])
        with (root.parent / "posist" / "sales_pred_vs_actual.csv").open(encoding="utf-8-sig", newline="") as handle:
            network = {row["date"]: row for row in csv.DictReader(handle)}
        october = network["2026-10-10"]
        self.assertEqual(october["actual_net_L"], "21.16")
        self.assertEqual(october["variance_vs_mid_L"], "4.66")
        self.assertEqual(october["variance_pct"], "28.3")
        self.assertEqual(october["status"], "actual")
        self.assertIn("₹21.16L", october["notes"])
        self.assertIn("4,453 bills", october["notes"])
        self.assertIn("pulled 11 Oct 2026 07:48 IST", october["notes"])

    def test_login_required(self):
        anon = self.app.test_client()
        response = anon.get("/store-health")
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.headers["Location"])

    def test_index_has_seven_boxes_and_no_store_or_figures(self):
        html = self.get("/store-health")
        order = [
            'id="posist"',
            'id="menu-mix"',
            'id="mystery-audit"',
            'id="staff"',
            'id="famepilot"',
            'id="reelo"',
            'id="insights"',
            'id="sales-calendar"',
        ]
        positions = [html.index(marker) for marker in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("Choose a store", html)
        self.assertIn(">Choose a store</option>", html)
        self.assertRegex(html, r'<option value=""[^>]*selected')
        self.assertNotIn("Sector 3, Salt Lake", html)
        self.assertNotIn("Gurgaon Sec-15", html)
        self.assertIn("posist_daily.csv is missing.", html)
        self.assertIn("sales_pred_vs_actual.csv is missing.", html)
        self.assertNotIn("File last saved", html)
        self.assertNotIn("Newest date in the file", html)
        self.assertEqual(html.count("<optgroup"), 0)
        self.assertEqual(cell(html, "gross"), "")
        self.assertEqual(cell(html, "bills"), "")
        self.assertEqual(cell(html, "apb"), "")
        self.assertNotIn("Week over week", html)
        self.assertNotIn('data-field="void_bills"', html)
        self.assertNotIn("Expected live", html)
        self.assertNotIn("Further file warnings", html)
        self.assertEqual(cell(html, "primary_lead"), "")
        self.assertEqual(cell(html, "active_employees"), "")
        self.assertEqual(cell(html, "rating"), "")
        self.assertEqual(cell(html, "review_count"), "")
        self.assertEqual(cell(html, "main_threat"), "")
        self.assertNotIn("62912", html)
        self.assertIn("Choose a store to see its mystery audit.", html)
        self.assertIn("mystery_audit.csv is missing.", html)
        self.assertIn("keka.csv is missing.", html)
        self.assertIn("keka_active.csv is missing.", html)
        self.assertIn("A blank is unmatched, not zero.", html)
        self.assertNotIn("Headcount is registered employees", html)
        self.assertNotIn("Registered employees", html)
        self.assertIn("not a confirmed single store manager.", html)
        self.assertIn("reelo.csv is missing.", html)
        self.assertIn("famepilot.csv is missing.", html)
        self.assertIn("Holiday calendar", html)
        self.assertIn("Local current affairs", html)
        self.assertIn("Weather", html)
        self.assertNotIn('id="range-start"', html)
        self.assertNotIn('id="range-end"', html)
        self.assertNotIn("Show range", html)
        self.assertEqual(len(re.findall(r'data-field="actual_gross" data-date="', html)), 0)
        self.assertIn("Choose a store to see the predicted band and Actual Gross.", html)

    def test_sample_row_renders_and_missing_calendar_cells_stay_blank(self):
        self.write("posist_daily.csv", POSIST_HEADER + "\n" + SAMPLE_POSIST + "\n")
        self.write(
            "sales_pred_vs_actual.csv",
            CALENDAR_HEADER
            + "\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-02,Fri,A,,,70000,62912.34,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-03,Sat,B,100,200,150,0,-150,-100,actual,,closed till 9\n"
            + ",2026-10-02,Fri,A,1,2,3,4,1,1,pending,network driver,network note\n",
        )
        html = self.get(
            f"/store-health/{GURGAON_SLUG}?start=2026-10-01&end=2026-10-03&day=2026-10-02"
        )
        self.assertIn(">Gurgaon Sec-15</option>", html)
        self.assertNotIn("Dosa Coffee - Gurgaon", html)
        self.assertNotIn("Gurugram Sector-15", html)
        self.assertNotIn("Delhi-NCR", html)
        self.assertIn(">North</li>", html)
        self.assertEqual(cell(html, "posist_window"), "2 Oct 2026 through 2 Oct 2026")
        self.assertEqual(cell(html, "posist_days"), "1")
        self.assertEqual(cell(html, "posist_missing"), "")
        self.assertEqual(cell(html, "gross"), "₹67,393.99")
        self.assertEqual(cell(html, "bills"), "105")
        self.assertEqual(cell(html, "apb"), "₹641.85")
        self.assertEqual(cell(html, "apb_basis"), "Calculated: summed gross divided by summed bills")
        self.assertNotIn("599.17", html)
        self.assertNotIn('data-field="net"', html)
        self.assertNotIn('data-field="net_wow_pct"', html)
        self.assertNotIn('data-field="unsettled_amount"', html)
        self.assertNotIn('data-field="void_bills"', html)
        self.assertNotIn("Last same weekday", html)
        self.assertNotIn("Week over week", html)
        self.assertNotIn(">Unsettled<", html)
        self.assertNotIn(">Voids<", html)
        self.assertNotIn('data-field="source"', html)
        self.assertNotIn('data-field="provisional"', html)
        self.assertNotIn('id="posist-day"', html)
        self.assertNotIn("7,087", html)
        self.assertNotIn('data-date="2026-10-01"', html)
        self.assertNotIn('data-date="2026-10-02"', html)
        self.assertEqual(len(re.findall(r'data-field="actual_gross" data-date="', html)), 30)
        self.assertIn("<span>Actual Gross</span>", html)
        self.assertNotIn("<span>Actual</span>", html)
        self.assertEqual(cell(html, "actual_gross", "2026-10-04"), "")
        self.assertFalse(has_field(html, "actual_net", "2026-10-04"))
        self.assertEqual(cell(html, "pred_mid", "2026-10-04"), "")
        self.assertNotIn("₹67,393.99", html[html.index('id="sales-calendar"'):])
        self.assertEqual(cell(html, "actual_gross", "2026-10-03"), "")
        self.assertEqual(cell(html, "actual_net", "2026-10-03"), "₹0")
        self.assertEqual(cell(html, "variance_vs_mid", "2026-10-03"), "-₹150")
        self.assertEqual(cell(html, "variance_pct", "2026-10-03"), "-100%")
        self.assertEqual(cell(html, "status", "2026-10-03"), "Actual")
        self.assertEqual(cell(html, "notes", "2026-10-03"), "closed till 9")
        self.assertNotIn("network driver", html)
        self.assertNotIn("No daily Posist row", html)
        self.assertIn("No mystery audit is on file for this store.", html)
        self.assertEqual(cell(html, "primary_lead"), "")
        self.assertEqual(cell(html, "active_employees"), "")
        self.assertEqual(cell(html, "rating"), "")
        self.assertEqual(cell(html, "main_threat"), "")
        self.assertIn("reelo.csv is missing.", html)
        self.assertIn("famepilot.csv is missing.", html)
        self.assertNotIn("No ops, CRM, or cost insights are on file for this store.", html)
        self.assertIn("Find what cut that bill count before the next same weekday.", html)
        self.assertIn("-4.55%", html)
        self.assertIn("105 bills", html)
        self.assertIn("110 on the last same weekday", html)
        self.assertIn("Clear the 5 unsettled bills (₹4,048) before the next close.", html)
        self.assertIn("net was +6.54%", html)
        self.assertIn("₹62,912.34", html)
        self.assertIn("₹59,049.24", html)
        self.assertIn("APB is ₹641.85, calculated as gross divided by bills.", html)
        self.assertIn("There is no mystery audit score to act on.", html)
        self.assertIn("Void bills are 0. Leave voids alone.", html)
        self.assertIn("variance versus mid is -₹150", html)
        self.assertNotIn("famepilot.csv is not on file", html)
        self.assertNotIn("do not treat", html)
        self.assertNotIn("Void bills are blank", html)
        self.assertNotIn("mystery_audit.csv is not on file", html)
        self.assertNotIn("no margin action", html)
        self.assertIn(">Print<", html)
        self.assertNotIn("7,087", html)

    def test_other_store_does_not_inherit_the_sample(self):
        self.write("posist_daily.csv", POSIST_HEADER + "\n" + SAMPLE_POSIST + "\n")
        self.write(
            "posist_daily.csv",
            Path(self.data.name, "posist_daily.csv").read_text(encoding="utf-8")
            + '"Sector 3, Salt Lake",2026-10-02,,1000,,,,,,,,,,,,,\n',
        )
        html = self.get("/store-health?store=sector-3-salt-lake&start=2026-10-02&end=2026-10-02&day=2026-10-02")
        self.assertEqual(cell(html, "gross"), "₹1,000")
        self.assertEqual(cell(html, "bills"), "")
        self.assertEqual(cell(html, "apb"), "")
        self.assertNotIn('data-field="net"', html)
        self.assertNotIn("62,912", html)
        self.assertIn(">Sector 3, Salt Lake</option>", html)

    def test_net_only_row_is_not_shown_as_gross(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER + "\nGurgaon Sec-15 (02/0010),2026-10-02,1234,,,,,,,,,,,,,,,,North\n",
        )
        html = self.get(f"/store-health/{GURGAON_SLUG}")
        self.assertIn("<h3>Gross</h3>", html)
        self.assertNotIn("<h3>Net</h3>", html)
        self.assertEqual(cell(html, "gross"), "")
        self.assertNotIn('data-field="net"', html)

    def test_blank_day_for_a_chosen_store(self):
        self.write("posist_daily.csv", POSIST_HEADER + "\n" + SAMPLE_POSIST + "\n")
        html = self.get(f"/store-health/{GURGAON_SLUG}?start=2026-10-01&end=2026-10-01&day=2026-10-01")
        self.assertNotIn("No daily Posist row", html)
        self.assertNotIn('id="posist-day"', html)
        self.assertEqual(cell(html, "posist_window"), "2 Oct 2026 through 2 Oct 2026")
        self.assertEqual(cell(html, "posist_days"), "1")
        self.assertEqual(cell(html, "gross"), "₹67,393.99")
        self.assertEqual(cell(html, "bills"), "105")
        self.assertEqual(cell(html, "apb"), "₹641.85")
        self.assertEqual(cell(html, "apb_basis"), "Calculated: summed gross divided by summed bills")
        self.assertNotIn("599.17", html)
        self.assertNotIn('id="range-start"', html)
        self.assertNotIn("in this range", html)
        self.assertNotIn('data-date="2026-10-01"', html)

    def test_window_apb_uses_summed_gross_over_summed_bills(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER
            + "\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-01,,200,1,50,,,,,,,,,,,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-02,,300,3,900,,,,,,,,,,,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-03,,0,0,,,,,,,,,,,,,,,,\n",
        )
        loaded, _warnings = load_posist(self.data.name)
        self.assertIsNone(loaded[("Gurgaon Sec-15 (02/0010)", date(2026, 10, 3))]["apb"])
        self.assertEqual(loaded[("Gurgaon Sec-15 (02/0010)", date(2026, 10, 3))]["bills"], 0)
        html = self.get(f"/store-health/{GURGAON_SLUG}")
        self.assertEqual(cell(html, "gross"), "₹500")
        self.assertEqual(cell(html, "bills"), "4")
        self.assertEqual(cell(html, "apb"), "₹125")
        self.assertEqual(cell(html, "apb_basis"), "Calculated: summed gross divided by summed bills")
        self.assertNotIn("₹475", html)
        self.assertNotIn("₹950", html)
        self.assertNotIn("₹0", cell(html, "apb") or "x")
        self.write(
            "posist_daily.csv",
            POSIST_HEADER + "\nGurgaon Sec-15 (02/0010),2026-10-01,,0,0,,,,,,,,,,,,,,,,\n",
        )
        blank = self.get(f"/store-health/{GURGAON_SLUG}")
        self.assertEqual(cell(blank, "bills"), "0")
        self.assertEqual(cell(blank, "apb"), "")
        self.assertEqual(cell(blank, "apb_basis"), "Calculated: summed gross divided by summed bills")

    def test_date_range_and_feed_only_store(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER + "\nDosa Coffee - New Outlet (09/0007),2026-10-02,,10,,,,,,,,,,,,,,\n",
        )
        self.write("sales_pred_vs_actual.csv", CALENDAR_HEADER + "\n")
        html = self.get("/store-health?start=2026-10-05&end=2026-10-01")
        self.assertNotIn('id="range-start"', html)
        self.assertNotIn("The end date is before the start date.", html)
        self.assertNotIn('data-date="2026-10-05"', html)
        listed = self.get("/store-health")
        self.assertIn("Dosa Coffee - New Outlet (09/0007)", listed)
        opened = self.get("/store-health?store=dosa-coffee-new-outlet-09-0007&day=2026-10-02&start=2026-10-02&end=2026-10-02")
        self.assertEqual(cell(opened, "gross"), "₹10")
        self.assertIn(">New Outlet 09/0007</option>", opened)
        self.assertNotIn(">North</li>", opened)
        self.assertNotIn(">East</li>", opened)

    def test_last_row_wins_and_bad_number_stays_blank(self):
        text = (
            POSIST_HEADER
            + "\nKalikapur,2026-10-02,10,20,1,2,3,4,5,6,7,8,9,10,1,live,true\n"
            + "Kalikapur,2026-10-02,abc,20,1,2,3,4,5,6,7,8,9,10,1,live,true\n"
        )
        self.write("posist_daily.csv", text)
        rows, warnings = load_posist(self.data.name)
        row = rows[("Kalikapur", date(2026, 10, 2))]
        self.assertIsNone(row["net"])
        self.assertEqual(row["gross"], 20)
        self.assertEqual(row["void_bills"], 1)
        self.assertTrue(any("not a number" in warning for warning in warnings))
        self.assertTrue(any("more than one row" in warning for warning in warnings))

    def test_network_file_without_store_is_not_applied(self):
        self.write(
            "sales_pred_vs_actual.csv",
            "date,weekday,tier,pred_low,pred_high,pred_mid,actual_net,variance_vs_mid,variance_pct,status,drivers,notes\n"
            "2026-10-02,Fri,A,1,2,3,4,5,6,pending,network only,note\n",
        )
        rows, warnings = load_calendar(self.data.name)
        self.assertEqual(rows, {})
        self.assertTrue(any("no store column" in warning for warning in warnings))

    def test_existing_tools_still_open(self):
        html = self.get("/dashboard")
        self.assertNotIn(">Store Health<", html)
        self.assertNotIn("Scorecard", html)
        self.assertIn(">Procurement</span>", html)
        self.get("/upload")
        self.get("/ingredient-tracker/")
        self.get("/ingredient-tracker/upload")
        self.get("/store-health")
        self.get("/location-finder")

    def test_empty_files_do_not_invent_a_timestamp(self):
        self.write("posist_daily.csv", POSIST_HEADER + "\n")
        self.write("sales_pred_vs_actual.csv", CALENDAR_HEADER + "\n")
        html = self.get("/store-health")
        self.assertIn("posist_daily.csv is empty.", html)
        self.assertIn("sales_pred_vs_actual.csv is empty.", html)
        self.assertNotIn("File last saved", html)
        self.assertNotIn("Newest date in the file", html)
        self.assertEqual(html.count("<optgroup"), 0)

    def test_store_share_calendar_shows_the_band_and_leaves_actual_blank(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        os.environ["STORE_HEALTH_DATA_DIR"] = str(root)
        index = self.get("/store-health")
        ideal = self.get(f"/store-health/{self._option_slug(index, 'Dosa Coffee - Ideal Plaza (01/0001)')}")
        self.assertNotIn('data-field="calendar_share_label"', ideal)
        self.assertNotIn('id="range-start"', ideal)
        self.assertNotIn("Show range", ideal)
        self.assertNotIn("3 Oct 2026 through 1 Nov 2026", ideal)
        self.assertNotIn("Actual Net is filled on", ideal)
        self.assertIn("2026-10-03", ideal)
        self.assertIn("2026-11-01", ideal)
        self.assertEqual(len(re.findall(r'data-field="actual_gross" data-date="', ideal)), 30)
        self.assertEqual(len(re.findall(r'data-field="actual_net" data-date="', ideal)), 0)
        self.assertEqual(cell(ideal, "pred_low", "2026-10-03"), "₹77,206.26")
        self.assertEqual(cell(ideal, "pred_mid", "2026-10-03"), "₹87,734.39")
        self.assertEqual(cell(ideal, "pred_high", "2026-10-03"), "₹98,262.52")
        self.assertEqual(cell(ideal, "actual_gross", "2026-10-03"), "₹1,28,173.40")
        self.assertEqual(cell(ideal, "variance_vs_mid", "2026-10-03"), "")
        self.assertEqual(cell(ideal, "variance_pct", "2026-10-03"), "")
        self.assertEqual(cell(ideal, "tier", "2026-10-03"), "Weather caution")
        self.assertEqual(cell(ideal, "drivers", "2026-10-03"), "Normal weekend tier, with first-week Kolkata rain risk")
        self.assertEqual(cell(ideal, "status", "2026-10-03"), "Gross is in")
        self.assertEqual(cell(ideal, "weekday", "2026-10-03"), "Saturday")
        self.assertIn("not a separate store model", cell(ideal, "notes", "2026-10-03"))
        self.assertNotEqual(cell(ideal, "pred_mid", "2026-11-01"), "")
        self.assertEqual(cell(ideal, "actual_gross", "2026-11-01"), "₹1,99,467.59")

        tier_borders = {
            "2026-10-03": ("Weather caution", "tier-weather-caution", "#e8b931"),
            "2026-10-10": ("Puja / festive", "tier-puja-festive", "#f472b6"),
            "2026-10-25": ("Holiday", "tier-holiday", "#7c6af7"),
            "2026-10-27": ("Working weekday", "tier-working-weekday", "#8b949e"),
            "2026-10-31": ("Weekend", "tier-weekend", "#3db8e0"),
        }
        for day, (name, css_class, colour) in tier_borders.items():
            self.assertEqual(cell(ideal, "tier", day), name)
            self.assertIn(css_class, calendar_cell_class(ideal, day))
            self.assertIn(f".cal-cell.{css_class} {{ border: 3px solid {colour}; }}", ideal)
            self.assertFalse(has_field(ideal, "actual_net", day))
        self.assertEqual(len({item[1] for item in tier_borders.values()}), 5)
        for _name, css_class, _colour in tier_borders.values():
            rule = re.search(rf"\.cal-cell\.{css_class}\s*\{{([^}}]*)\}}", ideal)
            self.assertIsNotNone(rule, css_class)
            self.assertNotIn("background", rule.group(1))

        salt = self.get(f"/store-health/{self._option_slug(index, 'Dosa Coffee - Salt Lake (002)')}")
        for day, (_name, css_class, _colour) in tier_borders.items():
            self.assertEqual(calendar_cell_class(ideal, day).split()[1], css_class)
            self.assertIn(css_class, calendar_cell_class(salt, day))

        events = self.get(f"/store-health/{self._option_slug(index, 'Dosa Coffee - Events & Catering')}")
        for day, (_name, css_class, _colour) in tier_borders.items():
            self.assertIn(css_class, calendar_cell_class(events, day))
            self.assertEqual(cell(events, "pred_mid", day), "")
            self.assertEqual(cell(events, "actual_gross", day), "")
        self.assertEqual(cell(events, "pred_low", "2026-10-03"), "")
        self.assertEqual(cell(events, "pred_mid", "2026-10-03"), "")
        self.assertEqual(cell(events, "pred_high", "2026-10-03"), "")
        self.assertEqual(cell(events, "actual_gross", "2026-10-03"), "")
        self.assertEqual(cell(events, "status", "2026-10-03"), "Not on the deployment report")
        self.assertIn("Blank is not zero.", cell(events, "notes", "2026-10-03"))
        self.assertIn("Not on the Posist historical deployment report", cell(events, "calendar_absent_note"))
        self.assertNotIn("₹0", events[events.index('id="sales-calendar"'):])

        for label in (
            "GK1 Cloud Kitchen (02/0002)",
            "Chattarpur (02/0005)",
        ):
            page = self.get(f"/store-health/{self._option_slug(index, label)}")
            row = find_store(label)
            self.assertEqual(row["status"], "closed", label)
            self.assertEqual(store_gaps(row), [], label)
            for day, (_name, css_class, _colour) in tier_borders.items():
                self.assertTrue(calendar_cell_class(page, day).startswith("cal-cell"), label)
                self.assertNotIn(css_class, calendar_cell_class(page, day), label)
                self.assertEqual(cell(page, "pred_mid", day), "", label)
                self.assertEqual(cell(page, "actual_gross", day), "", label)
                self.assertEqual(cell(page, "status", day), "", label)
                self.assertEqual(cell(page, "notes", day), "", label)
                self.assertEqual(cell(page, "tier", day), "", label)
            self.assertNotIn('data-field="calendar_absent_note"', page, label)
            self.assertNotIn("Blank is not zero.", page, label)
            self.assertNotIn("Not on the Posist historical deployment report", page, label)
            self.assertIn("Not on the Posist deployment report.", page, label)
            self.assertNotIn("₹0", page[page.index('id="sales-calendar"'):], label)

    def test_calendar_only_name_stays_out_of_the_picker(self):
        self.write("posist_daily.csv", POSIST_HEADER + "\n" + SAMPLE_POSIST + "\n")
        self.write(
            "sales_pred_vs_actual.csv",
            CALENDAR_HEADER + "\nDosa Coffee - Calendar Only (09/0099),2026-10-02,Friday,,,,,,10,,,,,\n",
        )
        html = self.get("/store-health")
        self.assertNotIn("Calendar Only", html)
        self.assertIn(">Gurgaon Sec-15</option>", html)

    def test_tony_drop_uses_exact_labels_and_last_updated(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        os.environ["STORE_HEALTH_DATA_DIR"] = str(root)
        html = self.get("/store-health")
        with (root / "posist_daily.csv").open(encoding="utf-8-sig", newline="") as handle:
            names = [row["store"] for row in csv.DictReader(handle)]
        self.assertEqual(len(set(names)), 30)
        loaded, loaded_warnings = load_posist(root)
        self.assertEqual(len(loaded), 3373)
        self.assertFalse(any("source is" in warning for warning in loaded_warnings))
        self.assertFalse(any("status is" in warning for warning in loaded_warnings))
        sources = {row["source"] for row in loaded.values()}
        self.assertEqual(sources, {"historical-total-revenue", "insights-deployments-list", "alfred-daily-sales"})
        closed_rows = [
            row for row in loaded.values()
            if row["store"] == "Dosa Coffee - Food Truck - 1 (0008)"
            and row["date"].isoformat() in {
                "2026-10-11", "2026-10-16", "2026-10-17", "2026-10-18",
                "2026-10-19", "2026-10-20", "2026-10-24", "2026-10-25",
            }
        ]
        self.assertEqual(len(closed_rows), 8)
        self.assertTrue(all(row["source"] == "insights-deployments-list" for row in closed_rows))
        self.assertTrue(all((row["notes"] or "").startswith("Closed") for row in closed_rows))
        self.assertTrue(all(row["gross"] == 0 and row["bills"] == 0 for row in closed_rows))
        self.assertTrue(all(row["net"] is None for row in loaded.values()))
        blank_gross = sorted(
            (row["store"], row["date"].isoformat())
            for row in loaded.values()
            if row["gross"] is None
        )
        self.assertEqual(
            blank_gross,
            [
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-09"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-08"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-14"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-15"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-21"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-22"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-28"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-29"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-06"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-13"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-20"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-26"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-27"),
                ("Dosa Coffee - New Town - Cloud Kitchen (01/0013)", "2026-11-19"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-11"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-12"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-13"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-14"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-15"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-04"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-05"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-06"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-07"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-08"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-09"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-10"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-11"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-12"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-13"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-14"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-15"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-16"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-17"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-18"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-19"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-20"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-21"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-22"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-23"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-24"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-25"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-26"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-27"),
                ("Sec 143 Noida (02/0006)", "2026-10-09"),
            ],
        )
        truck_nov8 = loaded[("Dosa Coffee - Food Truck - 1 (0008)", date(2026, 11, 8))]
        self.assertIsNone(truck_nov8["gross"])
        self.assertIsNone(truck_nov8["bills"])
        self.assertNotEqual(truck_nov8["gross"], 0)
        blank_apb = [row for row in loaded.values() if row["apb"] is None]
        self.assertEqual(
            sorted((row["store"], row["date"].isoformat()) for row in blank_apb),
            [
                ("Connaught place (02/0012)", "2026-10-10"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-09-04"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-09-26"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-04"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-09"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-10"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-11"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-16"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-17"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-18"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-19"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-20"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-24"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-25"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-10-31"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-01"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-07"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-08"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-11"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-14"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-15"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-21"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-22"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-28"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-11-29"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-05"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-06"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-12"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-13"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-15"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-19"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-20"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-25"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-26"),
                ("Dosa Coffee - Food Truck - 1 (0008)", "2026-12-27"),
                ("Dosa Coffee - New Town - Cloud Kitchen (01/0013)", "2026-11-19"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-10"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-11"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-12"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-13"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-14"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-11-15"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-03"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-04"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-05"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-06"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-07"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-08"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-09"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-10"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-11"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-12"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-13"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-14"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-15"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-16"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-17"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-18"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-19"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-20"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-21"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-22"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-23"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-24"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-25"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-26"),
                ("Dosa Coffee - Rosedale Plaza(0006)", "2026-12-27"),
                ("Sec 143 Noida (02/0006)", "2026-10-09"),
            ],
        )
        held_out = {
            "Connaught place (02/0012)",
            "Gurgaon DLF (02/0009)",
            "Dosa Coffee - Food Truck - 1 (0008)",
        }
        held = [row for row in loaded.values() if row["date"].isoformat() == "2026-10-10" and row["store"] in held_out]
        self.assertEqual(len(held), 3)
        self.assertTrue(all(row["bills_wow_pct"] is None and row["apb_wow_pct"] is None for row in held))
        self.assertTrue(all(row["bills"] in (0, None) for row in blank_apb))
        from app.owner_names import public_name
        for name in names:
            shown = (public_name(name) or name).split(" (")[0]
            self.assertIn(f">{html_lib.escape(shown)}</option>", html)
        self.assertIn('data-posist-state="ready"', html)
        self.assertIn('data-calendar-state="ready"', html)
        self.assertRegex(
            cell(html, "posist_saved_at"),
            r"\d{1,2} [A-Z][a-z]{2} \d{4}, \d{1,2}:\d{2} (am|pm) IST",
        )
        self.assertRegex(html, r'<option value=""[^>]*selected')
        self.assertEqual(cell(html, "gross"), "")
        self.assertEqual(cell(html, "posist_window"), "28 Nov 2026 through 27 Dec 2026")
        self.assertIn("The report was likely pulled before close.", html)
        self.assertNotIn("57907", html)
        self.assertNotIn("57,907", html)
        self.assertNotIn("39281", html)
        self.assertNotIn("39,281", html)
        self.assertNotIn("missing 30 Sep", html)
        self.assertNotIn("East is missing", html)
        self.assertNotIn('id="posist-day"', html)
        self.assertIn(">GK1 Cloud Kitchen</option>", html)
        self.assertIn(">Chattarpur</option>", html)
        self.assertIn(">Events &amp; Catering</option>", html)

        match = re.search(r'<option value="([^"]+)"[^>]*>Connaught place</option>', html)
        self.assertIsNotNone(match)
        page = self.get(f"/store-health/{match.group(1)}?start=2026-10-02&end=2026-10-02&day=2026-10-02")
        self.assertEqual(cell(page, "gross"), "₹42,61,420.78")
        self.assertEqual(cell(page, "bills"), "6,196")
        self.assertEqual(cell(page, "apb"), "₹687.77")
        self.assertEqual(cell(page, "apb_basis"), "Calculated: summed gross divided by summed bills")
        self.assertNotIn("₹20,255.73", page)
        self.assertNotIn("₹698.47", page)
        self.assertNotIn('data-field="net"', page)
        self.assertNotIn('data-field="void_bills"', page)
        self.assertNotIn("Week over week", page)
        self.assertNotIn("Last same weekday", page)
        self.assertNotIn("Expected live", page)
        self.assertNotIn("historical-total-revenue", page)
        self.assertNotIn("Further file warnings", page)
        self.assertEqual(cell(page, "posist_window"), "28 Nov 2026 through 27 Dec 2026")
        self.assertEqual(cell(page, "day_badge", "2026-10-10"), "Protest-affected")
        self.assertIn('data-field="day_badge" data-date="2026-10-10">Protest-affected', page)
        self.assertEqual(cell(page, "posist_days"), "30")
        self.assertEqual(cell(page, "posist_missing"), "")
        self.assertNotIn("Not a full window", page)
        self.assertNotIn("Not on the Posist deployment report", page)
        self.assertIn(">North</li>", page)
        self.assertNotIn('data-date="2026-10-02"', page)
        self.assertNotIn('id="range-start"', page)
        self.assertNotIn("Show range", page)
        self.assertNotIn("3 Oct 2026 through 1 Nov 2026", page)

        ideal = self.get(f"/store-health/{self._option_slug(html, 'Dosa Coffee - Ideal Plaza (01/0001)')}")
        self.assertEqual(cell(ideal, "gross"), "₹35,33,124.33")
        self.assertEqual(cell(ideal, "bills"), "8,065")
        self.assertEqual(cell(ideal, "apb"), "₹438.08")
        self.assertNotIn("Protest-affected", ideal)
        self.assertEqual(cell(ideal, "apb_basis"), "Calculated: summed gross divided by summed bills")
        self.assertNotIn("₹13,593.25", ideal)
        self.assertNotIn("₹468.73", ideal)
        self.assertEqual(cell(ideal, "posist_days"), "30")
        salt = self.get(f"/store-health/{self._option_slug(html, 'Dosa Coffee - Salt Lake (002)')}")
        self.assertEqual(cell(salt, "gross"), "₹29,75,352.92")
        self.assertEqual(cell(salt, "bills"), "5,726")
        self.assertEqual(cell(salt, "apb"), "₹519.62")
        self.assertEqual(cell(salt, "posist_days"), "30")
        gurgaon = self.get(f"/store-health/{self._option_slug(html, 'Gurgaon Sec-15 (02/0010)')}")
        self.assertEqual(cell(gurgaon, "gross"), "₹16,65,519.12")
        self.assertEqual(cell(gurgaon, "bills"), "3,359")
        self.assertEqual(cell(gurgaon, "apb"), "₹495.84")
        new_town = self.get(
            f"/store-health/{self._option_slug(html, 'Dosa Coffee - New Town - Cloud Kitchen (01/0013)')}"
        )
        self.assertEqual(cell(new_town, "posist_days"), "30")
        self.assertEqual(cell(new_town, "gross"), "₹12,58,302.19")
        self.assertEqual(cell(new_town, "bills"), "3,328")
        self.assertEqual(cell(new_town, "posist_missing"), "")
        truck = self.get(f"/store-health/{self._option_slug(html, 'Dosa Coffee - Food Truck - 1 (0008)')}")
        self.assertEqual(cell(truck, "posist_days"), "30")
        self.assertEqual(cell(truck, "gross"), "₹86,474.98")
        self.assertEqual(cell(truck, "bills"), "546")
        self.assertEqual(cell(truck, "apb"), "₹158.38")
        self.assertEqual(cell(truck, "day_badge", "2026-10-10"), "Status unknown")
        self.assertIn('data-field="day_badge" data-date="2026-10-10">Status unknown', truck)
        self.assertEqual(cell(truck, "day_badge", "2026-10-18"), "Closed")
        self.assertEqual(cell(truck, "status", "2026-10-18"), "Closed")
        self.assertEqual(cell(truck, "status", "2026-10-11"), "Closed")
        self.assertEqual(cell(truck, "actual_gross", "2026-10-18"), "")
        self.assertEqual(cell(truck, "status", "2026-10-24"), "Closed")
        self.assertEqual(cell(truck, "status", "2026-10-25"), "Closed")
        self.assertEqual(cell(truck, "actual_gross", "2026-10-24"), "")
        self.assertEqual(cell(truck, "actual_gross", "2026-10-25"), "")
        self.assertEqual(cell(truck, "day_badge", "2026-10-24"), "Closed")
        self.assertEqual(cell(truck, "day_badge", "2026-10-25"), "Closed")
        # 12 Dec is a real ₹0; 13 Dec is blank. The page notes now cover the latest days,
        # so check the shipped rows themselves.
        truck_days = {
            row["date"]: row["gross"]
            for row in loaded.values()
            if row["store"] == "Dosa Coffee - Food Truck - 1 (0008)"
        }
        truck_days = {
            (day.isoformat() if hasattr(day, "isoformat") else day): value
            for day, value in truck_days.items()
        }
        self.assertEqual(truck_days["2026-12-12"], 0)
        self.assertIsNone(truck_days["2026-12-13"])
        self.assertNotIn("On 13 Dec 2026, gross was ₹0", truck)
        self.assertEqual(
            cell(truck, "posist_missing"),
            "",
        )
        faridabad = self.get(f"/store-health/{self._option_slug(html, 'Sec 15 Faridabad (02/0007)')}")
        self.assertEqual(cell(faridabad, "posist_days"), "0")
        self.assertEqual(cell(faridabad, "gross"), "")
        self.assertEqual(cell(faridabad, "posist_missing"), "")
        self.assertEqual(cell(faridabad, "day_badge", "2026-10-23"), "Closed")
        self.assertEqual(cell(faridabad, "day_badge", "2026-10-25"), "Closed")
        self.assertEqual(cell(faridabad, "status", "2026-10-23"), "Closed")
        self.assertEqual(cell(faridabad, "status", "2026-10-22"), "Gross is in")
        self.assertEqual(cell(faridabad, "actual_gross", "2026-10-23"), "")
        self.assertEqual(cell(faridabad, "actual_gross", "2026-10-25"), "")
        self.assertNotIn("₹0", faridabad[faridabad.index('id="sales-calendar"'):])

        for label in (
            "GK1 Cloud Kitchen (02/0002)",
            "Chattarpur (02/0005)",
            "Dosa Coffee - Events & Catering",
        ):
            absent = self.get(f"/store-health/{self._option_slug(html, label)}")
            self.assertIn("Not on the Posist deployment report.", absent)
            self.assertEqual(cell(absent, "gross"), "", label)
            self.assertEqual(cell(absent, "bills"), "", label)
            self.assertEqual(cell(absent, "apb"), "", label)
            self.assertNotIn("₹0", absent[absent.index('id="posist"'):absent.index('id="mystery-audit"')], label)
            self.assertEqual(cell(absent, "posist_days"), "", label)
            self.assertNotIn("Days summed:", absent)
            self.assertNotIn(">East</li>", absent)
            self.assertNotIn(">North</li>", absent)

    def _pdf_text(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.data[:300])
        self.assertEqual(response.mimetype, "application/pdf")
        reader = PdfReader(io.BytesIO(response.data))
        return "\n".join(page.extract_text() or "" for page in reader.pages)

    def _option_slug(self, html, label):
        from app.owner_names import public_name
        clean = public_name(label)
        match = re.search(
            rf'<option value="([^"]+)"[^>]*data-raw-label="{re.escape(html_lib.escape(label))}"[^>]*>',
            html,
        ) or re.search(
            rf'<option value="([^"]+)"[^>]*>{re.escape(html_lib.escape(clean))}</option>',
            html,
        )
        self.assertIsNotNone(match, label)
        return match.group(1)

    def test_ambiguous_short_label_is_not_applied(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER
            + "\n"
            + "Dosa Coffee - Salt Lake (002),2026-10-02,1,,,,,,,,,,,,,,,,East\n"
            + "Dosa Coffee - Salt Lake Sec-1 (0009),2026-10-02,2,,,,,,,,,,,,,,,,East\n"
            + "Gurgaon Sec 10 (02/0014),2026-10-02,3,,,,,,,,,,,,,,,,North\n",
        )
        self.write(
            "keka.csv",
            "posist_store,keka_location,headcount,primary_lead,other_leads,match_status,note\n"
            "Salt Lake,Somewhere,10,Should Not Attach,none,matched,note\n"
            "Gurgaon Sec 10,Gurgaon Sec 10,99,Anil Singh Bisht (ARM),none,matched,note\n",
        )
        self.write(
            "keka_active.csv",
            "posist_store,active_employees,keka_location,match_status,definition\n"
            "Salt Lake,5,Somewhere,matched,definition\n"
            "Gurgaon Sec 10,7,Gurgaon Sec 10,matched,definition\n",
        )
        index = self.get("/store-health")
        salt = self._option_slug(index, "Dosa Coffee - Salt Lake (002)")
        sec1 = self._option_slug(index, "Dosa Coffee - Salt Lake Sec-1 (0009)")
        sec10 = self._option_slug(index, "Gurgaon Sec 10 (02/0014)")
        salt_page = self.get(f"/store-health/{salt}?day=2026-10-02")
        sec1_page = self.get(f"/store-health/{sec1}?day=2026-10-02")
        sec10_page = self.get(f"/store-health/{sec10}?day=2026-10-02")
        self.assertEqual(cell(salt_page, "primary_lead"), "")
        self.assertEqual(cell(salt_page, "active_employees"), "")
        self.assertNotIn("Should Not Attach", salt_page)
        self.assertEqual(cell(sec1_page, "primary_lead"), "")
        self.assertNotIn("Should Not Attach", sec1_page)
        self.assertEqual(cell(sec10_page, "primary_lead"), "Anil Singh Bisht (ARM)")
        self.assertEqual(cell(sec10_page, "active_employees"), "7")
        self.assertNotIn("99", cell(sec10_page, "active_employees"))
        self.assertEqual(cell(sec10_page, "match_status"), "matched")
        self.assertIsNone(unique_store_label("Salt Lake", [
            "Dosa Coffee - Salt Lake (002)",
            "Dosa Coffee - Salt Lake Sec-1 (0009)",
        ]))
        feeds = load_feeds(self.data.name)
        self.assertTrue(any("does not match one Posist store" in warning for warning in feeds["warnings"]))
        self.assertNotIn("does not match one Posist store", salt_page)
        self.assertNotIn("does not match one Posist store", sec1_page)
        self.assertNotIn("does not match one Posist store", sec10_page)
        self.assertNotIn("Further file warnings", salt_page)

    def test_keka_and_mystery_audit_drop(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        with (root / "keka.csv").open(encoding="utf-8-sig", newline="") as handle:
            keka_rows = list(csv.DictReader(handle))
        with (root / "mystery_audit.csv").open(encoding="utf-8-sig", newline="") as handle:
            audit_rows = list(csv.DictReader(handle))
        self.assertEqual(len(keka_rows), 33)
        self.assertEqual(tuple(keka_rows[0].keys()), KEKA_COLUMNS)
        self.assertEqual(len(audit_rows), 65)
        self.assertEqual(tuple(audit_rows[0].keys()), AUDIT_COLUMNS)
        self.assertEqual(sum(1 for row in audit_rows if row["status"] == "brand aggregate"), 1)
        self.assertEqual(sum(1 for row in keka_rows if row["match_status"] == "no keka match"), 4)
        with (root / "keka_active.csv").open(encoding="utf-8-sig", newline="") as handle:
            active_rows = list(csv.DictReader(handle))
        self.assertEqual(len(active_rows), 33)
        self.assertEqual(sum(1 for row in active_rows if (row["active_employees"] or "").strip()), 27)

        os.environ["STORE_HEALTH_DATA_DIR"] = str(root)
        index = self.get("/store-health")
        self.assertIn("A blank is unmatched, not zero.", index)
        self.assertNotIn("Headcount is registered employees", index)
        self.assertNotIn("Registered employees", index)
        self.assertIn("not a confirmed single store manager.", index)
        self.assertIn("Brand aggregate", index)
        self.assertEqual(cell(index, "brand_avg"), "91.0%")
        self.assertEqual(cell(index, "brand_period"), "October 2026")
        self.assertEqual(cell(index, "brand_weekday"), "")
        self.assertEqual(cell(index, "brand_status"), "brand aggregate")
        self.assertEqual(cell(index, "audit_avg"), "")
        self.assertEqual(cell(index, "primary_lead"), "")
        self.assertEqual(cell(index, "rating"), "")
        self.assertIn("Choose a store to see its Famepilot row.", index)
        self.assertIn("Choose a store to see its Reelo row.", index)
        self.assertIn("30 Nov–6 Dec 2026", index)
        self.assertIn("37 tickets, 5 open, 32 closed.", index)
        self.assertIn("Last 30 Days, 03 Sep 2026 to 03 Oct 2026.", index)
        self.assertRegex(cell(index, "reelo_saved_at"), r"\d{1,2} [A-Z][a-z]{2} \d{4}, \d{1,2}:\d{2} (am|pm) IST")
        self.assertEqual(cell(index, "famepilot_saved_at"), "30 Nov–6 Dec 2026")
        self.assertEqual(cell(index, "keka_source_date"), "Not yet updated for 30 Nov–6 Dec. Keka source date 24 Nov 2026.")
        self.assertEqual(cell(index, "keka_active_source_date"), "Not yet updated for 30 Nov–6 Dec. Active staff source date 24 Nov 2026.")
        self.assertEqual(cell(index, "audit_source_date"), "Not yet updated for 30 Nov–6 Dec. Source date 24 Nov 2026.")
        self.assertIn("Not yet updated for 30 Nov–6 Dec. Source date 24 Nov 2026.", index)
        self.assertNotIn('data-field="reelo_newest_date"', index)
        self.assertNotIn('data-field="famepilot_newest_date"', index)
        self.assertEqual(cell(index, "posist_newest_date"), "27 Dec 2026")
        self.assertEqual(cell(index, "calendar_newest_date"), "27 Dec 2026")
        audit_list = index.split('id="mystery-audit"', 1)[1].split('id="staff"', 1)[0]
        self.assertIn("October 2026, lowest first. September 2026 is the prior period.", audit_list)
        self.assertIn("Last updated 5 Nov 2026, 10:42 am IST.", audit_list)
        ranked = re.findall(r'data-store="([^"]+)"', audit_list)
        self.assertEqual(
            ranked[:5],
            [
                "Pacific mall, Jasola (02/0011)",
                "Connaught place (02/0012)",
                "Shalimar Bagh (02/0015)",
                "Kalkaji (02/0004)",
                "Dosa Coffee - Ideal Plaza (01/0001)",
            ],
        )
        self.assertNotIn("Chattarpur (02/0005)", audit_list)
        self.assertNotIn("GK1 Cloud Kitchen (02/0002)", audit_list)
        self.assertIn("not in cycle", audit_list)

        def open_store(label):
            slug = self._option_slug(index, label)
            return self.get(f"/store-health/{slug}?start=2026-10-02&end=2026-10-02&day=2026-10-02")

        ideal = open_store("Dosa Coffee - Ideal Plaza (01/0001)")
        self.assertEqual(cell(ideal, "active_employees"), "23")
        self.assertNotIn('data-field="headcount"', ideal)
        self.assertEqual(cell(ideal, "primary_lead"), "Dipankar Saha (RGM)")
        self.assertEqual(cell(ideal, "keka_location"), "Ideal Plaza")
        self.assertEqual(cell(ideal, "match_status"), "matched")
        self.assertNotIn("Registered employees", ideal)
        self.assertNotIn("registered employees", ideal)
        self.assertEqual(cell(ideal, "audit_avg"), "84.7%")
        self.assertEqual(cell(ideal, "audit_weekday"), "87.2% (68/78)")
        self.assertEqual(cell(ideal, "audit_weekend"), "82.1% (64/78)")
        self.assertEqual(cell(ideal, "audit_status"), "scored")
        self.assertEqual(cell(ideal, "audit_period"), "October 2026")
        self.assertEqual(cell(ideal, "audit_prior"), "September 2026 · 94.8%")
        self.assertEqual(cell(ideal, "brand_avg"), "91.0%")
        self.assertNotEqual(cell(ideal, "audit_avg"), cell(ideal, "brand_avg"))

        salt = open_store("Dosa Coffee - Salt Lake (002)")
        self.assertEqual(cell(salt, "match_status"), "unmatched — Keka location is Salt Lake Sec 3, not confirmed")
        self.assertEqual(cell(salt, "keka_location"), "")
        self.assertEqual(cell(salt, "active_employees"), "")
        self.assertIn("Unmatched. Not zero.", salt)
        self.assertNotIn(">51<", salt)
        self.assertNotIn(">0<", cell(salt, "active_employees") or "x")
        self.assertEqual(cell(salt, "primary_lead"), "Sk Jamiruddin (RGM)")

        faridabad = open_store("Sec 15 Faridabad (02/0007)")
        self.assertEqual(cell(faridabad, "match_status"), "unmatched — Keka name is Faridabad, sector not confirmed")
        self.assertEqual(cell(faridabad, "keka_location"), "")
        self.assertEqual(cell(faridabad, "active_employees"), "")
        self.assertIn("Unmatched. Not zero.", faridabad)
        self.assertNotIn(">47<", faridabad)
        self.assertEqual(cell(faridabad, "primary_lead"), "Mohammad Javed Idrishi (SM)")
        self.assertEqual(cell(faridabad, "audit_period"), "October 2026")
        self.assertEqual(cell(faridabad, "audit_avg"), "85.7%")
        self.assertEqual(cell(faridabad, "audit_weekday"), "Closed")
        self.assertNotIn(">0<", cell(faridabad, "audit_weekday") or "x")
        self.assertNotIn("fail", (cell(faridabad, "audit_weekday") or "").casefold())

        sec10 = open_store("Gurgaon Sec 10 (02/0014)")
        self.assertEqual(cell(sec10, "match_status"), "matched")
        self.assertEqual(cell(sec10, "keka_location"), "Gurgaon Sec 10")
        self.assertEqual(cell(sec10, "active_employees"), "7")
        self.assertEqual(cell(sec10, "primary_lead"), "Anil Singh Bisht (ARM)")

        lake = open_store("Dosa Coffee - Lake road 01/0015")
        self.assertEqual(cell(lake, "active_employees"), "17")
        self.assertNotIn(">52<", lake)

        new_town = open_store("Dosa Coffee - New Town - Cloud Kitchen (01/0013)")
        self.assertEqual(cell(new_town, "keka_location"), "Cloud Kitchen New Town")
        self.assertEqual(cell(new_town, "active_employees"), "5")
        self.assertEqual(cell(new_town, "primary_lead"), "Prodip Kumar Ghosh (ARM)")
        self.assertEqual(cell(new_town, "audit_avg"), "not in cycle")
        self.assertEqual(cell(new_town, "audit_status"), "not in cycle")
        self.assertEqual(cell(new_town, "audit_note"), "Not in September 2026 audit cycle (no report in Retailcomply pack)")
        self.assertEqual(cell(new_town, "audit_prior"), "August 2026 · not in cycle")

        jasola = open_store("Pacific mall, Jasola (02/0011)")
        self.assertEqual(cell(jasola, "keka_location"), "Jasola Pacific Mall")
        self.assertEqual(cell(jasola, "active_employees"), "16")
        self.assertEqual(cell(jasola, "audit_avg"), "74.2%")
        self.assertEqual(cell(jasola, "audit_weekend"), "81.7% (49/60)")
        self.assertEqual(cell(jasola, "audit_note"), "Weekday visit 12th Oct 2026, NC 12; Weekend visit 13th Oct 2026, NC 7")
        self.assertEqual(cell(jasola, "audit_prior"), "September 2026 · 88.1%")

        sec31 = open_store("Sec 31 - Gurgaon (02/0016)")
        self.assertEqual(cell(sec31, "keka_location"), "Gurgaon Sec 31")
        self.assertEqual(cell(sec31, "match_status"), "matched")

        forum = open_store("Dosa Coffee - Forum (0003)")
        self.assertEqual(cell(forum, "audit_avg"), "89.3%")
        self.assertEqual(cell(forum, "audit_weekday"), "88.1% (37/42)")
        self.assertEqual(cell(forum, "audit_weekend"), "90.5% (38/42)")
        self.assertEqual(cell(forum, "audit_note"), "Weekday visit 12th Oct 2026, NC 2; Weekend visit 13th Oct 2026, NC 1")
        self.assertEqual(cell(forum, "audit_status"), "scored")
        self.assertEqual(cell(forum, "audit_prior"), "September 2026 · 84.8%")
        self.assertEqual(cell(forum, "other_leads"), "none")

        connaught = open_store("Connaught place (02/0012)")
        self.assertEqual(cell(connaught, "gross"), "₹42,61,420.78")
        self.assertNotIn('data-field="net"', connaught)
        self.assertEqual(cell(connaught, "bills"), "6,196")
        self.assertEqual(cell(connaught, "active_employees"), "25")
        self.assertEqual(cell(connaught, "primary_lead"), "Ashwani Kumar (RGM)")
        self.assertEqual(cell(connaught, "match_status"), "matched")
        self.assertEqual(cell(connaught, "audit_avg"), "81.6%")
        self.assertEqual(cell(connaught, "audit_weekday"), "81% (64/79)")
        self.assertEqual(cell(connaught, "audit_weekend"), "82.1% (64/78)")
        self.assertEqual(cell(connaught, "audit_period"), "October 2026")
        self.assertEqual(cell(connaught, "audit_prior"), "September 2026 · 86.5%")
        self.assertEqual(cell(connaught, "brand_avg"), "91.0%")
        self.assertEqual(cell(connaught, "rating"), "")
        self.assertEqual(cell(connaught, "google_rating"), "4")
        self.assertEqual(cell(connaught, "google_reviews"), "12")
        self.assertEqual(cell(connaught, "tickets"), "0")
        self.assertEqual(cell(connaught, "open_over_48h"), "0")
        self.assertEqual(cell(connaught, "redemption_rate"), "12.33%")
        self.assertEqual(cell(connaught, "reelo_match_status"), "matched")

        kalkaji = open_store("Kalkaji (02/0004)")
        self.assertEqual(cell(kalkaji, "audit_avg"), "83.2%")
        self.assertEqual(cell(kalkaji, "audit_weekday"), "82.5% (47/57)")
        self.assertEqual(cell(kalkaji, "audit_weekend"), "83.9% (47/56)")
        self.assertEqual(cell(kalkaji, "audit_status"), "scored")
        self.assertEqual(cell(kalkaji, "audit_period"), "October 2026")
        self.assertEqual(cell(kalkaji, "brand_avg"), "91.0%")
        self.assertEqual(cell(kalkaji, "active_employees"), "13")
        self.assertEqual(cell(kalkaji, "primary_lead"), "Deepak Nagar (RGM)")

        for label in (
            "Dosa Coffee - Food Truck - 1 (0008)",
            "Dosa Coffee - Events & Catering",
            "GK1 Cloud Kitchen (02/0002)",
            "Chattarpur (02/0005)",
        ):
            page = open_store(label)
            self.assertEqual(cell(page, "match_status"), "unmatched", label)
            self.assertEqual(cell(page, "primary_lead"), "", label)
            self.assertEqual(cell(page, "active_employees"), "", label)
            self.assertEqual(cell(page, "keka_location"), "", label)
            self.assertIn("Unmatched. Not zero.", page)
            self.assertNotIn(">0<", cell(page, "active_employees") or "x")
            self.assertNotIn("Dipankar Saha", page)

        self.assertNotIn("does not match one Posist store", index)

    def test_reelo_and_famepilot_drop(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        with (root / "reelo.csv").open(encoding="utf-8-sig", newline="") as handle:
            reelo_rows = list(csv.DictReader(handle))
        with (root / "famepilot.csv").open(encoding="utf-8-sig", newline="") as handle:
            fame_rows = list(csv.DictReader(handle))
        self.assertEqual(len(reelo_rows), 33)
        self.assertEqual(tuple(reelo_rows[0].keys()), REELO_COLUMNS)
        self.assertEqual(len(fame_rows), 33)
        self.assertEqual(tuple(fame_rows[0].keys()), FAMEPILOT_COLUMNS)
        self.assertEqual(sum(1 for row in reelo_rows if row["match_status"] == "not in Reelo"), 8)
        self.assertEqual(sum(1 for row in reelo_rows if row["match_status"] == "inferred"), 1)
        self.assertEqual(sum(1 for row in reelo_rows if row["redemption_rate"] != "not in Reelo"), 25)
        self.assertEqual(sum(1 for row in fame_rows if not (row["famepilot_location"] or "").strip()), 7)

        os.environ["STORE_HEALTH_DATA_DIR"] = str(root)
        index = self.get("/store-health")

        def open_store(label):
            slug = self._option_slug(index, label)
            return self.get(f"/store-health/{slug}?day=2026-10-02")

        ideal = open_store("Dosa Coffee - Ideal Plaza (01/0001)")
        self.assertEqual(cell(ideal, "rating"), "")
        self.assertEqual(cell(ideal, "private_rating"), "")
        self.assertEqual(cell(ideal, "main_threat"), "")
        self.assertEqual(cell(ideal, "google_rating"), "4.62")
        self.assertEqual(cell(ideal, "google_reviews"), "8")
        self.assertEqual(cell(ideal, "zomato_rating"), "2.33")
        self.assertEqual(cell(ideal, "tickets"), "7")
        self.assertEqual(cell(ideal, "open_tickets"), "0")
        self.assertEqual(cell(ideal, "closed_tickets"), "7")
        self.assertEqual(cell(ideal, "reelo_store"), "Dosa Coffee Ideal Plaza")
        self.assertEqual(cell(ideal, "reelo_match_status"), "matched")
        self.assertEqual(cell(ideal, "times_redeemed"), "558")
        self.assertEqual(cell(ideal, "redemption_rate"), "45.28%")
        self.assertEqual(cell(ideal, "redemption_revenue"), "₹3,75,778")
        self.assertEqual(cell(ideal, "phone_capture"), "95.38%")
        self.assertEqual(cell(ideal, "visits"), "7808")
        self.assertEqual(cell(ideal, "active_customers"), "4288")
        self.assertIn("Phone capture is valid visits / (valid + blocked) x 100.", ideal)
        self.assertIn("Last 30 Days, 03 Sep 2026 to 03 Oct 2026.", ideal)

        salt = open_store("Dosa Coffee - Salt Lake (002)")
        self.assertEqual(cell(salt, "reelo_match_status"), "inferred")
        self.assertEqual(cell(salt, "reelo_store"), "Dosa Coffee Saltlake JC21")
        self.assertIn("Salt Lake Sec 3", cell(salt, "reelo_note"))
        self.assertIn("Not a confirmed address match.", cell(salt, "reelo_note"))
        self.assertEqual(cell(salt, "keka_location"), "")
        self.assertEqual(cell(salt, "active_employees"), "")
        self.assertIn("Unmatched. Not zero.", salt)
        self.assertEqual(cell(salt, "famepilot_location"), "01/0002 / Dosa Coffee- Saltlake Sec-3")
        self.assertIn("by code 0002", cell(salt, "famepilot_note"))
        self.assertEqual(cell(salt, "google_rating"), "4.58")
        self.assertEqual(cell(salt, "swiggy_reviews"), "14")
        self.assertEqual(cell(salt, "main_threat"), "")

        new_town = open_store("Dosa Coffee - New Town - Cloud Kitchen (01/0013)")
        self.assertIn("not in Reelo", new_town)
        self.assertEqual(cell(new_town, "reelo_match_status"), "not in Reelo")
        self.assertEqual(cell(new_town, "redemption_rate"), "")
        self.assertEqual(cell(new_town, "redemption_revenue"), "")
        self.assertEqual(cell(new_town, "times_redeemed"), "")
        self.assertEqual(cell(new_town, "phone_capture"), "")
        self.assertEqual(cell(new_town, "visits"), "")
        self.assertEqual(cell(new_town, "active_customers"), "")
        self.assertEqual(cell(new_town, "rating"), "")
        self.assertEqual(cell(new_town, "private_rating"), "")
        self.assertEqual(cell(new_town, "main_threat"), "")
        self.assertEqual(cell(new_town, "google_rating"), "")
        self.assertEqual(cell(new_town, "tickets"), "1")
        self.assertEqual(cell(new_town, "open_tickets"), "1")
        self.assertEqual(cell(new_town, "closed_tickets"), "0")
        self.assertEqual(cell(new_town, "avg_closure"), "")
        self.assertEqual(cell(new_town, "open_over_24h"), "1")
        self.assertEqual(cell(new_town, "open_over_48h"), "0")
        self.assertNotIn("no reviews in window", new_town.lower())

        rohini = open_store("Rohini Sec-7 (02/0008)")
        self.assertEqual(cell(rohini, "open_over_24h"), "1")
        self.assertEqual(cell(rohini, "open_over_48h"), "0")
        self.assertEqual(cell(rohini, "open_over_7d"), "0")
        sec18 = open_store("Sec 18 Noida (02/0001)")
        self.assertEqual(cell(sec18, "open_over_24h"), "1")
        self.assertEqual(cell(sec18, "open_over_48h"), "0")

        forum = open_store("Dosa Coffee - Forum (0003)")
        self.assertEqual(cell(forum, "reelo_match_status"), "not in Reelo")
        self.assertEqual(cell(forum, "rating"), "")
        self.assertEqual(cell(forum, "tickets"), "0")
        self.assertEqual(cell(forum, "google_rating"), "")

        for label in (
            "Dosa Coffee - Manisquare (0004)",
            "Dosa Coffee - Forum (0003)",
            "Dosa Coffee - New Town - Cloud Kitchen (01/0013)",
            "Dosa Coffee - Calcutta Swiming Club (0007)",
            "Dosa Coffee - Food Truck - 1 (0008)",
            "Dosa Coffee - Events & Catering",
            "GK1 Cloud Kitchen (02/0002)",
            "Chattarpur (02/0005)",
        ):
            page = open_store(label)
            self.assertEqual(cell(page, "reelo_match_status"), "not in Reelo", label)
            self.assertIn(">not in Reelo</p>", page.replace("\n", ""), label)
            self.assertEqual(cell(page, "redemption_revenue"), "", label)
            self.assertNotIn("₹0", cell(page, "redemption_revenue") or "x")

        for label in (
            "GK1 Cloud Kitchen (02/0002)",
            "Chattarpur (02/0005)",
            "Dosa Coffee - Quest Mall (01/0016)",
            "Dosa Coffee - Calcutta Swiming Club (0007)",
            "Dosa Coffee - Food Truck - 1 (0008)",
            "Dosa Coffee - Events & Catering",
        ):
            page = open_store(label)
            self.assertEqual(cell(page, "rating"), "", label)
            self.assertEqual(cell(page, "review_count"), "", label)
            self.assertEqual(cell(page, "famepilot_location"), "", label)
            self.assertIn("No Famepilot location.", page)

        quest = open_store("Dosa Coffee - Quest Mall (01/0016)")
        self.assertEqual(cell(quest, "rating"), "")
        self.assertEqual(cell(quest, "reelo_match_status"), "matched")
        self.assertEqual(cell(quest, "redemption_rate"), "10.38%")
        self.assertEqual(cell(quest, "times_redeemed"), "86")
        self.assertIn("30 Nov–6 Dec 2026", quest)

    def test_famepilot_or_reelo_row_builds_insight_from_that_row_only(self):
        self.write(
            "famepilot.csv",
            "posist_store,famepilot_location,rating,review_count,main_threat,private_rating,private_review_count,overall_reviews\n"
            "Only Fame (01/0099),Somewhere,2.18,11,Missing Item,3.10,4,15\n"
            'Tie Store (01/0098),Somewhere else,4.00,8,"tie: Missing Item, Quality Issue",,,\n',
        )
        self.write(
            "reelo.csv",
            "posist_store,reelo_store,date_range,match_status,times_rewards_redeemed,redemption_rate,"
            "redemption_revenue_inr,avg_revenue_per_redemption_inr,points_issued,sales_total_inr_last30d,"
            "visits_last30d,phones_valid_visits,phones_blocked_visits,phone_capture_pct,customers_with_purchase,"
            "active_customers,inactive_customers,note\n"
            "Only Reelo (01/0097),Reelo Name,03 Sep 26 - 03 Oct 26,matched,4,10%,,,,,,,3,,,,,\n"
            "Full Capture (01/0096),Reelo Name,03 Sep 26 - 03 Oct 26,matched,2,5%,,,,,,,5,100%,,,,\n",
        )
        feeds = load_feeds(self.data.name)
        stores = {store.label: store for store in list_stores(feeds)}
        fame = build_insights(feeds, stores["Only Fame (01/0099)"])
        tie = build_insights(feeds, stores["Tie Store (01/0098)"])
        reelo = build_insights(feeds, stores["Only Reelo (01/0097)"])
        captured = build_insights(feeds, stores["Full Capture (01/0096)"])
        self.assertTrue(fame["has_insight"])
        self.assertTrue(tie["has_insight"])
        self.assertTrue(reelo["has_insight"])
        self.assertTrue(captured["has_insight"])
        fame_crm = " ".join(fame["crm"])
        tie_crm = " ".join(tie["crm"])
        reelo_crm = " ".join(reelo["crm"])
        captured_crm = " ".join(captured["crm"])
        self.assertIn("2.18", fame_crm)
        self.assertIn("11", fame_crm)
        self.assertIn("Missing Item", fame_crm)
        self.assertIn("Close Missing Item tickets before the next shift.", fame_crm)
        self.assertIn("30 Nov–6 Dec 2026", fame_crm)
        self.assertNotIn("₹", " ".join(fame["ops"] + fame["crm"] + fame["cost"]))
        self.assertIn("tie:", tie_crm)
        self.assertIn("Missing Item", tie_crm)
        self.assertIn("Quality Issue", tie_crm)
        self.assertNotIn("Main complaint is Missing Item.", tie_crm)
        self.assertIn("10%", reelo_crm)
        self.assertIn("4", reelo_crm)
        self.assertIn("Blocked visits are 3", reelo_crm)
        self.assertNotIn("2.18", reelo_crm)
        self.assertNotIn("₹", " ".join(reelo["ops"] + reelo["crm"] + reelo["cost"]))
        self.assertIn("Phone capture is 100%. Capture is fine.", captured_crm)
        self.assertNotIn("Clear those", captured_crm)
        self.assertNotIn(".csv", captured_crm)
        page = self.get("/store-health?store=only-fame-01-0099")
        self.assertNotIn("No ops, CRM, or cost insights are on file for this store.", page)
        self.assertIn("Close Missing Item tickets before the next shift.", page)
        self.assertIn("30 Nov–6 Dec 2026", page)
        self.assertIn(">Print<", page)

    def test_store_with_no_rows_stays_empty(self):
        feeds = load_feeds(self.data.name)
        empty = build_insights(feeds, store_from_label("Nowhere Cafe"))
        self.assertFalse(empty["has_insight"])
        self.assertEqual(empty["ops"], [])
        self.assertEqual(empty["crm"], [])
        self.assertEqual(empty["cost"], [])
        self.write(
            "posist_daily.csv",
            POSIST_HEADER + "\nBlank Voids,2026-10-02,,100,4,,,,,,,,,,,,,\n",
        )
        feeds = load_feeds(self.data.name)
        store = list_stores(feeds)[0]
        blank = build_insights(feeds, store)
        text = " ".join(blank["ops"] + blank["crm"] + blank["cost"])
        self.assertIn("₹100", text)
        self.assertIn("4 bills", text)
        self.assertIn("There is no mystery audit score to act on.", text)
        self.assertNotIn("Void bills are blank", text)
        self.assertNotIn("posist_daily", text)
        self.assertNotIn(".csv", text)
        self.assertNotIn("do not treat", text)
        self.assertNotIn("are 0", text)

    def test_no_city_leaves_context_slots_disconnected(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER + "\nNo Region Cafe,2026-10-02,10,,,,,,,,,,,,,,,\n",
        )
        html = self.get("/store-health?store=no-region-cafe&day=2026-10-02")
        self.assertIn(HOLIDAY_DISCONNECTED, html)
        self.assertIn(NEWS_DISCONNECTED, html)
        self.assertIn(WEATHER_NO_CITY, html)
        self.assertNotIn("Open-Meteo", html)
        self.assertNotIn("Office Holidays", html)

    def test_context_slots_render_a_fetched_payload(self):
        self.write("posist_daily.csv", POSIST_HEADER + "\n" + SAMPLE_POSIST + "\n")
        payload = {
            "fetched_at": datetime(2026, 10, 3, 12, 0, tzinfo=IST),
            "holiday": [{"date": date(2099, 1, 1), "name": "Fixture Holiday"}],
            "news": {
                "feed_url": "https://news.google.com/rss/search?q=Delhi+NCR",
                "items": [
                    {
                        "title": "Fixture Headline",
                        "publisher": "Fixture Paper",
                        "published": "Sat, 03 Oct 2026 12:00:00 GMT",
                    }
                ],
            },
            "weather": {
                "api_place": "Delhi, Delhi, India",
                "timezone": "Asia/Kolkata",
                "observed_at": "2026-10-03T17:45",
                "temperature_c": "21.5",
                "precipitation_mm": None,
                "weather": "Clear sky",
                "days": [
                    {
                        "date": "2026-10-03",
                        "high_c": "30",
                        "low_c": "20",
                        "precipitation_mm": None,
                        "weather": "Clear sky",
                    }
                ],
                "source_url": "https://api.open-meteo.com/v1/forecast",
            },
        }
        self.context.stop()
        try:
            with patch("app.store_health.context_slots.fetch_city_context", return_value=payload):
                html = self.get(f"/store-health/{GURGAON_SLUG}")
        finally:
            self.context.start()
        self.assertIn("Fixture Holiday", html)
        self.assertIn("1 Jan 2099", html)
        self.assertIn("Office Holidays", html)
        self.assertIn("Fixture Headline", html)
        self.assertIn("Fixture Paper", html)
        self.assertIn("Sat, 03 Oct 2026 12:00:00 GMT", html)
        self.assertIn("Google News RSS", html)
        self.assertIn("Delhi, Delhi, India", html)
        self.assertIn("21.5", html)
        self.assertIn("Open-Meteo", html)
        self.assertIn("Precipitation is blank, not zero.", html)
        self.assertIn("precipitation is blank, not zero", html)
        self.assertIn("Fetched 3 Oct 2026, 12:00 pm IST.", html)

    def test_parsers_keep_source_values_and_skip_blanks(self):
        events = parse_holiday_ics(
            "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Fixture Holiday\n"
            "DTSTART;VALUE=DATE:20990101\nEND:VEVENT\nEND:VCALENDAR\n"
        )
        self.assertEqual(events, [{"date": date(2099, 1, 1), "name": "Fixture Holiday"}])
        items = parse_news_rss(
            "<?xml version='1.0'?><rss><channel>"
            "<item><title>Fixture Headline - Fixture Paper</title>"
            "<pubDate>Sat, 03 Oct 2026 12:00:00 GMT</pubDate></item>"
            "<item><title>No date</title></item>"
            "</channel></rss>"
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Fixture Headline")
        self.assertEqual(items[0]["publisher"], "Fixture Paper")
        piped = parse_news_rss(
            "<?xml version='1.0'?><rss><channel><item>"
            "<title>Delhi headline| SCC Times - SCC Online</title>"
            "<pubDate>Sat, 03 Oct 2026 12:00:00 GMT</pubDate></item></channel></rss>"
        )
        self.assertEqual(piped[0]["title"], "Delhi headline")
        self.assertEqual(piped[0]["publisher"], "SCC Online")
        now = datetime(2026, 10, 3, 12, tzinfo=IST)
        self.assertTrue(published_within_days("Sat, 03 Oct 2026 12:00:00 GMT", now=now))
        self.assertFalse(published_within_days("Wed, 12 Aug 2026 07:00:00 GMT", now=now))
        self.assertFalse(published_within_days("not a date", now=now))
        weather = weather_from_payload(
            {"name": "Delhi", "admin1": "Delhi", "country": "India"},
            {
                "timezone": "Asia/Kolkata",
                "current": {"time": "2026-10-03T17:45", "temperature_2m": 21.5, "weather_code": 0, "precipitation": None},
                "daily": {
                    "time": ["2026-10-03"],
                    "temperature_2m_max": [30],
                    "temperature_2m_min": [None],
                    "precipitation_sum": [None],
                    "weather_code": [0],
                },
            },
            "https://api.open-meteo.com/v1/forecast",
        )
        self.assertIsNone(weather["precipitation_mm"])
        self.assertEqual(weather["temperature_c"], "21.5")
        self.assertIsNone(weather["days"][0]["precipitation_mm"])
        self.assertIsNone(weather["days"][0]["low_c"])

    def test_print_downloads_a_pdf_of_the_selected_store(self):
        self.write("posist_daily.csv", POSIST_HEADER + "\n" + SAMPLE_POSIST + "\n")
        self.write(
            "sales_pred_vs_actual.csv",
            CALENDAR_HEADER
            + "\nGurgaon Sec-15 (02/0010),2026-10-02,Fri,A,,,70000,62912.34,,,,,\n",
        )
        anon = self.app.test_client()
        blocked = anon.get(f"/store-health/{GURGAON_SLUG}/print?start=2026-10-01&end=2026-10-03&day=2026-10-02")
        self.assertEqual(blocked.status_code, 302)
        response = self.client.get(f"/store-health/{GURGAON_SLUG}/print?start=2026-10-01&end=2026-10-03&day=2026-10-02")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertTrue(response.data.startswith(b"%PDF"))
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn("store-health-", response.headers["Content-Disposition"])
        reader = PdfReader(io.BytesIO(response.data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        headings = ("Posist window", "Sales calendar", "Mystery audit", "Keka", "Famepilot", "Reelo")
        self.assertIn("Store Health", text)
        self.assertIn("Gurgaon Sec-15 (02/0010)", text)
        self.assertEqual([text.index(name) for name in headings], sorted(text.index(name) for name in headings))
        self.assertIn("Gross: ₹67,393.99", text)
        self.assertEqual(text.count("₹67,393.99"), 1)
        self.assertNotIn("Net:", text)
        self.assertNotIn("₹70,000", text)
        self.assertIn("2 Oct 2026", text)
        self.assertIn("3 Oct 2026", text)
        self.assertIn("Menu mix", text)
        self.assertIn("Data coming", text)
        self.assertNotIn("Date range:", text)
        self.assertNotIn("Selected day", text)
        self.assertNotIn("2026-10-01", text)
        self.assertNotIn("2026-10-03", text)
        self.assertNotIn("in this range", text)
        self.assertNotIn("pred_low", text)
        self.assertNotIn("actual_net", text)
        self.assertNotIn("7,087", text)
        self.assertNotIn("File warnings", text)

    def test_actual_gross_is_posist_gross_and_never_net(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER
            + "\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-03,,2500,10,,,,,,,,,,,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-04,1000,2500,10,,,,,,,,,,,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-05,0,2500,10,,,,,,,,,,,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-06,,,,,,,,,,,,,,,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-07,400,900,8,,,,,,,,,,,,,,,\n",
        )
        self.write(
            "sales_pred_vs_actual.csv",
            CALENDAR_HEADER
            + "\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-03,Sat,,,,,,,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-04,Sun,A,,,70000,62912.34,,,,,\n"
            + "Gurgaon Sec-15 (02/0010),2026-10-07,Wed,B,10,90,80,,,,,,,\n",
        )
        html = self.get(
            f"/store-health/{GURGAON_SLUG}?start=2026-10-01&end=2026-10-05&day=2026-10-01"
        )
        self.assertEqual(cell(html, "actual_gross", "2026-10-03"), "₹2,500")
        self.assertFalse(has_field(html, "actual_net", "2026-10-03"))
        self.assertEqual(cell(html, "pred_low", "2026-10-03"), "")
        self.assertEqual(cell(html, "pred_high", "2026-10-03"), "")
        self.assertEqual(cell(html, "pred_mid", "2026-10-03"), "")
        self.assertEqual(cell(html, "variance_vs_mid", "2026-10-03"), "")
        # Posist net is 1,000 that day. Actual Gross stays gross, and only the
        # calendar file's real net shows, under its own Actual Net label.
        self.assertEqual(cell(html, "actual_gross", "2026-10-04"), "₹2,500")
        self.assertEqual(cell(html, "actual_net", "2026-10-04"), "₹62,912.34")
        self.assertNotIn("₹1,000", html[html.index('id="sales-calendar"'):])
        self.assertEqual(cell(html, "pred_mid", "2026-10-04"), "₹70,000")
        self.assertEqual(cell(html, "variance_vs_mid", "2026-10-04"), "")
        self.assertEqual(cell(html, "actual_gross", "2026-10-05"), "₹2,500")
        self.assertFalse(has_field(html, "actual_net", "2026-10-05"))
        self.assertEqual(cell(html, "pred_mid", "2026-10-05"), "")
        self.assertEqual(cell(html, "actual_gross", "2026-10-06"), "")
        self.assertEqual(cell(html, "pred_low", "2026-10-06"), "")
        self.assertEqual(cell(html, "actual_gross", "2026-10-07"), "₹900")
        self.assertFalse(has_field(html, "actual_net", "2026-10-07"))
        self.assertNotIn("₹400", html[html.index('id="sales-calendar"'):])
        self.assertEqual(cell(html, "pred_low", "2026-10-07"), "₹10")
        self.assertEqual(cell(html, "pred_high", "2026-10-07"), "₹90")
        self.assertEqual(cell(html, "pred_mid", "2026-10-07"), "₹80")
        self.assertEqual(cell(html, "variance_vs_mid", "2026-10-07"), "")
        self.assertEqual(cell(html, "actual_gross", "2026-10-08"), "")
        self.assertNotIn("7,087", html)
        self.assertNotIn("-₹320", html)
        self.assertEqual(cell(html, "menu_mix"), "Data coming")
        self.assertNotIn('data-field="menu_item"', html)

    def test_shipped_calendar_keeps_band_cells_and_hides_file_warnings(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        os.environ["STORE_HEALTH_DATA_DIR"] = str(root)
        index = self.get("/store-health")
        self.assertIn("Menu mix is not on file.", index)
        self.assertNotIn("historical-total-revenue", index)
        self.assertNotIn("Further file warnings", index)
        slug = self._option_slug(index, "Connaught place (02/0012)")
        page = self.get(f"/store-health/{slug}")
        self.assertEqual(cell(page, "pred_low", "2026-10-03"), "₹85,287.72")
        self.assertEqual(cell(page, "pred_mid", "2026-10-03"), "₹96,917.86")
        self.assertEqual(cell(page, "pred_high", "2026-10-03"), "₹1,08,548")
        self.assertEqual(cell(page, "actual_gross", "2026-10-03"), "₹1,69,696.45")
        self.assertFalse(has_field(page, "actual_net", "2026-10-03"))
        self.assertEqual(cell(page, "variance_vs_mid", "2026-10-03"), "")
        self.assertNotIn('data-date="2026-10-02"', page)
        self.assertNotIn("historical-total-revenue", page)
        self.assertEqual(cell(page, "menu_mix_period"), "28 Nov–27 Dec 2026")
        mix = page[page.index('id="menu-mix"'):page.index('id="delivery-mix"')]
        self.assertEqual(cell(page, "menu_mix"), "Data coming")
        self.assertIn("Zomato packaging is labelled at 10% of order value.", mix)
        self.assertNotIn("Benne Masala Dosa", mix)
        self.assertNotIn("Per-store item sales for this window are not on file yet.", mix)
        self.assertNotIn("last 30 days", mix)
        self.assertNotRegex(mix, r"₹[\d,]+\.\d{2}")

    def test_calendar_file_net_keeps_its_own_label_beside_actual_gross(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER
            + "\nConnaught place (02/0012),2026-10-03,,166950.16,223,,,,,,,,,,,,,,,\n"
            + "Connaught place (02/0012),2026-10-02,,113726.94,176,,,,,,,,,,,,,,,\n",
        )
        self.write(
            "sales_pred_vs_actual.csv",
            CALENDAR_HEADER
            + "\n"
            + 'Connaught place (02/0012),2026-10-03,Saturday,,,,,"152,678.98",,,actual_provisional_eod,Gandhi Jayanti,\n'
            + "Connaught place (02/0012),2026-10-04,Sunday,,,,,,,,,,,,\n",
        )
        index = self.get("/store-health")
        slug = self._option_slug(index, "Connaught place (02/0012)")
        page = self.get(f"/store-health/{slug}")
        self.assertEqual(cell(page, "actual_net", "2026-10-03"), "₹1,52,678.98")
        self.assertEqual(cell(page, "actual_gross", "2026-10-03"), "₹1,66,950.16")
        self.assertEqual(cell(page, "pred_low", "2026-10-03"), "")
        self.assertEqual(cell(page, "pred_high", "2026-10-03"), "")
        self.assertEqual(cell(page, "pred_mid", "2026-10-03"), "")
        self.assertEqual(cell(page, "variance_vs_mid", "2026-10-03"), "")
        self.assertEqual(cell(page, "status", "2026-10-03"), "Actual, provisional end of day")
        self.assertEqual(cell(page, "drivers", "2026-10-03"), "Gandhi Jayanti")
        self.assertEqual(cell(page, "actual_gross", "2026-10-04"), "")
        self.assertFalse(has_field(page, "actual_net", "2026-10-04"))
        self.assertEqual(cell(page, "pred_mid", "2026-10-04"), "")
        self.assertNotIn('data-date="2026-10-02"', page)
        calendar = page.split('id="sales-calendar"', 1)[1].split("<details", 1)[0]
        self.assertIn("<span>Actual Net</span>", calendar)
        self.assertIn("<span>Actual Gross</span>", calendar)
        self.assertIn("gross was ₹1,66,950.16", page.split('id="cost"', 1)[1].split('id="holiday-calendar"', 1)[0])

    def test_csv_load_warnings_stay_off_the_page_and_the_pdf(self):
        self.write(
            "posist_daily.csv",
            POSIST_HEADER
            + "\nKalikapur,2026-10-03,10,20,1,2,3,4,5,6,7,8,9,10,1,live,true\n"
            + "Kalikapur,2026-10-03,abc,20,1,2,3,4,5,6,7,8,9,10,1,historical-total-revenue,true\n",
        )
        self.write(
            "sales_pred_vs_actual.csv",
            CALENDAR_HEADER + "\nKalikapur,2026-10-03,,,,,,,,,,,,\n",
        )
        _rows, warnings = load_posist(self.data.name)
        self.assertTrue(any("not a number" in warning for warning in warnings))
        self.assertFalse(any("historical-total-revenue" in warning or "source is" in warning for warning in warnings))
        self.assertEqual(_rows[("Kalikapur", date(2026, 10, 3))]["source"], "historical-total-revenue")
        self.assertEqual(_rows[("Kalikapur", date(2026, 10, 3))]["gross"], 20)
        html = self.get("/store-health/kalikapur?start=2026-10-03&end=2026-10-03&day=2026-10-03")
        self.assertNotIn("not a number", html)
        self.assertNotIn("historical-total-revenue", html)
        self.assertNotIn("Further file warnings", html)
        self.assertEqual(cell(html, "menu_mix"), "Data coming")
        self.assertEqual(cell(html, "actual_gross", "2026-10-03"), "₹20")
        self.assertEqual(cell(html, "pred_mid", "2026-10-03"), "")
        self.assertEqual(cell(html, "actual_gross", "2026-10-04"), "")
        response = self.client.get("/store-health/kalikapur/print?start=2026-10-02&end=2026-10-02&day=2026-10-02")
        self.assertEqual(response.status_code, 200)
        reader = PdfReader(io.BytesIO(response.data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("Menu mix", text)
        self.assertIn("Data coming", text)
        self.assertIn("₹20", text)
        self.assertNotIn("not a number", text)
        self.assertNotIn("historical-total-revenue", text)
        self.assertNotIn("File warnings", text)

    def test_print_pdf_hands_over_one_store_with_calendar_cells(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        os.environ["STORE_HEALTH_DATA_DIR"] = str(root)
        index = self.get("/store-health")
        ideal_id = self._option_slug(index, "Dosa Coffee - Ideal Plaza (01/0001)")
        ideal = self._pdf_text(f"/store-health/{ideal_id}/print?start=2026-09-01&end=2026-09-14")
        headings = ("Posist window", "Sales calendar", "Mystery audit", "Keka", "Famepilot", "Reelo")
        self.assertEqual([ideal.index(name) for name in headings], sorted(ideal.index(name) for name in headings))
        self.assertIn("Dosa Coffee - Ideal Plaza (01/0001)", ideal)
        self.assertIn("Gross: ₹35,33,124.33", " ".join(ideal.split()))
        self.assertIn("Bills: 8,065", " ".join(ideal.split()))
        self.assertIn("APB, calculated as gross divided by bills: ₹438.08", " ".join(ideal.split()))
        self.assertNotIn("₹13,593.25", ideal)
        self.assertNotIn("₹468.73", ideal)
        self.assertNotIn("Net:", ideal)
        self.assertNotIn("Week over week", ideal)
        self.assertNotIn("Unsettled", ideal)
        self.assertNotIn("File warnings", ideal)
        self.assertNotIn("historical-total-revenue", ideal)
        self.assertNotIn("Expected live", ideal)
        self.assertIn("₹77,206.26", ideal)
        self.assertIn("₹87,734.39", ideal)
        flat = " ".join(ideal.split())
        self.assertIn("Predicted band versus Actual Gross.", flat)
        self.assertIn("Actual Gross ₹1,28,173.40", flat)
        self.assertNotIn("Actual Net", flat)
        self.assertNotIn("Posist net", flat)
        self.assertIn("₹98,262.52", ideal)
        self.assertIn("Weather caution", ideal)
        self.assertIn("Puja / festive", ideal)
        self.assertIn("Holiday", ideal)
        self.assertIn("Weekend", ideal)
        self.assertIn("Working weekday", ideal)
        self.assertIn("Normal weekend tier, with first-week Kolkata rain risk", " ".join(ideal.split()))
        self.assertIn("3 Oct 2026", ideal)
        self.assertNotIn("Date range:", ideal)
        self.assertNotIn("3 Oct 2026 through 1 Nov 2026", ideal)
        self.assertNotIn("in this range", ideal)
        self.assertNotIn("pred_mid", ideal)
        self.assertNotIn("₹0", ideal)
        from app.store_health.pdf_report import TIER_PRINT_COLOUR
        for tier, colour in (
            ("Weather caution", (176, 122, 8)),
            ("Puja / festive", (176, 48, 104)),
            ("Holiday", (88, 72, 184)),
            ("Weekend", (12, 112, 156)),
            ("Working weekday", (139, 148, 158)),
        ):
            self.assertEqual(TIER_PRINT_COLOUR[tier], colour)
        self.assertNotEqual(TIER_PRINT_COLOUR["Working weekday"], TIER_PRINT_COLOUR["Weekend"])

        events_pdf = self._pdf_text(
            f"/store-health/{self._option_slug(index, 'Dosa Coffee - Events & Catering')}/print"
        )
        self.assertIn("Not on the Posist deployment report.", events_pdf)
        self.assertIn("Not on the Posist historical deployment report", events_pdf)
        self.assertIn("Blank is not zero.", events_pdf)
        self.assertNotIn("₹0", events_pdf)
        self.assertIn("Weather caution", events_pdf)

        for label in (
            "GK1 Cloud Kitchen (02/0002)",
            "Chattarpur (02/0005)",
        ):
            page = self._pdf_text(f"/store-health/{self._option_slug(index, label)}/print")
            row = find_store(label)
            self.assertEqual(row["status"], "closed", label)
            self.assertEqual(store_gaps(row), [], label)
            self.assertIn("Not on the Posist deployment report.", page, label)
            self.assertNotIn("Not on the Posist historical deployment report", page, label)
            self.assertNotIn("Blank is not zero.", page, label)
            self.assertNotIn("₹0", page, label)
            self.assertNotIn("Weather caution", page, label)

    def test_committed_headers_round_trip_with_csv(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        with (root / "posist_daily.csv").open(encoding="utf-8", newline="") as handle:
            self.assertEqual(tuple(next(csv.reader(handle))), POSIST_COLUMNS)
        with (root / "sales_pred_vs_actual.csv").open(encoding="utf-8", newline="") as handle:
            self.assertEqual(tuple(next(csv.reader(handle))), SHIPPED_CALENDAR_COLUMNS)
        with (root / "menu_mix.csv").open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual(tuple(next(csv.reader(handle))), MENU_MIX_COLUMNS)

    def test_menu_mix_uses_the_dates_in_the_file_and_the_top_items(self):
        root = Path(__file__).resolve().parents[1] / "data" / "store_health"
        rows, warnings = load_menu_mix(root)
        self.assertEqual(warnings, [])
        self.assertEqual(len(rows), 2868)
        self.assertEqual(len({row["store"] for row in rows}), 31)
        self.assertEqual({(row["period_start"], row["period_end"]) for row in rows}, {(date(2026, 9, 1), date(2026, 9, 30))})
        os.environ["STORE_HEALTH_DATA_DIR"] = str(root)
        index = self.get("/store-health")
        self.assertIn("Menu mix is not on file.", index)
        ideal = self.get(f"/store-health/{self._option_slug(index, 'Dosa Coffee - Ideal Plaza (01/0001)')}")
        self.assertEqual(cell(ideal, "menu_mix_period"), "28 Nov–27 Dec 2026")
        mix = ideal[ideal.index('id="menu-mix"'):ideal.index('id="delivery-mix"')]
        self.assertEqual(cell(ideal, "menu_mix"), "Data coming")
        self.assertNotIn("Masala Dosa", mix)
        self.assertNotIn("Per-store item sales for this window are not on file yet.", mix)
        self.assertNotIn("last 30 days", mix)
        self.assertNotRegex(mix, r"₹[\d,]+\.\d{2}")
        for label in ("GK1 Cloud Kitchen (02/0002)", "Chattarpur (02/0005)"):
            page = self.get(f"/store-health/{self._option_slug(index, label)}")
            self.assertEqual(cell(page, "menu_mix"), "Data coming", label)
            self.assertEqual(cell(page, "delivery_mix"), "Data coming", label)
            self.assertNotIn('data-field="menu_item"', page, label)
        pdf = self._pdf_text(f"/store-health/{self._option_slug(index, 'Dosa Coffee - Ideal Plaza (01/0001)')}/print")
        self.assertIn("28 Nov–27 Dec 2026", pdf)
        self.assertIn("Data coming", pdf)
        self.assertIn("Delivery vs dine-in", pdf)
        self.assertNotIn("Per-store item sales for this window are not on file yet.", pdf)
        self.assertNotIn("Masala Dosa", pdf)
        self.assertNotIn("Ghee Roast Masala Dosa", pdf)
        start, end = forward_calendar_bounds(date(2026, 10, 3))
        self.assertEqual((start, end), (date(2026, 10, 3), date(2026, 11, 1)))
        self.assertEqual((end - start).days + 1, 30)

        self.write(
            "menu_mix.csv",
            "store,item,total_sales,total_orders,contribution_pct,period_start,period_end\n"
            "Only Mix,Older Dosa,10,1,50,2026-08-01,2026-08-30\n"
            "Only Mix,Newer Dosa,40,4,80,2026-09-01,2026-09-30\n"
            "Only Mix,Day Dosa,5,1,20,2026-09-30,2026-09-30\n",
        )
        self.write("posist_daily.csv", POSIST_HEADER + "\nOnly Mix,2026-10-03,10,,,,,,,,,,,,,,,\n")
        feeds = load_feeds(self.data.name)
        store = list_stores(feeds)[0]
        shown = present_menu_mix(feeds, store)
        self.assertEqual(shown["period_label"], "1–30 Sep 2026")
        self.assertEqual([item["item"] for item in shown["entries"]], ["Newer Dosa", "Day Dosa"])
        self.assertNotIn("Older Dosa", " ".join(item["item"] for item in shown["entries"]))
        self.write(
            "item_sales.csv",
            "store,item,date,sales,orders\n"
            "Only Mix,Window Dosa,2026-09-09,12,2\n"
            "Only Mix,Window Dosa,2026-10-08,8,1\n"
            "Only Mix,Outside Dosa,2026-08-01,99,9\n",
        )
        feeds = load_feeds(self.data.name)
        shown = present_menu_mix(feeds, list_stores(feeds)[0], (date(2026, 9, 9), date(2026, 10, 8)))
        self.assertEqual(shown["period_label"], "9 Sep–8 Oct 2026")
        self.assertEqual([item["item"] for item in shown["entries"]], ["Window Dosa"])
        self.assertEqual(shown["entries"][0]["sales"], "₹20")
        self.assertEqual(shown["entries"][0]["orders"], "3")


if __name__ == "__main__":
    unittest.main()
