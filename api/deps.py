"""
api/deps.py — FastAPI dependency injection for database sessions.

Two-level lazy initialisation:
    1. _engine is created once on first request (reads DATABASE_URL from env).
    2. _SessionLocal is the SQLAlchemy session factory, created alongside _engine.

This avoids import-time DB connection errors when DATABASE_URL is not yet set
(e.g. during unit test collection).

Usage in routes:
    from api.deps import get_session
    from fastapi import Depends
    from sqlalchemy.orm import Session

    @router.get("/something")
    def my_route(session: Session = Depends(get_session)):
        ...
"""
from __future__ import annotations

import os
from typing import Generator

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

_engine = None
_SessionLocal = None


def _get_session_factory() -> sessionmaker:
    """Return the session factory, creating the engine on first call.

    Reads DATABASE_URL from the environment. Raises RuntimeError if unset.
    Callers (get_session) catch this and re-raise as HTTPException(503).
    """
    global _engine, _SessionLocal
    if _SessionLocal is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError(
                "DATABASE_URL environment variable is not set. "
                "Set it before starting the server, e.g.: "
                "export DATABASE_URL=postgresql://user:pass@localhost/dbname"
            )
        _engine = create_engine(url, pool_pre_ping=True)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _SessionLocal


def get_session() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a SQLAlchemy session per request.

    Usage:
        @router.get("/endpoint")
        def endpoint(session: Session = Depends(get_session)):
            ...

    Raises HTTPException(503) on misconfiguration or DB unavailability so FastAPI
    returns a clean JSON error instead of a 500 with a stack trace.
    """
    try:
        factory = _get_session_factory()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Service unavailable: database not configured.") from exc
    try:
        with factory() as session:
            yield session
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Service unavailable: database error.") from exc
