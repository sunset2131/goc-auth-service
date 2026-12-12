"""Run from the checkout on a Linux Docker host with Python 3 and Compose."""
import json
import os
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]


def main():
    key = secrets.token_hex(32)
    project = "goc-check-" + secrets.token_hex(5)
    env = {**os.environ, "GOC_MOCK_CLIENT_KEY": key, "MOCK_PORT": "0",
           "MOCK_APP_URL": "http://127.0.0.1:18080/smc/?isAddShsncToken=true"}

    def compose(*args, capture=False, override=None):
        files = ["-f", "compose.mock.yaml"]
        if override:
            files.extend(["-f", override])
        return subprocess.run(
            ["docker", "compose", "-p", project, *files, *args],
            cwd=ROOT, env=env, text=True, check=True, stdout=subprocess.PIPE if capture else None,
        ).stdout

    def check_logs(expected):
        logs = compose("logs", "--no-color", capture=True).lower()
        if not re.search(r"id=[0-9a-f]{32} status=" + expected, logs):
            raise AssertionError("expected auth log entry missing")
        if any(s in logs for s in (key, "mock+/", "mock%2b%2f", "mock-only-cookie", "mock-certification",
                                   "wrong-service-credential", "mock-disconnected")):
            raise AssertionError("mock credentials found in container logs")

    try:
        services = json.loads(compose("--profile", "test", "config", "--format", "json", capture=True))["services"]
        if any(services[name].get("ports") for name in ("auth", "checks")):
            raise AssertionError("internal services must not publish ports")
        compose("up", "--build", "-d", "--wait", "--wait-timeout", "60", "mock-goc", "auth")
        endpoint = compose("port", "mock-goc", "8000", capture=True).strip()
        if not endpoint.startswith("127.0.0.1:"):
            raise AssertionError("the mock portal must listen on loopback")
        with build_opener(ProxyHandler({})).open("http://" + endpoint + "/", timeout=4) as menu:
            if menu.status != 200 or b"/launch/alice" not in menu.read():
                raise AssertionError("portal unavailable")
        print("PASS loopback portal", flush=True)
        checks = ("run", "--rm", "--no-deps", "checks", "python", "/checks.py")
        compose(*checks)
        check_logs("504 code=goc_timeout")
        # Auth has no external network. Exercise refusal and failed name resolution separately.
        for endpoint, case in (("127.0.0.1:9", "refused"), ("missing-goc.invalid.:8000", "dns")):
            with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as override:
                override.write("services:\n  auth:\n    environment:\n"
                               f"      GOC_VERIFY_URL: http://{endpoint}/user/passport/findUserByToken\n")
                override.flush()
                compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", "30", "auth", override=override.name)
                compose(*checks, case, override=override.name)
            check_logs("502 code=goc_unavailable")
        compose("up", "-d", "--no-deps", "--wait", "--wait-timeout", "30", "auth")
        compose(*checks)
        check_logs("200 code=ok")
        print("PASS recovery", flush=True)
        print("PASS log redaction", flush=True)
    finally:
        compose("down", "--rmi", "local", "--remove-orphans", "--timeout", "3")


if __name__ == "__main__":
    main()
