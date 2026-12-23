"""Settings > Data structure: ``GET /api/schema`` for the vendored viewer.

The vendored router takes a fixed list; this app's scan index changes file with
every scan and its email index goes with the Email switch, so the list is built
per request. Sign-in is the app-level ``SignInMiddleware``'s.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response

from src.schema_routes import database_payload
from src.settings import config
from src.settings.data_structure import databases

router = APIRouter()


@router.get("/api/schema")
def get_schema(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"databases": [database_payload(database) for database in databases(config.load())]}
