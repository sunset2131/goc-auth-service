import asyncio

import httpx

from .config import Settings, parse_object


class Rejected(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(code)


def _text(value) -> str:
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError
    return value.strip()


def _identity(body: bytearray) -> dict:
    payload = parse_object(body.decode("utf-8"))
    codes = [payload[k] for k in ("msgCode", "code") if k in payload]
    if not codes or any(type(c) is not int or c != codes[0] for c in codes):
        raise ValueError
    if codes[0] in (401, 403):
        raise Rejected(403, "GOC_TOKEN_INVALID")
    if codes[0] != 200:
        raise ValueError

    info = payload["data"]["userInfo"]
    if not isinstance(info, dict):
        raise ValueError
    names = {_text(info[k]) for k in ("username", "userName") if info.get(k) not in (None, "")}
    if len(names) != 1:
        raise ValueError
    username = names.pop()
    display = next((_text(info[k]) for k in ("alias", "nickname")
                    if info.get(k) not in (None, "")), username)
    uid = info.get("userId")
    if uid is not None:
        uid = str(uid) if type(uid) is int else _text(uid)
    return {"user_id": uid, "username": username, "display_name": display}


async def verify(settings: Settings, token: str, transport=None) -> dict:
    try:
        # A shared client's cookie jar would carry Set-Cookie across users.
        async with asyncio.timeout(settings.timeout), httpx.AsyncClient(
            timeout=settings.timeout, follow_redirects=False, trust_env=False, transport=transport
        ) as client:
            async with client.stream("GET", settings.url, params={"token": token},
                                     headers={"Accept": "application/json", "Accept-Encoding": "identity",
                                              "Cache-Control": "no-cache, no-store", "Pragma": "no-cache"}) as res:
                if res.status_code in (401, 403):
                    raise Rejected(403, "GOC_TOKEN_INVALID")
                if res.status_code == 429 or res.status_code >= 500:
                    raise Rejected(502, "GOC_UNAVAILABLE")
                if res.status_code != 200 or res.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError
                body = bytearray()
                async for chunk in res.aiter_bytes():
                    if len(body) + len(chunk) > 256 * 1024:
                        raise ValueError
                    body.extend(chunk)
                return _identity(body)
    except (TimeoutError, httpx.TimeoutException):
        raise Rejected(504, "GOC_TIMEOUT") from None
    except (httpx.HTTPError, OSError):
        raise Rejected(502, "GOC_UNAVAILABLE") from None
    except (KeyError, TypeError, ValueError, RecursionError, httpx.InvalidURL):
        raise Rejected(502, "GOC_BAD_RESPONSE") from None
