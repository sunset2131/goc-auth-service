"""Runs inside a disposable client container on the mock network."""
import os
import sys
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import httpx


def check(value, label):
    if not value:
        raise AssertionError(label)


class Menu(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href"))


def run():
    key = os.environ["GOC_MOCK_CLIENT_KEY"]
    portal = "http://mock-goc:8000"
    auth = "http://auth:8000/v1/auth/verify"
    with httpx.Client(timeout=6, trust_env=False, follow_redirects=False) as client:
        def verify(body, credential=key):
            return client.post(auth, json=body, headers={"Authorization": "Bearer " + credential})

        def error(res, status, code):
            check(res.status_code == status and res.json() == {"detail": {"code": code}}, code)
            check(res.headers.get("cache-control") == "no-store" and res.headers.get("x-request-id"), "headers")

        if sys.argv[-1] in ("refused", "dns"):
            error(verify({"snc_token": "mock-disconnected"}), 502, "GOC_UNAVAILABLE")
            print("PASS", sys.argv[-1])
            return

        menu = Menu()
        menu.feed(client.get(portal + "/").text)
        error(verify({"snc_token": "mock+/unknown="}), 403, "GOC_TOKEN_INVALID")
        check(client.get(portal + "/launch/other").status_code == 404, "unknown scenario")
        check(client.get(portal + "/launch/alice?next=https://invalid.test/").status_code == 400, "fixed target")
        cases = {
            "invalid": (403, "GOC_TOKEN_INVALID"), "expired": (403, "GOC_TOKEN_INVALID"),
            "missing": (400, "INVALID_REQUEST"), "timeout": (504, "GOC_TIMEOUT"),
            "malformed": (502, "GOC_BAD_RESPONSE"), "unavailable": (502, "GOC_UNAVAILABLE"),
        }
        expected = {"/launch/" + scenario for scenario in ("alice", "bob", *cases)}
        check(set(menu.links) == expected and len(menu.links) == len(expected), "menu links")
        seen = set()
        for scenario in ("alice", "bob", "alice", *cases):
            path = "/launch/" + scenario
            res = client.get(portal + path)
            check(res.status_code == 303 and res.headers["cache-control"] == "no-store", "launch")
            target = urlsplit(res.headers["location"])
            check((target.scheme, target.netloc, target.path, target.fragment) ==
                  ("http", "127.0.0.1:18080", "/smc/", ""), "target")
            query = parse_qs(target.query, keep_blank_values=True)
            check(query.pop("isAddShsncToken") == ["true"], "menu flag")
            tokens = query.pop("snc-token", [])
            check(not query and len(tokens) == int(scenario != "missing"), "token count")
            body = {"snc_token": tokens[0]} if tokens else {}
            if tokens:
                check(tokens[0].startswith("mock+/") and tokens[0] not in seen, "new ticket")
                seen.add(tokens[0])
            if scenario == "bob":
                error(verify(body, "wrong-service-credential"), 401, "CLIENT_UNAUTHORIZED")
            result = verify(body)
            if scenario in cases:
                error(result, *cases[scenario])
            else:
                check(result.status_code == 200 and result.json() == {
                    "user_id": "101" if scenario == "alice" else "102",
                    "username": scenario, "display_name": scenario.title(),
                } and "set-cookie" not in result.headers, "identity or cookie leakage")
            print("PASS", scenario, result.status_code)


if __name__ == "__main__":
    run()
