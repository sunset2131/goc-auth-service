import asyncio
import json
import unittest

import httpx
from fastapi.testclient import TestClient

from app.main import create_app


KEY = "a" * 40
TOKEN = "fixture+/=&%?#"
ENV = {
    "GOC_CLIENT_TOKENS": json.dumps({"review": KEY, "other": "b" * 40}),
    "GOC_VERIFY_URL": "http://goc.test/user/passport/findUserByToken",
}


def success(**info):
    return {"msgCode": 200, "data": {"userInfo": {"username": "user", **info},
                                     "certification": {"token": "do-not-return"}}}


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.reply = lambda _: httpx.Response(200, json=success(userId=42, alias="测试"))
        self.client = self.make_client()

    def make_client(self, **overrides):
        def dispatch(request):
            self.calls.append(request)
            return self.reply(request)

        app = create_app({**ENV, **overrides}, transport=httpx.MockTransport(dispatch))
        return self.enterContext(TestClient(app))

    def verify(self, *, client=None, key=KEY, token=TOKEN):
        return (client or self.client).post(
            "/v1/auth/verify", json={"snc_token": token}, headers={"Authorization": "Bearer " + key}
        )

    def check_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json(), {"detail": {"code": code}})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertTrue(response.headers["x-request-id"])

    def test_readiness_requires_valid_settings(self):
        for change in (
            {"GOC_CLIENT_TOKENS": "{}"}, {"GOC_CLIENT_TOKENS": '{"a":"short"}'},
            {"GOC_CLIENT_TOKENS": json.dumps({"a": KEY, "b": KEY})},
            {"GOC_CLIENT_TOKENS": '{"a":"' + KEY + '","a":"' + KEY + '"}'},
            {"GOC_VERIFY_URL": "https://user:pass@goc.test/path"},
            {"GOC_VERIFY_URL": "http://goc.test/path?token=value"},
            {"GOC_VERIFY_URL": "http://./path"},
            {"GOC_VERIFY_URL": "http://goc.test:/path"},
            {"GOC_VERIFY_TIMEOUT": "nan"}, {"GOC_VERIFY_TIMEOUT": "0"},
        ):
            with self.subTest(change=change):
                client = self.make_client(**change)
                self.assertEqual(client.get("/health/live").status_code, 200)
                self.assertEqual(client.get("/health/ready").status_code, 503)
                self.check_error(self.verify(client=client), 503, "SERVICE_NOT_CONFIGURED")
        self.assertEqual(self.client.get("/health/ready").status_code, 200)
        self.assertFalse(self.calls)

    def test_only_returns_normalized_identity_and_encodes_query(self):
        res = self.verify()
        self.assertEqual(res.json(), {"username": "user", "display_name": "测试", "user_id": "42"})
        self.assertEqual(res.headers["cache-control"], "no-store")
        self.assertEqual(self.calls[0].url.params.multi_items(), [("token", TOKEN)])
        self.assertNotIn("Authorization", self.calls[0].headers)
        self.assertIn("no-store", self.calls[0].headers["cache-control"])
        self.assertEqual(self.calls[0].method, "GET")

    def test_framework_errors_are_private(self):
        for path, status in (("/docs", 404), ("/v1/auth/verify", 405)):
            res = self.client.get(path, headers={"X-Request-ID": "client-supplied"})
            self.assertEqual(res.status_code, status)
            self.assertEqual(res.headers["cache-control"], "no-store")
            self.assertNotEqual(res.headers["x-request-id"], "client-supplied")

        def unexpected(request):
            raise RuntimeError("sensitive-upstream")

        self.reply = unexpected
        with self.assertLogs(level="INFO") as captured:
            self.check_error(self.verify(), 500, "INTERNAL_ERROR")
        self.assertNotIn("sensitive-upstream", str(captured.output))

    def test_aliases_and_separate_clients(self):
        self.reply = lambda _: httpx.Response(200, json=success())
        self.assertEqual(self.verify().json(), {"username": "user", "user_id": None, "display_name": "user"})
        self.reply = lambda _: httpx.Response(200, json={
            "code": 200, "data": {"userInfo": {"userName": "two", "nickname": "Second"}}
        }, headers={"Set-Cookie": "SESSION=previous; Path=/"})
        self.verify()
        result = self.verify(key="b" * 40, token="different")
        self.assertEqual(result.json(), {"username": "two", "user_id": None, "display_name": "Second"})
        self.assertNotIn("cookie", self.calls[-1].headers)

    def test_unauthorized_or_bad_input_never_reaches_goc(self):
        self.check_error(self.verify(key="not-valid"), 401, "CLIENT_UNAUTHORIZED")
        for token in ("", "   ", [], 123, "try\nagain", "x" * 8193):
            self.check_error(self.verify(token=token), 400, "INVALID_REQUEST")
        headers = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"}
        for data in (b"bad", b'{"snc_token":"x","snc_token":"y"}', b'{"snc_token":"x","url":"bad"}'):
            self.check_error(self.client.post("/v1/auth/verify", content=data, headers=headers),
                             400, "INVALID_REQUEST")
        self.check_error(self.verify(token="x" * 20000), 413, "REQUEST_TOO_LARGE")
        self.assertFalse(self.calls)

    def test_upstream_failures(self):
        for status, body, expected, code in (
            (200, {"msgCode": 401}, 403, "GOC_TOKEN_INVALID"),
            (401, {}, 403, "GOC_TOKEN_INVALID"),
            (403, {}, 403, "GOC_TOKEN_INVALID"),
            (500, {}, 502, "GOC_UNAVAILABLE"),
            (200, [], 502, "GOC_BAD_RESPONSE"),
            (200, {"code": 200}, 502, "GOC_BAD_RESPONSE"),
            (200, success(username=" "), 502, "GOC_BAD_RESPONSE"),
            (200, success(userId=True), 502, "GOC_BAD_RESPONSE"),
            (200, {**success(), "code": 401}, 502, "GOC_BAD_RESPONSE"),
            (200, success(alias="x" * 300000), 502, "GOC_BAD_RESPONSE"),
        ):
            with self.subTest(status=status, code=code):
                self.reply = lambda _: httpx.Response(status, json=body)
                self.check_error(self.verify(), expected, code)

    def test_client_headers_and_limits(self):
        url = "/v1/auth/verify"
        auth = ("Authorization", "Bearer " + KEY)
        self.check_error(self.client.post(url, headers=[auth, auth]), 401, "CLIENT_UNAUTHORIZED")
        self.check_error(self.client.post(url, headers=[auth], content=b"x"), 415, "INVALID_CONTENT_TYPE")
        self.check_error(self.verify(token="用" * 2731), 400, "INVALID_REQUEST")
        self.assertFalse(self.calls)
        first = self.verify(token="x" * 8192)
        self.assertEqual(first.status_code, 200)
        self.assertNotEqual(first.headers["x-request-id"], self.verify().headers["x-request-id"])

    def test_connect_failure_and_untrusted_payloads(self):
        def offline(request):
            raise httpx.ConnectError("offline", request=request)

        self.reply = offline
        self.check_error(self.verify(), 502, "GOC_UNAVAILABLE")
        self.reply = lambda _: httpx.Response(429)
        self.check_error(self.verify(), 502, "GOC_UNAVAILABLE")
        for body in ({"msgCode": 200, "data": None}, {**success(), "code": 200.0},
                     {**success(), "msgCode": "200"}, success(userId=[]), success(username=1),
                     success(username="one", userName="two"), success(alias=False)):
            self.reply = lambda _: httpx.Response(200, json=body)
            self.check_error(self.verify(), 502, "GOC_BAD_RESPONSE")

    def test_redirect_and_slow_body(self):
        self.reply = lambda _: httpx.Response(302, headers={"Location": "http://elsewhere.test"})
        self.check_error(self.verify(), 502, "GOC_BAD_RESPONSE")
        self.assertEqual(len(self.calls), 1)

        class Slow(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"{"
                await asyncio.sleep(0.25)
                yield b"}"

        self.reply = lambda _: httpx.Response(200, stream=Slow())
        self.check_error(self.verify(client=self.make_client(GOC_VERIFY_TIMEOUT="0.05")), 504, "GOC_TIMEOUT")

    def test_error_and_log_redaction(self):
        def timeout(request):
            raise httpx.ReadTimeout("sensitive-user-token", request=request)

        with self.assertLogs(level="INFO") as captured:
            self.reply = timeout
            self.check_error(self.verify(token="sensitive-user-token"), 504, "GOC_TIMEOUT")
            self.reply = lambda _: httpx.Response(200, content=b"invalid sensitive-user-token")
            self.check_error(self.verify(token="sensitive-user-token"), 502, "GOC_BAD_RESPONSE")
            self.reply = lambda _: httpx.Response(200, json=success())
            self.assertEqual(self.verify(token="sensitive-user-token").status_code, 200)
        logs = "\n".join(captured.output)
        for secret in ("sensitive-user-token", KEY, "do-not-return"):
            self.assertNotIn(secret, logs)
