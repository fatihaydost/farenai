"""Sign-in for a self-hosted FarenAI: session check, sign-in routes and the built interface."""

from __future__ import annotations

from http.cookies import CookieError, SimpleCookie
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from faren.hosting import SESSION_TTL_S, SessionSigner

SESSION_COOKIE: str = "faren_session"
HEALTH_PATH: str = "/healthz"
OPEN_PATHS: frozenset[str] = frozenset(
    {HEALTH_PATH, "/api/auth/status", "/api/auth/sign-in", "/api/auth/sign-out"}
)


class SignInRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=1024)


def _is_signed_in(signer: SessionSigner, scope: Scope) -> bool:
    try:
        cookie = SimpleCookie(Headers(scope=scope).get("cookie", ""))
    except CookieError:
        return False
    morsel = cookie.get(SESSION_COOKIE)
    return morsel is not None and signer.verify(morsel.value)


def _is_open(scope: Scope) -> bool:
    """Everything needs a session except the sign-in routes and the interface files."""
    path: str = scope["path"]
    if path in OPEN_PATHS:
        return True
    is_interface = not path.startswith("/api") and path != "/openapi.json"
    return is_interface and scope["method"] in ("GET", "HEAD")


class SessionMiddleware:
    """Answers 401 to API requests without a valid session. Does not buffer event streams."""

    def __init__(self, app: ASGIApp, *, signer: SessionSigner) -> None:
        self._app = app
        self._signer = signer

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": "Sign in first"})
            return
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Frame-Options"] = "DENY"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                if scope["path"] in ("/", "/index.html"):
                    headers["Cache-Control"] = "no-cache"
            await send(message)

        if not _is_open(scope) and not _is_signed_in(self._signer, scope):
            denied = JSONResponse(
                {"detail": "Sign in first"}, 401, headers={"Cache-Control": "no-store"}
            )
            await denied(scope, receive, send_with_headers)
            return
        await self._app(scope, receive, send_with_headers)


def create_auth_router(signer: SessionSigner | None) -> APIRouter:
    """Sign-in routes. Without a signer (the desktop version) only the status route exists."""
    router = APIRouter(prefix="/api/auth", include_in_schema=False)

    @router.get("/status")
    async def status(request: Request, response: Response) -> dict[str, bool]:
        response.headers["Cache-Control"] = "no-store"
        return {
            "required": signer is not None,
            "signed_in": signer is None or _is_signed_in(signer, request.scope),
        }

    if signer is None:
        return router

    @router.post("/sign-in")
    async def sign_in(body: SignInRequest, request: Request) -> Response:
        wait_s = signer.retry_after_s()
        if wait_s > 0:
            return JSONResponse(
                {"detail": "Too many attempts"}, 429, headers={"Retry-After": str(wait_s)}
            )
        session = signer.sign_in(body.password)
        if session is None:
            return JSONResponse({"detail": "Wrong password"}, 403)
        response = Response(status_code=204)
        response.set_cookie(
            SESSION_COOKIE,
            session,
            max_age=SESSION_TTL_S,
            httponly=True,
            samesite="lax",
            # The guard has already matched Origin against the configured addresses.
            secure=request.headers.get("origin", "").startswith("https://"),
        )
        return response

    @router.post("/sign-out")
    async def sign_out() -> Response:
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, httponly=True, samesite="lax")
        return response

    return router


def mount_interface(app: FastAPI, ui_dir: Path | None) -> None:
    """Serve the health probe and the built interface. Call after every API router."""

    @app.get(HEALTH_PATH, include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    if ui_dir is not None:
        app.mount("/", StaticFiles(directory=ui_dir, html=True), name="interface")
