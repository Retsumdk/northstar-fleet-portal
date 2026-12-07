"""The screens: one page, three roles, served by the same process as the API.

The page itself is public because it is nothing but a sign-in form and the shell the
JavaScript fills in; every read and every write it performs goes through `/api/v1` and is
checked by the permission matrix. No data is rendered on the server, so a public shell
cannot leak a fleet.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, RedirectResponse

STATIC = Path(__file__).parent / "static"
NO_CACHE = {"Cache-Control": "no-store"}

router = APIRouter()


@router.get("/")
def home() -> RedirectResponse:
    """The portal lives at /ui; a bare host name should not 404."""
    return RedirectResponse("/ui", status_code=307)


@router.get("/ui", include_in_schema=True)
def page() -> FileResponse:
    return FileResponse(STATIC / "index.html", media_type="text/html", headers=NO_CACHE)


@router.get("/ui/app.js")
def script() -> FileResponse:
    return FileResponse(
        STATIC / "app.js", media_type="text/javascript", headers=NO_CACHE
    )


@router.get("/ui/app.css")
def styles() -> FileResponse:
    return FileResponse(STATIC / "app.css", media_type="text/css", headers=NO_CACHE)
