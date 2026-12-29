import time
import unittest
from unittest.mock import patch

import requests

from app import main


class TeamScheduleStaleCacheTests(unittest.TestCase):
    def setUp(self):
        with main._TEAM_SCHEDULE_STALE_CACHE_LOCK:
            main._TEAM_SCHEDULE_STALE_CACHE.clear()
            main._TEAM_SCHEDULE_FAILURE_CACHE.clear()

    def tearDown(self):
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

    def test_cache_metrics_supports_explicit_schedule_cache(self):
        with main._TEAM_SCHEDULE_STALE_CACHE_LOCK:
            main._TEAM_SCHEDULE_STALE_CACHE[("BOS", 2027)] = (
                time.time(),
                (("2026-12-27", "W"),),
            )

        metrics = main._cache_metrics(main.fetch_team_schedule_cached)

        self.assertEqual(metrics["currsize"], 1)
        self.assertEqual(metrics["hits"], 0)
        self.assertEqual(metrics["misses"], 0)

    def test_uses_last_valid_schedule_when_espn_fails(self):
        with patch.object(
            main, "request_json", return_value=self.valid_schedule()
        ):
            first = main.fetch_team_schedule_cached("BOS", 2027, 1)

        self.assertEqual(first["games"], (("2026-12-27", "W"),))
        self.assertFalse(first["stale"])

        # Força expiração do cache de sucesso para simular uma nova janela.
        with main._TEAM_SCHEDULE_STALE_CACHE_LOCK:
            main._TEAM_SCHEDULE_STALE_CACHE[("BOS", 2027)] = (
                time.time() - main._TEAM_SCHEDULE_CACHE_TTL_SECONDS - 1,
                first["games"],
            )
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

    def test_retries_espn_after_failure_cooldown(self):
        with patch.object(
            main,
            "request_json",
            side_effect=requests.HTTPError("403 Client Error: Forbidden"),
        ):
            with self.assertRaises(requests.HTTPError):
                main.fetch_team_schedule_cached("BOS", 2027, 1)

        with main._TEAM_SCHEDULE_STALE_CACHE_LOCK:
            main._TEAM_SCHEDULE_FAILURE_CACHE[("BOS", 2027)] = time.time() - 61

        with patch.object(
            main, "request_json", return_value=self.valid_schedule()
        ) as request:
            recovered = main.fetch_team_schedule_cached("BOS", 2027, 2)

        self.assertEqual(request.call_count, 1)
        self.assertFalse(recovered["stale"])
        self.assertEqual(recovered["games"], (("2026-12-27", "W"),))


if __name__ == "__main__":
    unittest.main()
