"""Safe API-Football coverage probe for Premier League seasons.

Uses at most two requests and never prints the API key.
Run with API_FOOTBALL_KEY set in the environment.
"""
import json
import os
import sys

import requests

BASE_URL = "https://v3.football.api-sports.io/leagues"
LEAGUE_ID = 39
SEASONS = (2026, 2024)


def main():
    api_key = os.getenv("API_FOOTBALL_KEY")
    if not api_key:
        print("CONFIG_ERROR: defina API_FOOTBALL_KEY no ambiente.")
        return 2

    headers = {"x-apisports-key": api_key}
    for season in SEASONS:
        try:
            response = requests.get(
                BASE_URL,
                params={"id": LEAGUE_ID, "season": season},
                headers=headers,
                timeout=20,
            )
        except requests.RequestException as exc:
            print(f"season={season} NETWORK_ERROR: {type(exc).__name__}")
            continue

        print(f"season={season} http_status={response.status_code}")
        try:
            payload = response.json()
        except ValueError:
            print("  INVALID_JSON")
            continue

        errors = payload.get("errors") or {}
        if errors:
            print("  api_errors=" + json.dumps(errors, ensure_ascii=False))

        entries = payload.get("response") or []
        if not entries:
            print("  available=False (sem resultado para liga/temporada)")
            continue

        entry = entries[0]
        league = entry.get("league") or {}
        coverage = entry.get("coverage") or {}
        fixtures = coverage.get("fixtures") or {}
        summary = {
            "available": True,
            "league": league.get("name"),
            "league_id": league.get("id"),
            "season": entry.get("seasons", [{}])[0].get("year", season),
            "standings": coverage.get("standings"),
            "fixture_statistics": fixtures.get("statistics_fixtures"),
            "player_statistics": fixtures.get("statistics_players"),
            "events": fixtures.get("events"),
        }
        print("  result=" + json.dumps(summary, ensure_ascii=False))

    return 0


if __name__ == "__main__":
    sys.exit(main())
