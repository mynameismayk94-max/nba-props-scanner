"""Rotas isoladas da Premier League; ainda não montadas no app principal."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app import football_analytics as analytics

router = APIRouter(
    prefix="/api/football/premier-league",
    tags=["Premier League"],
)


@router.get("/table")
def premier_league_table():
    try:
        return analytics.get_latest_table()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/teams")
def premier_league_teams():
    try:
        return {
            "competition": "Premier League",
            "season": "2026/27",
            "teams": analytics.get_team_overview(),
        }
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/teams/{club_id}")
def premier_league_team_detail(
    club_id: str,
    recent: int = Query(default=10, ge=1, le=20),
):
    try:
        result = analytics.get_team_detail(club_id, recent_limit=recent)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Clube não encontrado ou sem partidas finalizadas.")
    return result
