import os
import unittest
from unittest.mock import Mock, patch

import requests

from app.football_data import FootballApiClient, FootballApiError


class FootballApiClientTests(unittest.TestCase):
    def test_table_uses_expected_endpoint_and_auth_header(self):
        session = Mock()
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"data": {"table": [{"club_name": "Arsenal"}]}}
        session.get.return_value = response

        client = FootballApiClient("test-secret", session=session)
        rows = client.get_table()

        self.assertEqual(rows[0]["club_name"], "Arsenal")
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], "https://api.footballapi.org/v1/competitions/premier-league/seasons/2026/table")
        self.assertEqual(kwargs["headers"]["X-API-Key"], "test-secret")
        self.assertNotIn("test-secret", args[0])
        self.assertEqual(client.request_count, 1)

    def test_results_pagination_uses_next_page_when_cursor_is_absent(self):
        session = Mock()
        first = Mock(status_code=200)
        first.json.return_value = {
            "data": [{"match_id": "mt_first"}],
            "meta": {"next_cursor": None, "next_page": 2},
        }
        second = Mock(status_code=200)
        second.json.return_value = {
            "data": [{"match_id": "mt_second"}],
            "meta": {"next_cursor": None},
        }
        session.get.side_effect = [first, second]

        client = FootballApiClient("test-secret", session=session)
        rows = client.get_results()

        self.assertEqual([row["match_id"] for row in rows], ["mt_first", "mt_second"])
        self.assertEqual(session.get.call_args_list[0].kwargs["params"], {
            "competition": "premier-league",
            "date_from": "2026-07-01",
            "date_to": "2027-06-30",
            "per_page": 1000,
        })
        self.assertEqual(session.get.call_args_list[1].kwargs["params"], {
            "page": 2,
            "per_page": 1000,
        })
        self.assertEqual(client.request_count, 2)

    def test_missing_key_fails_closed(self):
        with patch.dict(os.environ, {"FOOTBALL_API_KEY": ""}):
            with self.assertRaisesRegex(FootballApiError, "FOOTBALL_API_KEY"):
                FootballApiClient("")

    def test_network_error_does_not_leak_key(self):
        session = Mock()
        session.get.side_effect = requests.Timeout("timeout")
        client = FootballApiClient("test-secret", session=session)
        with self.assertRaises(FootballApiError) as caught:
            client.get_table()
        self.assertNotIn("test-secret", str(caught.exception))
        self.assertIn("Timeout", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
