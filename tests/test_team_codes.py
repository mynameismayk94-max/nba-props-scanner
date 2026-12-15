import unittest

from app.team_codes import espn_team_slug, normalize_team_abbreviation


class TeamCodeNormalizationTests(unittest.TestCase):
    def test_provider_and_nba_abbreviations_normalize_to_same_team(self):
        aliases = {"GS": "GSW", "NO": "NOP", "NY": "NYK",
                   "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
        for provider_code, nba_code in aliases.items():
            with self.subTest(provider_code=provider_code):
                self.assertEqual(normalize_team_abbreviation(provider_code), nba_code)
                self.assertEqual(normalize_team_abbreviation(nba_code), nba_code)

    def test_unknown_abbreviation_is_preserved(self):
        self.assertEqual(normalize_team_abbreviation(" xyz "), "XYZ")

    def test_espn_schedule_slugs(self):
        expected = {"GSW": "gs", "NOP": "no", "NYK": "ny",
                    "SAS": "sa", "UTA": "utah", "WAS": "wsh", "BOS": "bos"}
        for team, slug in expected.items():
            with self.subTest(team=team):
                self.assertEqual(espn_team_slug(team), slug)


if __name__ == "__main__":
    unittest.main()
