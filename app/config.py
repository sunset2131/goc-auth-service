import hmac
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def parse_object(raw: str) -> dict:
    value = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("object required")
    return value


@dataclass(frozen=True)
class Settings:
    url: str
    timeout: float
    tokens: tuple[str, ...] = field(repr=False)

    def accepts(self, header: str) -> bool:
        scheme, _, credential = header.partition(" ")
        if scheme.lower() != "bearer" or not credential.isascii():
            return False
        return bool(sum(hmac.compare_digest(credential, key) for key in self.tokens))


def configure(env: Mapping[str, str]) -> Settings | None:
    try:
        clients = parse_object(env.get("GOC_CLIENT_TOKENS", ""))
        for name, key in clients.items():
            if not name.strip() or not isinstance(key, str) or len(key) < 32:
                return None
            if any(ord(c) < 33 or ord(c) > 126 for c in key):
                return None
        if not clients or len(set(clients.values())) != len(clients):
            return None
        url = env.get("GOC_VERIFY_URL", "")
        parts = urlsplit(url)
        if (not url.isprintable() or any(c.isspace() or c in "?#\\" for c in url)
                or parts.scheme not in ("http", "https") or not parts.hostname
                or parts.netloc.endswith(":") or "%" in parts.hostname
                or not all(parts.hostname.removesuffix(".").split("."))
                or parts.port == 0 or parts.username is not None or not httpx.URL(url).host):
            return None
        timeout = float(env.get("GOC_VERIFY_TIMEOUT", "5"))
        if not math.isfinite(timeout) or timeout <= 0:
            return None
        return Settings(url, timeout, tuple(clients.values()))
    except (ValueError, RecursionError, httpx.InvalidURL):
        return None
