"""Loopback-only development portal and synthetic findUserByToken endpoint."""
import asyncio
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response


def callback_url():
    url = os.getenv("MOCK_APP_URL", "http://127.0.0.1:18080/smc/?isAddShsncToken=true")
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in {"localhost", "127.0.0.1"}
            or parsed.username is not None or not parsed.port or parsed.path != "/smc/"
            or parsed.query != "isAddShsncToken=true" or "#" in url or not url.isprintable()
            or "\\" in url or " " in url):
        raise ValueError("MOCK_APP_URL must be the local /smc/ menu URL with an explicit port")
    return url


app = FastAPI(openapi_url=None, redirect_slashes=False)
callback = callback_url()
menu = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
scenarios = {"alice", "bob", "invalid", "expired", "missing", "timeout", "malformed", "unavailable"}
tickets: dict[str, tuple[float, str]] = {}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update({
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    })
    return response


@app.get("/health/ready")
async def ready():
    return {"status": "ok"}


@app.get("/")
async def portal():
    return HTMLResponse(menu)


@app.get("/launch/{scenario}")
async def launch(scenario: str, request: Request):
    if scenario not in scenarios:
        return Response(status_code=404)
    if request.url.query:
        return Response(status_code=400)
    target = callback
    if scenario != "missing":
        now = time.monotonic()
        while tickets:
            oldest = next(iter(tickets))
            if tickets[oldest][0] > now and len(tickets) < 1024:
                break
            del tickets[oldest]
        ticket = "mock+/" + secrets.token_urlsafe(24) + "="
        tickets[ticket] = (now + 120, scenario)
        target += "&" + urlencode({"snc-token": ticket})
    return RedirectResponse(target, status_code=303)


@app.get("/user/passport/findUserByToken")
async def find_user(request: Request):
    if "cookie" in request.headers or "authorization" in request.headers:
        return Response(status_code=400)
    params = request.query_params.multi_items()
    if len(params) != 1 or params[0][0] != "token":
        return Response(status_code=400)
    expiry, scenario = tickets.get(params[0][1], (0, "invalid"))
    if scenario == "invalid" or expiry <= time.monotonic():
        return Response(status_code=401)
    if scenario == "expired":
        return {"msgCode": 403}
    if scenario == "timeout":
        await asyncio.sleep(8)
        return Response(status_code=503)
    if scenario == "malformed":
        return Response(content=b"{", media_type="application/json")
    if scenario == "unavailable":
        return Response(status_code=503)
    if scenario == "alice":
        info = {"username": "alice", "alias": "Alice", "userId": 101}
    elif scenario == "bob":
        info = {"userName": "bob", "nickname": "Bob", "userId": "102"}
    else:
        return Response(status_code=401)
    return JSONResponse({"msgCode": 200, "data": {
        "userInfo": info, "certification": {"token": "mock-certification"},
    }}, headers={"Set-Cookie": "goc=mock-only-cookie; Path=/; HttpOnly"})
