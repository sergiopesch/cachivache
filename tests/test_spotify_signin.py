"""The Spotify sign-in helper (scripts/linux/spotify-signin.py), offline:
no browser, no keyring, no network."""

import base64
import hashlib
import importlib.util
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / "scripts" / "linux" / "spotify-signin.py"


@pytest.fixture
def signin():
    spec = importlib.util.spec_from_file_location("spotify_signin", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pkce_challenge_is_the_s256_of_the_verifier(signin):
    verifier, challenge = signin.pkce()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


def test_the_authorize_url_asks_for_playback_and_account_type_only(signin):
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(signin.authorize_url("a" * 32, "ch", "st")).query))
    assert q["redirect_uri"] == "http://127.0.0.1:8796/callback"
    assert q["code_challenge_method"] == "S256" and q["response_type"] == "code" and q["state"] == "st"
    assert set(q["scope"].split()) == {
        "user-read-playback-state",
        "user-modify-playback-state",
        "user-read-currently-playing",
        "user-read-private",
    }
    assert "client_secret" not in q


def test_only_a_32_hex_client_id_is_used(signin, monkeypatch):
    monkeypatch.setenv("CACHIVACHE_NO_KEYRING", "1")
    for bad in ("", "abc", "g" * 32, "a" * 33):
        monkeypatch.setenv("SPOTIFY_CLIENT_ID", bad)
        assert signin.client_id() is None
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "0123456789abcdef" * 2)
    assert signin.client_id() == "0123456789abcdef" * 2


def _callback(signin, query, state="good", port=None):
    result = {}
    port = port or signin.PORT
    server = signin.listen()

    def serve():
        try:
            result.update(zip(("code", "error"), signin.wait_for_code(server, state, 5)))
        finally:
            server.server_close()

    t = threading.Thread(target=serve)
    t.start()
    for _ in range(100):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?{query}", timeout=2) as r:
                status = r.status
            break
        except urllib.error.HTTPError as e:
            status = e.code
            break
        except urllib.error.URLError:
            time.sleep(0.02)
    t.join(10)
    return status, result


def test_the_callback_returns_the_code_only_with_the_right_state(signin, monkeypatch):
    monkeypatch.setattr(signin, "PORT", 18796)
    status, got = _callback(signin, "code=abc&state=good", port=18796)
    assert status == 200 and got == {"code": "abc", "error": None}
    status, got = _callback(signin, "code=abc&state=forged", port=18796)
    assert status == 400 and got == {"code": None, "error": "state_mismatch"}
    status, got = _callback(signin, "error=access_denied&state=good", port=18796)
    assert status == 400 and got == {"code": None, "error": "access_denied"}


def test_the_callback_listens_on_loopback_only(signin):
    src = PATH.read_text()
    assert 'HTTPServer(("127.0.0.1", PORT)' in src and "0.0.0.0" not in src


def test_with_no_keyring_nothing_touches_the_keyring(signin, monkeypatch, capsys):
    monkeypatch.setenv("CACHIVACHE_NO_KEYRING", "1")
    calls = []
    monkeypatch.setattr(signin, "secret", lambda *a, **k: calls.append(a) or (0, ""))
    for args in ([], ["--status"], ["--sign-out"]):
        assert signin.main(["spotify-signin.py", *args]) == 2
    assert calls == []
    assert "does nothing" in capsys.readouterr().out


def test_a_redirect_that_arrives_before_waiting_starts_is_not_lost(signin, monkeypatch):
    monkeypatch.setattr(signin, "PORT", 18797)
    server = signin.listen()  # bound, as sign_in does before opening the browser
    try:
        # The browser answers at once, before wait_for_code runs.
        reply = {}

        def browser():
            try:
                with urllib.request.urlopen("http://127.0.0.1:18797/callback?code=fast&state=s", timeout=5) as r:
                    reply["status"] = r.status
            except urllib.error.HTTPError as e:
                reply["status"] = e.code

        t = threading.Thread(target=browser)
        t.start()
        time.sleep(0.2)
        assert signin.wait_for_code(server, "s", 5) == ("fast", None)
        t.join(5)
        assert reply["status"] == 200
    finally:
        server.server_close()


def test_an_idle_connection_cannot_hold_the_wait_past_its_limit(signin, monkeypatch):
    import socket

    monkeypatch.setattr(signin, "PORT", 18798)
    server = signin.listen()
    idle = socket.create_connection(("127.0.0.1", 18798))  # connects, sends nothing
    try:
        start = time.monotonic()
        assert signin.wait_for_code(server, "s", 1.0) == (None, "timeout")
        assert time.monotonic() - start < 1.6  # the idle connection gets only what is left
    finally:
        idle.close()
        server.server_close()


def test_a_reply_that_completes_after_the_deadline_is_refused(signin, monkeypatch):
    import socket

    monkeypatch.setattr(signin, "PORT", 18799)
    server = signin.listen()
    result = {}
    t = threading.Thread(target=lambda: result.update(r=signin.wait_for_code(server, "s", 0.45)))
    t.start()
    try:
        time.sleep(0.3)
        conn = socket.create_connection(("127.0.0.1", 18799))  # connects in time...
        time.sleep(0.3)  # ...but finishes the request after the 0.45 s limit
        conn.sendall(b"GET /callback?code=late&state=s HTTP/1.0\r\n\r\n")
        reply = conn.recv(200)
        conn.close()
        t.join(5)
    finally:
        server.server_close()
    assert result["r"] == (None, "timeout")
    assert b" 400 " in reply.split(b"\r\n")[0] + b" "
