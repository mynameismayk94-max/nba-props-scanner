import unittest
from unittest.mock import patch

import requests

from app import main


class TeamScheduleStaleCacheTests(unittest.TestCase):
    def setUp(self):
        main.fetch_team_schedule_cached.cache_clear()
        with main._TEAM_SCHEDULE_STALE_CACHE_LOCK:
            main._TEAM_SCHEDULE_STALE_CACHE.clear()
            main._TEAM_SCHEDULE_FAILURE_CACHE.clear()

    def tearDown(self):
        main.fetch_team_schedule_cached.cache_clear()
        with main._TEAM_SCHEDULE_STALE_CACHE_LOCK:
            main._TEAM_SCHEDULE_STALE_CACHE.clear()
            main._TEAM_SCHEDULE_FAILURE_CACHE.clear()

    @staticmethod
    def valid_schedule():
        return {
            "events": [{
                "date": "2026-12-27T18:00:00Z",
                "competitions": [{
                    "status": {"type": {"completed": True}},
                    "competitors": [
                        {
                            "team": {"abbreviation": "BOS"},
                            "winner": True,
                            "score": "110",
                        },
                        {
                            "team": {"abbreviation": "NYK"},
                            "winner": False,
                            "score": "104",
                        },
                    ],
                }],
            }]
        }

    def test_uses_last_valid_schedule_when_espn_fails(self):
        with patch.object(
            main, "request_json", return_value=self.valid_schedule()
        ):
            first = main.fetch_team_schedule_cached("BOS", 2027, 1)

        self.assertEqual(first["games"], (("2026-12-27", "W"),))
        self.assertFalse(first["stale"])

        with patch.object(
            main,
            "request_json",
            side_effect=requests.HTTPError("403 Client Error: Forbidden"),
        ):
            fallback = main.fetch_team_schedule_cached("BOS", 2027, 2)

        self.assertEqual(fallback["games"], first["games"])
        self.assertTrue(fallback["stale"])
        self.assertGreaterEqual(fallback["age_seconds"], 0)

    def test_does_not_create_fallback_when_no_valid_schedule_exists(self):
        with patch.object(
            main,
            "request_json",
            side_effect=requests.HTTPError("403 Client Error: Forbidden"),
        ):
            with self.assertRaises(requests.HTTPError):
                main.fetch_team_schedule_cached("BOS", 2027, 1)

    def test_failure_cooldown_prevents_repeated_espn_requests(self):
        with patch.object(
            main,
            "request_json",
            side_effect=requests.HTTPError("403 Client Error: Forbidden"),
        ) as request:
            with self.assertRaises(requests.HTTPError):
                main.fetch_team_schedule_cached("BOS", 2027, 1)
            with self.assertRaises(RuntimeError):
                main.fetch_team_schedule_cached("BOS", 2027, 2)

        self.assertEqual(request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
