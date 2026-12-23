"""Focused tests for the UI overhaul, Location Finder fixes, Reputation fallback, and Wizard freshness."""

import os
import tempfile
import unittest
from unittest.mock import patch

_DB = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + _DB.name)
os.environ.setdefault("SECRET_KEY", "test-secret")

from app import create_app
from app.chat.correctness import day_counts_as_loaded, day_status
from app.chat.sizing import freshness
from app.owner_dashboard import _rating, build_owner_dashboard
from tests.stitch import page


class UiOverhaulTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.client.session_transaction() as sess:
            sess["user"] = {"name": "Siddhant Dalmia", "email": "siddhant@dalgreenfoods.com"}
            sess["user_email"] = "siddhant@dalgreenfoods.com"

    def test_locations_tab_puts_scorer_at_top_with_upfront_places_autocomplete(self):
        html = self.client.get("/locations").get_data(as_text=True)
        self.assertIn('id="score-form"', html)
        self.assertIn('name="location_query"', html)
        self.assertIn("initLocationAutocomplete", html)
        self.assertNotIn('types: ["geocode", "establishment"]', html)
        # Scorer appears before the shortlist table
        self.assertLess(html.index('id="score-form"'), html.index("Where to look"))
        self.assertIn("cc-table", html)

    def test_location_finder_form_loads_places_upfront_without_conflicting_types(self):
        html = self.client.get("/location-finder").get_data(as_text=True)
        self.assertIn('id="score-form"', html)
        self.assertIn("initLocationAutocomplete", html)
        self.assertNotIn('types: ["geocode", "establishment"]', html)
        self.assertLess(html.index('id="score-form"'), html.index("Best next sites"))

    @patch("app.routes.location_finder.fetch_places_by_type", return_value=[])
    @patch("app.routes.location_finder.get_location_name", return_value="Khan Market, New Delhi")
    @patch("app.routes.location_finder.fetch_eateries")
    @patch("app.routes.location_finder.geocode_location", return_value=(28.6001, 77.2270, "Khan Market, New Delhi"))
    def test_location_finder_geocoding_fallback_on_typed_query(self, geo, eateries, _name, _nearby):
        eateries.return_value = [
            {
                "place_id": f"p{i}",
                "name": f"Cafe {i}",
                "rating": 4.4,
                "user_ratings_total": 300 - i,
                "types": ["cafe", "restaurant"],
                "geometry": {"location": {"lat": 28.6001, "lng": 77.2270}},
            }
            for i in range(20)
        ]
        response = self.client.post(
            "/location-finder",
            data={"location_query": "Khan Market, New Delhi", "radius": "500", "site_format": "high_street"},
        )
        self.assertEqual(response.status_code, 200)
        geo.assert_called_once_with("Khan Market, New Delhi")
        body = response.get_data(as_text=True)
        self.assertIn("Khan Market, New Delhi", body)
        self.assertIn("Show all 20", body)
        self.assertIn("cc-table", body)

    def test_reputation_channel_fallback_computes_weighted_rating(self):
        row = {
            "rating": "",
            "review_count": "",
            "google_rating": "5",
            "google_reviews": "10",
            "swiggy_rating": "4",
            "swiggy_reviews": "10",
            "zomato_rating": "",
            "zomato_reviews": "",
        }
        rating, reviews = _rating(row)
        self.assertAlmostEqual(rating, 4.5, places=2)
        self.assertEqual(reviews, 20.0)

        view = build_owner_dashboard()
        self.assertTrue(view["reputation"]["rating"])
        self.assertTrue(view["reputation"]["reviews"])
        # Chart stays on recent window and includes y-axis labels and last-actual dot
        self.assertLessEqual(len(view["chart"]["points"]), 40)
        svg = str(view["chart"]["svg"])
        self.assertIn("chart-axis", svg)
        self.assertIn("chart-dot", svg)

    def test_home_uses_clean_tables_no_as_is_footer_and_real_reputation(self):
        html = page(self.client, "/board")
        self.assertIn("cc-table", html)
        self.assertNotIn("chart-legend", html)
        self.assertNotIn('id="trend"', html)
        self.assertNotIn("kpi-spark", html)
        self.assertNotIn("without warranty of any kind", html)
        self.assertNotIn(">no data</p>", html)

    def test_wizard_freshness_reflects_loaded_dec_22_data(self):
        self.assertTrue(day_counts_as_loaded("2026-12-22"))
        self.assertEqual(day_status("2026-12-22"), "")
        self.assertIn("Sales through 2026-12-22.", freshness())


if __name__ == "__main__":
    unittest.main()
