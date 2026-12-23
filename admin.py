"""Local administration only. Secrets are never accepted as command arguments."""

import argparse
import base64
import getpass
import hashlib
import os
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from channel import API, CONFIG, OAUTH_PATH, PROVIDER, read_oauth, save


def login():
    redirect = "http://localhost:60355/callback"
    if OAUTH_PATH.exists():
        client = read_oauth()["client_id"]
    else:
        r = httpx.post(
            API + "/oauth2/register",
            json={
                "client_name": "futu-service-mcp",
                "redirect_uris": [redirect],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
            follow_redirects=False,
            trust_env=False,
            timeout=20,
        )
        r.raise_for_status()
        client = r.json()["client_id"]
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    print(
        API
        + "/oauth2/authorize/confirm?"
        + urlencode(
            dict(
                client_id=client,
                redirect_uri=redirect,
                response_type="code",
                state=state,
                code_challenge=challenge,
                code_challenge_method="S256",
                scope="quote:read trade:read",
            )
        )
    )
    url = getpass.getpass(
        "Authorize read-only. Paste the complete localhost callback URL: "
    )
    qs = parse_qs(urlsplit(url).query)
    if url.split("?")[0] != redirect or qs.get("state") != [state]:
        raise SystemExit("Invalid callback")
    response = httpx.post(
        API + "/oauth2/token",
        data=dict(
            grant_type="authorization_code",
            client_id=client,
            redirect_uri=redirect,
            code_verifier=verifier,
            code=qs["code"][0],
        ),
        follow_redirects=False,
        trust_env=False,
        timeout=20,
    )
    response.raise_for_status()
    auth = response.json()
    if ":write" in auth.get("scope", ""):
        raise SystemExit("Write scope refused")
    save(
        OAUTH_PATH,
        dict(provider=PROVIDER, client_id=client, refresh_token=auth["refresh_token"]),
    )
    print(f"OAuth credentials saved for {PROVIDER}")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["login", "init", "rotate"])
    args = parser.parse_args()
    CONFIG.mkdir(parents=True, exist_ok=True)
    if args.action == "login":
        login()
    else:
        path = CONFIG / "gateway.env"
        if path.exists() and args.action == "init":
            raise SystemExit("Already initialized")
        temp = CONFIG / (".token-" + secrets.token_hex(8))
        temp.write_text("futu-service.token=" + secrets.token_urlsafe(48) + "\n")
        os.replace(temp, path)
        print("Gateway secret saved")
