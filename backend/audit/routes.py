from __future__ import annotations

from fastapi import APIRouter, Header

from backend.audit import chronicle as chronicle_svc
from backend.identity.routes import _require_session

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("/open-traces")
def open_traces(
    run_code: str | None = None,
    limit: int = 200,
    authorization: str | None = Header(default=None),
) -> dict:
    _require_session(authorization)
    return {"items": chronicle_svc.list_open_traces(trace_code=run_code, limit=limit)}
