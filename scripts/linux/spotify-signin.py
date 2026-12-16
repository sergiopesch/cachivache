#!/usr/bin/python3
"""One-time Spotify sign-in for Cachivache (#186): OAuth Authorization Code
with PKCE, no client secret.

    spotify-signin.py            sign in (opens the browser), save the token
    spotify-signin.py --status   say whether a sign-in is saved (no network)
    spotify-signin.py --sign-out remove the saved sign-in

The Client ID comes from the keyring (SPOTIFY_CLIENT_ID, saved with
"Cachivache keys") or the environment. The browser returns to
http://127.0.0.1:8796/callback, served by this script on loopback only for
two minutes and for one request. The refresh token goes straight into the
keyring as SPOTIFY_REFRESH_TOKEN (through secret.py, on stdin) and is never
printed, logged or written to a file. The access token is used once, to
read the account type (premium or free), and then dropped.

Standard library only, plus secret.py (/usr/bin/python3 has PyGObject).
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8796
REDIRECT = f"http://127.0.0.1:{PORT}/callback"
AUTHORIZE = "https://accounts.spotify.com/authorize"
TOKEN = "https://accounts.spotify.com/api/token"
ME = "https://api.spotify.com/v1/me"
# Playback control and state, plus user-read-private for the account type
# (premium or free) only. No email, library or playlists.
SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing user-read-private"
WAIT_S = 120
CLIENT_ID_CHARS = set("0123456789abcdefABCDEF")


def secret(op: str, name: str, value: str | None = None) -> tuple[int, str]:
    """Run secret.py; the value only ever goes over stdin."""
    py = os.environ.get("CACHIVACHE_SYSTEM_PYTHON", "/usr/bin/python3")
    done = subprocess.run(
        [py, "-I", os.path.join(HERE, "secret.py"), op, name],
        input=value,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done.returncode, done.stdout.strip()


def client_id() -> str | None:
    cid = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    if not cid and not os.environ.get("CACHIVACHE_NO_KEYRING"):
        rc, out = secret("lookup", "SPOTIFY_CLIENT_ID")
        cid = out if rc == 0 else ""
    if len(cid) != 32 or not set(cid) <= CLIENT_ID_CHARS:
        return None
    return cid


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(cid: str, challenge: str, state: str) -> str:
    return (
        AUTHORIZE
        + "?"
        + urllib.parse.urlencode(
            {
                "client_id": cid,
                "response_type": "code",
                "redirect_uri": REDIRECT,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
                "scope": SCOPES,
                "state": state,
            }
        )
    )


PAGE = """<!doctype html><meta charset="utf-8"><title>Cachivache</title>
<body style="font-family:sans-serif;margin:4em auto;max-width:32em">
<h1>{title}</h1><p>{text}</p><p>You can close this tab.</p></body>"""


def listen() -> http.server.HTTPServer:
    """The loopback listener, bound before the browser opens and kept until
    the sign-in ends, so a fast redirect can never miss it."""
    server = http.server.HTTPServer(("127.0.0.1", PORT), http.server.BaseHTTPRequestHandler)
    server.timeout = 0.5
    return server


def wait_for_code(server: http.server.HTTPServer, state: str, timeout: float = WAIT_S) -> tuple[str | None, str | None]:
    """Serve /callback on `server` until one answer or `timeout` seconds
    (monotonic, idle connections included). Returns (code, error)."""
    got: dict[str, str] = {}
    done = threading.Event()
    end = time.monotonic() + timeout  # absolute: the wait and the read share it

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 5  # an idle or slow connection cannot hold the sign-in open

        def log_message(self, *args):  # the URL carries the code: never log it
            pass

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path != "/callback":
                self.send_error(404)
                return
            q = dict(urllib.parse.parse_qsl(url.query))
            if time.monotonic() > end:
                ok, title, text = (
                    False,
                    "Sign-in timed out",
                    "This answer came after the two-minute limit. Start the sign-in again.",
                )
                got.setdefault("error", "timeout")
            elif not secrets.compare_digest(q.get("state", ""), state):
                ok, title, text = False, "Sign-in not accepted", "This answer was not for this sign-in."
                got.setdefault("error", "state_mismatch")
            elif "error" in q:
                ok, title, text = False, "Sign-in cancelled", "Spotify did not grant access."
                got.setdefault("error", q["error"][:60])
            elif q.get("code"):
                ok, title, text = (
                    True,
                    "Spotify answered",
                    "Cachivache is finishing the sign-in: a window will say when it is saved.",
                )
                got.setdefault("code", q["code"])
            else:
                ok, title, text = False, "Sign-in not accepted", "Spotify sent no code."
                got.setdefault("error", "no_code")
            body = PAGE.format(title=title, text=text).encode()
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            done.set()

    server.RequestHandlerClass = Handler
    while not done.is_set():
        left = end - time.monotonic()
        if left <= 0:
            break
        server.timeout = min(0.5, left)
        # A connection that sends nothing gives up when the budget does.
        Handler.timeout = max(0.05, min(5.0, left))
        server.handle_request()
    return got.get("code"), got.get("error") or (None if got.get("code") else "timeout")


def post_form(url: str, form: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(form).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def exchange(cid: str, code: str, verifier: str) -> dict:
    return post_form(
        TOKEN,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": cid,
            "code_verifier": verifier,
        },
    )


def account_type(access: str) -> str:
    req = urllib.request.Request(ME, headers={"Authorization": f"Bearer {access}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            product = json.load(r).get("product")
    except (urllib.error.URLError, ValueError):
        return "unknown"
    return product if product in ("premium", "free", "open") else "unknown"


def open_browser(url: str) -> bool:
    """The system gio first (another gio on PATH, e.g. Homebrew's, may not
    reach the desktop), then xdg-open. True once one of them says it opened."""
    for cmd in (["/usr/bin/gio", "open", url], ["gio", "open", url], ["xdg-open", url]):
        if not shutil.which(cmd[0]):
            continue
        try:
            done = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0:
            return True
    return False


def tell(text: str) -> None:
    """A window when there is a desktop, else the terminal. Never a token."""
    if (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("zenity"):
        if subprocess.run(
            ["zenity", "--info", "--title=Cachivache", f"--text={text}"], capture_output=True
        ).returncode in (0, 1):
            return
    print(text)


def sign_in() -> int:
    cid = client_id()
    if not cid:
        tell(
            "No Spotify Client ID saved yet. Open “Cachivache keys” and paste the Client ID from the Spotify dashboard first."
        )
        return 1
    verifier, challenge = pkce()
    state = secrets.token_urlsafe(24)
    url = authorize_url(cid, challenge, state)
    try:
        server = listen()  # before the browser: if the port is taken, fail now
    except OSError:
        tell(f"Port {PORT} is busy, so Spotify could not return here. Close the other sign-in window and try again.")
        return 1
    try:
        if not open_browser(url):
            # The address carries no secret (PKCE): showing it is safe.
            print("Open this address in your browser to sign in:\n" + url)
            tell("The browser did not open. Open this address in your browser, then press OK:\n\n" + url)
        code, error = wait_for_code(server, state)
    finally:
        server.server_close()
    if not code:
        why = {"timeout": "no answer from the browser within two minutes", "access_denied": "access was not granted"}
        tell(f"Spotify sign-in did not finish: {why.get(error, error)}. Nothing was saved.")
        return 1
    try:
        tokens = exchange(cid, code, verifier)
    except urllib.error.HTTPError as e:
        tell(f"Spotify refused the sign-in (HTTP {e.code}). Check the redirect URI is {REDIRECT} in the dashboard.")
        return 1
    except (urllib.error.URLError, ValueError, TimeoutError):
        tell("Could not reach Spotify to finish the sign-in. Nothing was saved.")
        return 1
    refresh = tokens.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        tell("Spotify sent no sign-in token. Nothing was saved.")
        return 1
    rc, _ = secret("store", "SPOTIFY_REFRESH_TOKEN", refresh)
    del refresh
    if rc != 0:
        tell("Signed in, but the keyring would not save it (is it unlocked?). Nothing was saved.")
        return 1
    product = account_type(tokens.get("access_token", ""))
    tokens.clear()
    note = {
        "premium": "Your account has Premium, so “play …” by name will work.",
        "free": "Your account is Spotify Free: playing a song by name needs Premium. Play, pause and next still work through the Spotify app.",
    }.get(product, "Could not read the account type.")
    tell(f"Spotify sign-in saved in your keyring. {note}\nQuit and reopen Cachivache to use it.")
    return 0


def main(argv: list[str]) -> int:
    if os.environ.get("CACHIVACHE_NO_KEYRING"):
        # Agents' isolated runs: no keyring call at all, for any operation.
        print("CACHIVACHE_NO_KEYRING is set: the Spotify sign-in touches the keyring, so it does nothing.")
        return 2
    if argv[1:] == ["--status"]:
        rc, _ = secret("has", "SPOTIFY_REFRESH_TOKEN")
        print("signed in" if rc == 0 else "not signed in" if rc == 1 else "could not check the keyring")
        return 0 if rc in (0, 1) else 3
    if argv[1:] == ["--sign-out"]:
        rc, _ = secret("clear", "SPOTIFY_REFRESH_TOKEN")
        print("signed out" if rc == 0 else "could not change the keyring")
        return rc
    if argv[1:]:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    return sign_in()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
