"""
api/routes/health.py — Scraper health check endpoint.

GET /api/health/scraper
Response shape (from design doc):
    {
        "status":       "ok" | "error",
        "last_run":     "<ISO8601>" | null,
        "last_success": "<ISO8601>" | null,
        "message":      "<str>"
    }
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from api.deps import get_session
from pipeline.core.db_writer import get_scraper_health

router = APIRouter()


@router.get("/api/health/scraper")
def scraper_health(session: Session = Depends(get_session)) -> dict:
    """Return the status of the last pipeline run.

    - status "ok"    → last run succeeded (or no run has occurred yet is mapped to "error")
    - status "error" → last run failed or was aborted
    """
    return get_scraper_health(session)
