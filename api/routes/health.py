"""
routes/health.py — Health Check Endpoint (Phase 2)

GET /health  →  { "status": "ok" }

This is the simplest possible liveness probe.  Load balancers and
container orchestrators (Docker Compose healthcheck, Kubernetes liveness
probe) hit this endpoint to decide whether the service is up.

No database query is performed here — we only confirm the process is
alive and the event loop is responding.  When FRONTIER_BACKEND=redis the
response also reports whether Redis is reachable (HTTP 503 if not).
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from crawler.frontier_factory import backend_name, check_backend

router = APIRouter()


@router.get("/health", tags=["Health"])
def health_check() -> JSONResponse:
    """
    Liveness check.

    Returns
    -------
    JSON
        ``{ "status": "ok" }`` with HTTP 200.
    """
    body = {"status": "ok"}
    if backend_name() == "redis":                    # Phase 3: readiness of the crawl queue
        problem = check_backend()
        body["redis"] = "ok" if problem is None else "unavailable"
        if problem:
            body["status"] = "degraded"
    return JSONResponse(content=body, status_code=200 if body["status"] == "ok" else 503)
