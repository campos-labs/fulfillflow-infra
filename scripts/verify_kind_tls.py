"""Verify the actual Keycloak form and callback using certificate-checked HTTPS."""

import argparse
import asyncio
import json
from html.parser import HTMLParser
from pathlib import Path
from uuid import UUID

import httpx
from fulfillflow.access.client import save_session, session_headers
from kind_tls import CALLBACK, CONTEXT, CORE, ISSUER, NAMESPACE, PROVIDER
from kind_tls_proxy import frontends
from verify_kind_v2 import check, verify


class LoginForm(HTMLParser):
    action = ""

    def handle_starttag(self, tag, attrs):
        if tag == "form" and dict(attrs).get("id") == "kc-form-login":
            self.action = dict(attrs)["action"]


def secure(response, name):
    cookie = next((c for c in response.cookies.jar if c.name == name), None)
    check(cookie and cookie.secure and cookie.has_nonstandard_attr("HttpOnly"), "Cookie flags")
    return cookie.value


def login(root, role, trust):
    password = json.loads((root / "credentials.json").read_text(encoding="utf8"))["users"][role]
    with httpx.Client(verify=trust, trust_env=False, timeout=20) as browser:
        first = browser.get(CORE + "/auth/login", headers={"X-Forwarded-Proto": "http"})
        check(first.status_code == 302, "Login initiation")
        secure(first, "fulfillflow_login")
        url = first.headers["location"]
        check(
            url.startswith(ISSUER + "/protocol/openid-connect/auth?")
            and httpx.URL(url).params["redirect_uri"] == CALLBACK,
            "Issuer or callback",
        )
        form = LoginForm()
        form.feed(browser.get(url).text)
        check(
            form.action.startswith(ISSUER + "/login-actions/authenticate?"), "Unexpected login form"
        )
        auth = browser.post(
            form.action, data={"username": role, "password": password}, headers={"Origin": PROVIDER}
        )
        check(
            auth.status_code in (302, 303) and auth.headers["location"].startswith(CALLBACK + "?"),
            "Keycloak rejected login",
        )
        callback = browser.get(auth.headers["location"])
        check(callback.status_code == 303, "Callback rejected")
        cookie = secure(callback, "fulfillflow_session")
        session = browser.get(CORE + "/auth/session")
        check(session.status_code == 200, "No session")
        save_session(
            root / ("https-" + role + ".json"),
            CORE,
            {
                "cookies": [{"name": "fulfillflow_session", "value": cookie}],
                "session": session.json(),
            },
        )
        print(role, "HTTPS login, callback 303, Secure and HttpOnly")


def run(args, trust):
    def client(role):
        return httpx.Client(
            base_url=CORE + "/api/v1/",
            headers=session_headers(args.identity / ("https-" + role + ".json"), CORE),
            verify=trust,
            trust_env=False,
            timeout=20,
        )

    if args.phase in ("write", "login"):
        for role in ("operator", "viewer"):
            login(args.identity, role, trust)
    with client("viewer") as viewer, client("operator") as operator:
        if args.phase == "write":
            csrf = operator.headers.pop("X-CSRF-Token")
            response = operator.post(CORE + "/auth/logout")
            check(response.status_code == 403, "Expected rejection without CSRF")
            operator.headers["X-CSRF-Token"] = csrf
        verify(operator, viewer, args.shipment, args.phase != "write", profile="tls")
        if args.phase != "write":
            for user in (operator, viewer):
                check(user.get(CORE + "/auth/session").status_code == 200, "Session not preserved")
                check(user.post(CORE + "/auth/logout").status_code == 200, "Logout rejected")
                check(
                    user.get(CORE + "/auth/session").status_code == 401,
                    "Invalidated session still works",
                )
            print("Both sessions valid before logout and 401 after logout")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", type=Path, required=True)
    parser.add_argument("--kubectl", required=True)
    parser.add_argument("--shipment", type=UUID, required=True)
    parser.add_argument("phase", choices=("write", "resume", "login"))
    args = parser.parse_args()
    if args.identity.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("Keep sessions outside repository")
    async with frontends([args.kubectl, "--context", CONTEXT, "-n", NAMESPACE]) as trust:
        await asyncio.to_thread(run, args, trust)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except httpx.HTTPError as exc:
        raise SystemExit("HTTPS verification failed: " + type(exc).__name__) from None
