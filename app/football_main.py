"""Aplicação independente da Premier League 2026/27.

Não importa a aplicação NBA, autenticação, cobrança ou DATABASE_URL.
"""
from fastapi import FastAPI
from app.football_routes import router as football_router

app = FastAPI(
    title="Premier League Analytics",
    description="API isolada de dados e estatísticas coletivas da Premier League 2026/27.",
    version="1.0.0",
)

app.include_router(football_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "premier-league-analytics", "season": "2026/27"}
