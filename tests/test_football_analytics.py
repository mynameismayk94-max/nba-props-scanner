import os
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch

import psycopg

from app import football_analytics


class FootballAnalyticsTests(unittest.TestCase):
    def test_requires_separate_football_database_url(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgres://nba", "FOOTBALL_DATABASE_URL": ""}):
            with self.assertRaisesRegex(RuntimeError, "FOOTBALL_DATABASE_URL"):
                football_analytics._database_url()

    def test_serializes_decimal_and_datetime(self):
        value = {"average": Decimal("4.25"), "date": datetime(2026, 12, 31, tzinfo=timezone.utc)}
        result = football_analytics._json_value(value)
        self.assertEqual(result["average"], 4.25)
        self.assertEqual(result["date"], "2026-12-31T00:00:00+00:00")

    @patch("app.football_analytics.psycopg.connect", side_effect=psycopg.OperationalError("private connection detail"))
    @patch.dict(os.environ, {"FOOTBALL_DATABASE_URL": "postgres://football-staging"})
    def test_database_errors_are_sanitized(self, connect):
        with self.assertRaisesRegex(RuntimeError, "Banco isolado da Premier League"):
            football_analytics._fetch_all("SELECT 1")
        connect.assert_called_once()

    @patch("app.football_analytics.psycopg.connect")
    @patch.dict(os.environ, {"FOOTBALL_DATABASE_URL": "postgres://football-staging"})
    def test_latest_table_reads_only_football_tables(self, connect):
        cursor = MagicMock()
        cursor.fetchall.return_value = [{
            "snapshot_date": datetime(2026, 12, 31, tzinfo=timezone.utc).date(),
            "club_id": "cl_arsenal",
            "club_name": "Arsenal",
            "position": 1,
            "played": 18,
            "won": 14,
            "drawn": 2,
            "lost": 2,
            "goals_for": 40,
            "goals_against": 15,
            "goal_difference": 25,
            "points": 44,
            "form": "WWDWW",
        }]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        connect.return_value.__enter__.return_value = connection

        result = football_analytics.get_latest_table()

        self.assertEqual(result["teams"][0]["club_name"], "Arsenal")
        self.assertIn("football_pl_table_snapshots", cursor.execute.call_args.args[0])
        self.assertNotIn("candidate_snapshots", cursor.execute.call_args.args[0])
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 8)


if __name__ == "__main__":
    unittest.main()
