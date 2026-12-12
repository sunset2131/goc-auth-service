import logging
import os
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from .config import configure, parse_object
from .goc import Rejected, verify

# The upstream GET query contains an opaque login credential.
for name in ("httpx", "httpcore"):
    logging.getLogger(name).setLevel(logging.WARNING)
log = logging.getLogger("uvicorn.error")


async def _token(request: Request) -> str:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise Rejected(415, "INVALID_CONTENT_TYPE")
    raw = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 16384:
                raise Rejected(413, "REQUEST_TOO_LARGE")
            raw.extend(chunk)
        obj = parse_object(raw.decode("utf-8"))
        token = obj.get("snc_token")
        if (len(obj) != 1 or not isinstance(token, str) or not 1 <= len(token.encode()) <= 8192
                or not token.isprintable() or any(c.isspace() for c in token)):
            raise ValueError
        return token
    except (ValueError, RecursionError, ClientDisconnect):
        raise Rejected(400, "INVALID_REQUEST") from None


def create_app(env=None, *, transport=None):
    app = FastAPI(openapi_url=None, redirect_slashes=False)
    settings = configure(os.environ if env is None else env)

    @app.middleware("http")
    async def response_metadata(request: Request, call_next):
        request_id = uuid.uuid4().hex
        try:
            response = await call_next(request)
        except Exception:
            # Never let an upstream URL, payload or header reach the ASGI traceback.
            request.state.code = "INTERNAL_ERROR"
            response = JSONResponse({"detail": {"code": "INTERNAL_ERROR"}}, status_code=500)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Request-ID"] = request_id
        status = response.status_code
        code = getattr(request.state, "code", "OK" if status < 400 else "HTTP_ERROR")
        log.info("id=%s status=%s code=%s", request_id, status, code)
        return response

    @app.exception_handler(Rejected)
    async def rejected(request: Request, exc: Rejected):
        request.state.code = exc.code
        return JSONResponse({"detail": {"code": exc.code}}, status_code=exc.status)

    def configured():
        if settings is None:
            raise Rejected(503, "SERVICE_NOT_CONFIGURED")
        return settings

    @app.get("/health/live")
    async def live():
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready():
        configured()
        return {"status": "ok"}

    @app.post("/v1/auth/verify")
    async def verify_request(request: Request):
        config = configured()
        headers = request.headers.getlist("authorization")
        if len(headers) != 1 or not config.accepts(headers[0]):
            raise Rejected(401, "CLIENT_UNAUTHORIZED")
        return await verify(config, await _token(request), transport)

    return app


app = create_app()
