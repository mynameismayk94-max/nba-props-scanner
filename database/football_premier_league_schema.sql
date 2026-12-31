-- Estrutura isolada do módulo de futebol.
-- Não altera nem referencia tabelas usadas pelo NBA Props Analytics.

CREATE TABLE IF NOT EXISTS football_pl_matches (
    match_id TEXT PRIMARY KEY,
    season_start_year SMALLINT,
    kickoff_utc TIMESTAMPTZ,
    match_status TEXT NOT NULL,
    home_club_id TEXT,
    home_club_name TEXT,
    away_club_id TEXT,
    away_club_name TEXT,
    home_goals SMALLINT,
    away_goals SMALLINT,
    stats_status TEXT,
    home_figures JSONB,
    away_figures JSONB,
    raw_payload JSONB NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_football_pl_matches_kickoff
    ON football_pl_matches (kickoff_utc);

CREATE INDEX IF NOT EXISTS idx_football_pl_matches_home_club
    ON football_pl_matches (home_club_id, kickoff_utc);

CREATE INDEX IF NOT EXISTS idx_football_pl_matches_away_club
    ON football_pl_matches (away_club_id, kickoff_utc);

CREATE TABLE IF NOT EXISTS football_pl_table_snapshots (
    snapshot_date DATE NOT NULL,
    club_id TEXT NOT NULL,
    club_name TEXT NOT NULL,
    position SMALLINT,
    played SMALLINT,
    won SMALLINT,
    drawn SMALLINT,
    lost SMALLINT,
    goals_for SMALLINT,
    goals_against SMALLINT,
    goal_difference SMALLINT,
    points SMALLINT,
    form TEXT,
    raw_payload JSONB NOT NULL,
    captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (snapshot_date, club_id)
);

CREATE INDEX IF NOT EXISTS idx_football_pl_table_position
    ON football_pl_table_snapshots (snapshot_date, position);

CREATE TABLE IF NOT EXISTS football_pl_sync_runs (
    id BIGSERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    api_calls INTEGER NOT NULL DEFAULT 0,
    results_received INTEGER NOT NULL DEFAULT 0,
    fixtures_received INTEGER NOT NULL DEFAULT 0,
    table_rows_received INTEGER NOT NULL DEFAULT 0,
    error_message TEXT
);
