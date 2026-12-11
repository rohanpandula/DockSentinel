from __future__ import annotations

from flask import Blueprint

from app.models import SentinelState
from app.schemas.health import HealthResponse
from app.schemas.sentinel import SentinelStateSchema

bp = Blueprint("health_api", __name__, url_prefix="/api")


@bp.get("/health")
def health():
    state = SentinelState.singleton()
    if not state.enabled:
        status = "stopped"
    elif state.runtime_status == "degraded" or (state.llm_failure_count or 0) > 0 or bool(state.last_error):
        status = "degraded"
    else:
        status = "ok"
    return HealthResponse(status=status, runtime=SentinelStateSchema.model_validate(state)).model_dump(), 200
