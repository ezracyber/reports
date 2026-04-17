"""
api/main.py -- FastAPI application entry point.

Start with:
    cd /var/www/reports
    .venv/bin/uvicorn api.main:app --host 0.0.0.0 --port 8000

Or with auto-reload (development):
    .venv/bin/uvicorn api.main:app --reload --port 8000
"""
from __future__ import annotations

from dotenv import load_dotenv

# Load .env before any module that reads DATABASE_URL
load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.routes.health import router as health_router

app = FastAPI(
    title="TCRA Open Data Portal API",
    description="Public API for Tanzania Communications Regulatory Authority statistics.",
    version="0.1.0",
    docs_url="/api/explorer",
    redoc_url="/api/reference",
)

# CORS: allow all origins so browser-based frontends can call this public API.
# Restrict origins in production once the frontend domain is known.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

# Routers
app.include_router(health_router)


@app.get("/api/health")
def health() -> dict:
    """Basic liveness probe -- returns ok if the process is running."""
    return {"status": "ok"}

