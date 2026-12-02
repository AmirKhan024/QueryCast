"""HTTP API.

/health = liveness: the process is up (no dependencies checked, so it stays cheap).
/ready  = readiness: dependencies (the database) are reachable, so traffic can be sent here.
"""

import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Response, status

from querycast import __version__, db
from querycast.config import Settings, get_settings

logger = logging.getLogger("querycast.api")

app = FastAPI(title="QueryCast", version=__version__)

SettingsDep = Annotated[Settings, Depends(get_settings)]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/ready")
def ready(settings: SettingsDep, response: Response) -> dict[str, str]:
    try:
        db.ping(settings)
    except Exception as exc:  # report not-ready instead of crashing
        # Log only the error type: messages can contain connection details.
        logger.warning("readiness check failed: %s", type(exc).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "unreachable"}
    return {"status": "ready", "database": "ok"}
