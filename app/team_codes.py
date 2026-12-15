"""Canonical NBA team abbreviations and ESPN schedule slugs.

Keep provider-specific identifiers at the API boundary; use canonical NBA
abbreviations for comparisons and internal joins.
"""

_TEAM_ALIASES = {
    "ATL": "ATL", "BKN": "BKN", "BOS": "BOS", "CHA": "CHA",
    "CHI": "CHI", "CLE": "CLE", "DAL": "DAL", "DEN": "DEN",
    "DET": "DET", "GS": "GSW", "GSW": "GSW", "HOU": "HOU",
    "IND": "IND", "LAC": "LAC", "LAL": "LAL", "MEM": "MEM",
    "MIA": "MIA", "MIL": "MIL", "MIN": "MIN", "NO": "NOP",
    "NOP": "NOP", "NY": "NYK", "NYK": "NYK", "OKC": "OKC",
    "ORL": "ORL", "PHI": "PHI", "PHX": "PHX", "POR": "POR",
    "SA": "SAS", "SAS": "SAS", "SAC": "SAC", "TOR": "TOR",
    "UTAH": "UTA", "UTA": "UTA", "WSH": "WAS", "WAS": "WAS",
}

_ESPN_TEAM_SLUGS = {
    "GSW": "gs", "NOP": "no", "NYK": "ny",
    "SAS": "sa", "UTA": "utah", "WAS": "wsh",
}


def normalize_team_abbreviation(value: object) -> str:
    """Return the canonical NBA abbreviation, preserving unknown values."""
    abbreviation = str(value or "").strip().upper()
    return _TEAM_ALIASES.get(abbreviation, abbreviation)


def espn_team_slug(value: object) -> str:
    """Return the ESPN schedule path slug for a canonical or provider abbreviation."""
    canonical = normalize_team_abbreviation(value)
    return _ESPN_TEAM_SLUGS.get(canonical, canonical.lower())
