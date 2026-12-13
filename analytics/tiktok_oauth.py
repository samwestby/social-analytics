import hashlib
import json
import os
import secrets
import tempfile
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

API = "https://open.tiktokapis.com/v2"
AUTH = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = ("user.info.basic", "user.info.stats", "video.list")
DEFAULT_TOKEN_FILE = Path(__file__).resolve().parent.parent / "data/live/tiktok-oauth.json"


class TikTokError(Exception):
    pass


def app_credentials():
    return (os.getenv("TIKTOK_CLIENT_ID", "").strip(),
            os.getenv("TIKTOK_CLIENT_SECRET", "").strip())


def authorization_url(client_key, redirect_uri, state, verifier):
    return AUTH + "?" + urlencode({
        "client_key": client_key,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": ",".join(SCOPES),
        "state": state,
        "code_challenge": hashlib.sha256(verifier.encode("ascii")).hexdigest(),
        "code_challenge_method": "S256",
    })


def receive_code(client_key, redirect_uri, verifier):
    try:
        uri = urlsplit(redirect_uri)
        if (uri.scheme != "http" or uri.hostname not in ("localhost", "127.0.0.1")
                or not uri.port or not uri.path or uri.query or uri.fragment or uri.username is not None):
            raise ValueError
    except ValueError:
        raise TikTokError("Set TIKTOK_REDIRECT_URI to your registered HTTP loopback URL with a port and path.") from None
    state = secrets.token_urlsafe(32)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, *_args):
            pass

        def reply(self, status, message):
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(message.encode("utf-8"))

        def do_GET(self):
            target = urlsplit(self.path)
            if target.path != uri.path or self.headers.get("Host") != uri.netloc:
                return self.reply(404, "Callback route not found.")
            values = parse_qs(target.query, keep_blank_values=True)
            states = values.get("state", [])
            if len(states) != 1 or not secrets.compare_digest(states[0].encode(), state.encode()):
                return self.reply(400, "Invalid authorization state. Return to the TikTok authorization tab.")
            if values.get("error"):
                result["denied"] = True
                return self.reply(400, "Authorization was denied. Return to PowerShell.")
            codes = values.get("code", [])
            if len(codes) != 1 or not codes[0]:
                return self.reply(400, "Missing authorization code.")
            result["code"] = codes[0]
            return self.reply(200, "Authorization code received. Return to PowerShell to check the result.")

    try:
        server = HTTPServer(("127.0.0.1", uri.port), Callback)
    except OSError:
        raise TikTokError(f"Could not listen on port {uri.port}. Stop the dashboard and try again.") from None
    with server:
        url = authorization_url(client_key, redirect_uri, state, verifier)
        if not webbrowser.open(url):
            print("Open this one-time authorization link in your browser:")
            print(url)
        print("Waiting for TikTok approval in your browser...")
        deadline = time.monotonic() + 300
        server.timeout = 0.5
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "code" in result:
        return result["code"]
    if result.get("denied"):
        raise TikTokError("TikTok authorization was denied. Check the Sandbox target user and scopes.")
    raise TikTokError("TikTok authorization timed out. Run the command again.")


def exchange(client, grant, **fields):
    client_key, client_secret = app_credentials()
    try:
        result = client.post(API + "/oauth/token/", data={
            "client_key": client_key, "client_secret": client_secret, **fields,
        }, follow_redirects=False)
        payload = result.json()
        if not result.is_success or payload.get("error"):
            error = payload.get("error")
            if error in ("invalid_grant", "invalid_client", "invalid_request", "invalid_scope"):
                raise TikTokError(f"TikTok rejected the {grant} ({error}). Check Sandbox settings and reauthorize.")
            raise TikTokError(f"TikTok {grant} failed (HTTP {result.status_code}).")
        return payload
    except (httpx.RequestError, ValueError, AttributeError):
        raise TikTokError(f"TikTok {grant} could not be completed. Check your connection and retry.") from None


def save_tokens(path, payload, *, expected_account=None):
    try:
        now = int(time.time())
        state = {key: payload[key] for key in ("access_token", "refresh_token", "open_id", "scope")}
        if not all(isinstance(value, str) and value for value in state.values()):
            raise ValueError
        state.update(access_expires_at=now + int(payload["expires_in"]),
                     refresh_expires_at=now + int(payload["refresh_expires_in"]),
                     client_key=app_credentials()[0])
    except (KeyError, TypeError, ValueError):
        raise TikTokError("TikTok returned incomplete token credentials.") from None
    if expected_account and state["open_id"] != expected_account:
        raise TikTokError("TikTok returned a different account. Reauthorize the intended account.")
    missing = set(SCOPES) - set(state["scope"].split(","))
    if missing:
        raise TikTokError("TikTok did not grant these scopes: " + ", ".join(sorted(missing)))
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Use a private temporary file and atomically replace the previous credentials.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".tiktok-", delete=False) as handle:
            temp = Path(handle.name)
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    except OSError:
        raise TikTokError("Could not save TikTok credentials. Check local write permissions and reauthorize.") from None
    finally:
        if temp:
            temp.unlink(missing_ok=True)
    return state


def active_tokens(client, path, *, force=False):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["client_key"] != app_credentials()[0]:
            raise TikTokError("The TikTok client key changed. Run authorize-tiktok again.")
        if not force and state["access_expires_at"] > time.time() + 60:
            return state
        if state["refresh_expires_at"] <= time.time():
            raise TikTokError("TikTok authorization expired. Run authorize-tiktok again.")
        refresh = state["refresh_token"]
        account = state["open_id"]
    except (OSError, ValueError, KeyError, TypeError):
        raise TikTokError("TikTok credentials are missing or unreadable. Run authorize-tiktok.") from None
    # A refresh may rotate the token even if the request times out. Never retry it in place.
    payload = exchange(client, "token refresh", grant_type="refresh_token", refresh_token=refresh)
    return save_tokens(path, payload, expected_account=account)


def authorize(path=DEFAULT_TOKEN_FILE):
    client_key, client_secret = app_credentials()
    uri = os.getenv("TIKTOK_REDIRECT_URI", "").strip()
    if not client_key or not client_secret or not uri:
        raise TikTokError("Set TIKTOK_CLIENT_ID, TIKTOK_CLIENT_SECRET and TIKTOK_REDIRECT_URI in .env.")
    verifier = secrets.token_urlsafe(48)
    code = receive_code(client_key, uri, verifier)
    with httpx.Client(timeout=25) as client:
        payload = exchange(client, "authorization", grant_type="authorization_code",
                           code=code, redirect_uri=uri, code_verifier=verifier)
    save_tokens(path, payload)

