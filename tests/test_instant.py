"""Instant commands: matched before any model call, run through the safety
gate and the session's mode. No TCP, no model, no key, no real input."""

import asyncio
import json
import socket
import statistics
import sys
import time
from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from PIL import Image

from freefall import instant, instant_linux
from freefall.commands import Command, Rejected, parse_line
from freefall.config import Config
from freefall.safety.gate import SafetyGate
from freefall.server import Hub
from freefall.server.session import HEADER
from ws_test_server import socket_dir, ws_connection


# ------------------------------------------------------------------ grammar
@pytest.mark.parametrize(
    "text, kind, extra",
    [
        ("scroll down", "scroll", dict(dy=360)),
        ("Scroll up 5", "scroll", dict(dy=-600)),
        ("scroll down by 2 notches", "scroll", dict(dy=240)),
        ("scroll down a bit", "scroll", dict(dy=120)),
        ("scroll up a lot", "scroll", dict(dy=-960)),
        ("please scroll down.", "scroll", dict(dy=360)),
        ("Scroll down a full page", "scroll", dict(pages=1.0, dy=0)),
        ("scroll down a page", "scroll", dict(pages=1.0)),
        ("scroll up one whole screen", "scroll", dict(pages=-1.0)),
        ("scroll down 2 pages", "scroll", dict(pages=2.0)),
        ("scroll down three pages", "scroll", dict(pages=3.0)),
        ("scroll up half a page", "scroll", dict(pages=-0.5)),
        ("page down", "scroll", dict(pages=1.0)),
        ("Page up.", "scroll", dict(pages=-1.0)),
        ("Another page, please", "scroll", dict(pages=1.0)),
        ("one more page", "scroll", dict(pages=1.0)),
        ("next tab", "press", dict(keys=("control", "tab"))),
        ("go to the previous tab", "press", dict(keys=("control", "shift", "tab"))),
        ("zoom in", "press", dict(keys=("cmd", "="))),
        ("zoom out", "press", dict(keys=("cmd", "-"))),
        ("press cmd+t", "press", dict(keys=("cmd", "t"))),
        ("press command shift t", "press", dict(keys=("cmd", "shift", "t"))),
        ("press return", "press", dict(keys=("return",))),
        ("click", "click", dict(count=1, button="left")),
        ("double click", "click", dict(count=2)),
        ("right-click here", "click", dict(button="right")),
        ("type hello world", "type", dict(text="hello world")),
        ('type "see you at 5, ok"', "type", dict(text="see you at 5, ok")),
        ("open Safari", "open", dict(text="Safari")),
        ("Okay, please open the calculator.", "open", dict(text="calculator")),
        ("ok open Firefox", "open", dict(text="Firefox")),
        ("Hey Cachivache, open Brave", "open", dict(text="Brave")),
        ("open the Downloads folder", "open", dict(text="Downloads")),
        ("open System Settings", "open", dict(text="System Settings")),
        ("open ~/Projects", "open", dict(text="~/Projects")),
    ],
)
def test_grammar_matches(text, kind, extra):
    m = instant.match(text, platform="macos")  # cmd zoom; ctrl off macOS (test_platform.py)
    assert m is not None and m.kind == kind
    for k, v in extra.items():
        assert getattr(m, k) == v


@pytest.mark.parametrize(
    "text",
    [
        "find the cheapest flight to Lisbon",
        "open settings and turn on dark mode",
        "open a new tab",
        "open the file in Preview",
        "type a reply to Anna",
        "type thanks, see you then",
        "press the blue button",
        "scroll down and click buy",
        "scroll down 500",
        "click the Send button",
        "again",  # no scroll yet
        "a little more",
        "",
        "   ",
        "type",
        "open",
    ],
)
def test_everything_else_goes_to_the_model(text):
    assert instant.match(text) is None


def test_again_and_a_little_more_only_within_15_s_of_a_scroll():
    last = (100.0, 0, 360)
    again = instant.match("again", last_scroll=last, now=114.9)
    assert again.kind == "repeat" and again.scale == 1.0
    more = instant.match("a little more", last_scroll=last, now=101)
    assert more.kind == "repeat" and more.scale == 0.5
    assert instant.plan(more, 200, 100) == ["scroll 100 50 0 180"]
    assert instant.plan(again, 200, 100) == ["scroll 100 50 0 360"]
    assert instant.match("again", last_scroll=last, now=115.1) is None
    assert instant.match("keep going", last_scroll=(0, 0, -120), now=3).dy == -120
    # Half of a one-line scroll is still one line, same direction.
    assert instant.plan(instant.match("a bit more", last_scroll=(0, 0, -40), now=1), 10, 10) == ["scroll 5 5 0 -40"]


def test_a_page_is_most_of_the_frame_height_and_another_page_repeats_it():
    """Demo parity: "Scroll down a full page" then "Another page, please" run
    with no model call, so they fit a 3 to 4 second budget."""
    page = instant.match("Scroll down a full page")
    assert instant.plan(page, 1280, 800) == ["scroll 640 400 0 680"]  # 85% of 800
    assert instant.plan(instant.match("scroll up 2 pages"), 1280, 800) == ["scroll 640 400 0 -1360"]
    assert instant.plan(instant.match("scroll down half a page"), 1280, 800, (10, 20)) == ["scroll 10 20 0 340"]
    # Within 15 s of a scroll, "another page" repeats that scroll, direction included.
    up = instant.match("Another page, please", last_scroll=(100.0, 0, -680), now=105.0)
    assert up.kind == "repeat" and instant.plan(up, 1280, 800) == ["scroll 640 400 0 -680"]
    # Later than that, or with no scroll before, it is one page down.
    late = instant.match("another page", last_scroll=(100.0, 0, -680), now=130.0)
    assert late.kind == "scroll" and late.pages == 1.0
    assert instant.match("another one", last_scroll=(100.0, 0, 680), now=101.0).kind == "repeat"
    # Not page scrolls: these still go to the model.
    for text in (
        "another",
        "another one",
        "scroll down 40 pages",
        "scroll down a page and click the link",
        "go to the next page of results",
        "another tab",
    ):
        assert instant.match(text) is None, text


def test_plan_lines_parse_and_pass_through_the_gate():
    lines = []
    for text in ["scroll down", "next tab", "zoom in", "press cmd+t", "type hi", "open Safari"]:
        lines += instant.plan(instant.match(text, platform="macos"), 640, 400)
    assert lines == [
        "scroll 320 200 0 360",
        "press control+tab",
        "press cmd+=",
        "press cmd+t",
        'type "hi"',
        'open "Safari"',
    ]
    for line in lines:
        assert isinstance(parse_line(line, width=640, height=400), Command)
    # The click needs the pointer; outside the frame it is refused.
    click = instant.match("click")
    assert instant.plan(click, 640, 400, (10, 20)) == ["click 10 20"]
    assert instant.plan(instant.match("right click"), 640, 400, (10, 20)) == ["click 10 20 right"]
    assert instant.plan(instant.match("double click"), 640, 400, (10, 20)) == ["double 10 20"]
    with pytest.raises(instant.InstantError):
        instant.plan(click, 640, 400, None)
    with pytest.raises(instant.InstantError):
        instant.plan(click, 640, 400, (700, 20))
    # Scrolls land at the pointer when it is over the frame.
    assert instant.plan(instant.match("scroll up"), 640, 400, (5, 6)) == ["scroll 5 6 0 -360"]


def test_open_is_a_gated_command():
    cmd = parse_line('open "Safari"')
    assert isinstance(cmd, Command) and cmd.verb == "open" and cmd.args["text"] == "Safari"
    assert isinstance(parse_line('open ""'), Rejected)
    assert SafetyGate().needs_risk_check(cmd)
    # Scrolls and the tab and zoom combos are navigation: no risk call.
    for text in ["scroll down", "next tab", "previous tab", "zoom in", "zoom out"]:
        line = instant.plan(instant.match(text), 640, 400)[0]
        assert not SafetyGate().needs_risk_check(parse_line(line, width=640, height=400)), line
    # Dangerous text typed instantly is still denied by the gate's rules.
    deny = asyncio.run(SafetyGate().check(parse_line(instant.plan(instant.match('type "sudo rm -rf /"'), 10, 10)[0])))
    assert deny.action == "deny"


@pytest.mark.parametrize("name", ["Spotify", "Firefox", "Google Chrome", "Chromium", "Thunderbird", "VLC"])
@pytest.mark.parametrize("prefix", ["Abre", "Por favor, abre", "POR FAVOR ABRE"])
def test_spanish_app_launch_uses_an_app_only_open_on_linux(name, prefix):
    text = f"{prefix} {name}."
    assert instant.match(text, platform="linux") is None  # older client
    intent = instant.match(text, platform="linux", supports_app_only=True)
    assert intent == instant.Intent("open", text=name, app_only=True)
    assert instant.plan(intent, 640, 400) == [f'open "{name}"']
    assert instant.match(text, platform="linux", supports_app_only=True, private_target=name.lower()) == intent
    assert instant.match(text, platform="linux", supports_app_only=True, private_target="Other") is None
    assert instant.match(text, platform="linux", supports_app_only=True, guide=True) is None
    for platform in ("macos", "windows"):
        assert instant.match(text, platform=platform, supports_app_only=True) is None


@pytest.mark.parametrize(
    "text,name",
    [
        ("Abre Brave.", "Brave"),
        ("Por favor, abre Brave", "Brave"),
        ("POR FAVOR ABRE BRAVE", "BRAVE"),
        ("abre Brave (brave_brave.desktop)", "Brave (brave_brave.desktop)"),
    ],
)
def test_spanish_brave_requires_wrapped_snap_support(text, name):
    opts = dict(platform="linux", supports_app_only=True, supports_desktop_id=True)
    assert instant.match(text, **opts) is None
    opts["supports_brave_snap"] = True
    assert instant.match(text, **opts) == instant.Intent("open", text=name, app_only=True, remember_outcome=True)
    assert instant.match(text, **opts, private_target="Brave") is None
    assert instant.match(text, **opts, guide=True) is None
    assert instant.match(text, platform="linux", supports_brave_snap=True) is None


@pytest.mark.parametrize("desktop_id", ["brave-browser", "com.brave.Browser", "brave_helper", "Brave_Brave"])
def test_unprobed_brave_desktop_id_stays_with_planner(desktop_id):
    text = f"Abre Brave ({desktop_id}.desktop)"
    assert (
        instant.match(
            text, platform="linux", supports_app_only=True, supports_desktop_id=True, supports_brave_snap=True
        )
        is None
    )


def test_exact_spanish_app_choice_is_full_screen_and_app_only():
    text = "abre Firefox (org.mozilla.firefox.desktop)"
    assert instant.match(text, platform="linux", supports_app_only=True) is None
    opts = dict(platform="linux", supports_app_only=True, supports_desktop_id=True)
    assert instant.match(text, **opts) == instant.Intent(
        "open", text="Firefox (org.mozilla.firefox.desktop)", app_only=True
    )
    assert instant.match(text, **opts, private_target="Firefox (org.mozilla.firefox.desktop)") is None
    assert instant.match(text, **opts, guide=True) is None
    assert instant.match(text, platform="linux") is None


@pytest.mark.parametrize(
    "text",
    [
        "abre",
        "abre eso",
        "abre una pestaña",
        "abre Documentos",
        "abre Brave Search",
        "abre Brave en privado",
        "abre Brave y busca el tiempo",
        "por favor, abre Documentos",
        "por favor, abre Spotify y reproduce música",
        "por favor, abre Firefox en privado",
        "por favor, abre Firefox?",
        "por favor, no abras Spotify",
        "por favor, abre Spotify.desktop",
        "por favor, por favor, abre Spotify",
        "abre Firefox por favor",
        "abre Por Favor",
        "por favor, open Spotify",
        "abre ~/Firefox",
        "abre Firefox.desktop",
        "abre Firefox (../outside.desktop)",
        "abre Firefox (fake.desktop) y escribe",
        "abre Documentos (files.desktop)",
        "abre Firefox en privado",
        "abre Spotify y reproduce música",
        "abre Firefox, luego Spotify",
        "abre Firefox\nmejor no",
        "no abras Spotify",
        "¿abre Firefox?",
        "abre Firefox?",
        "abre la puerta",
    ],
)
def test_other_spanish_open_requests_stay_with_the_planner(text):
    assert instant.match(text, platform="linux", supports_app_only=True, supports_desktop_id=True) is None


def test_pointer_maps_through_region_or_display():
    class F:
        width, height = 128, 96
        meta = {"display": 7}

    displays = {7: {"id": 7, "width_pt": 64, "height_pt": 48, "scale": 2, "origin": [100, 50]}}
    assert instant.pointer_in_frame(110, 60, F, displays) == (20, 20)
    assert instant.pointer_in_frame(99, 60, F, displays) is None
    assert instant.pointer_in_frame(110, 60, F, {}) is None
    F.meta = {"display": 7, "region": [0, 0, 256, 192]}
    assert instant.pointer_in_frame(128, 96, F, displays) == (64, 48)
    assert instant.pointer_in_frame(float("nan"), 1, F, displays) is None


# ------------------------------------------------------------- session wire
def frame(seq=17):
    buf = BytesIO()
    Image.new("RGB", (128, 96), "white").save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data


class NoNetwork:
    """Fails and counts any attempt to reach the network (unix sockets pass).

    On Windows only, a connection to a socket this process listens on passes
    too: it never leaves the process, asyncio builds its self-pipe that way
    there, and the test server listens on loopback TCP (ws_test_server).
    The Windows proactor connects with ConnectEx, not socket.connect, so there
    an asyncio connection to an IP literal is not seen by this guard."""

    def __init__(self, monkeypatch):
        self.calls = []
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_listen = socket.socket.listen
        listening = set()
        me = self

        def listen(sock, *args):
            result = real_listen(sock, *args)
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                listening.add(sock.getsockname()[:2])
            return result

        def leaves_process(sock, address):
            return sock.family in (socket.AF_INET, socket.AF_INET6) and tuple(address[:2]) not in listening

        def connect(sock, address):
            if leaves_process(sock, address):
                me.calls.append(("connect", address))
                raise AssertionError(f"network call to {address}")
            return real_connect(sock, address)

        def connect_ex(sock, address):
            if leaves_process(sock, address):
                me.calls.append(("connect_ex", address))
                raise AssertionError(f"network call to {address}")
            return real_connect_ex(sock, address)

        def getaddrinfo(*args, **kwargs):
            me.calls.append(("getaddrinfo", args[:2]))
            raise AssertionError("DNS lookup")

        def no_model(*args, **kwargs):
            me.calls.append(("model", args[:1]))
            raise AssertionError("a model was built")

        if sys.platform == "win32":
            monkeypatch.setattr(socket.socket, "listen", listen)
        monkeypatch.setattr(socket.socket, "connect", connect)
        monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr("freefall.server.session.get_provider", no_model)


@asynccontextmanager
async def client(mode="dry-run", **cfg):
    # A real provider and decider spec with no key set: instant commands must
    # not need either.
    config = Config(**{"provider": "openai:gpt-6-luna", "decider": "openai:gpt-6-luna", "stt": "fake:search", **cfg})
    hub = Hub(config)
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
                drive_consent=True,
                displays=[dict(id=7, width_pt=64, height_pt=48, scale=2, origin=[100, 50])],
            )
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def ack(ws, c, ok=True, error=None):
    r = dict(cmd_id=c["cmd_id"], at=1, ok=ok)
    if error:
        r["error"] = error
    await send(ws, "computer.command.results", results=[r])


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_no_network_passes_only_this_process_listeners_and_only_on_windows(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    net = NoNetwork(monkeypatch)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        own = server.getsockname()
        blocked = [("127.0.0.1", 9), ("127.0.0.2", own[1])]  # a local model server; same port, other host
        if platform == "win32":
            with socket.socket() as inside:
                inside.connect(own)
        else:
            blocked.insert(0, own)  # macOS and Linux stay as strict as before
        for address in blocked:
            with socket.socket() as outside, pytest.raises(AssertionError, match="network call"):
                outside.connect(address)
    assert net.calls == [("connect", a) for a in blocked]


def test_done_check_scroll_down_text_to_posted_event_under_50_ms_no_network(monkeypatch):
    """Done check: typed "scroll down" -> `computer.commands` posted to the
    client and acknowledged, under 50 ms, with zero network calls."""
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    net = NoNetwork(monkeypatch)
    to_command, to_ack = [], []

    async def run():
        async with client("dry-run") as (ws, s):
            for _ in range(7):
                t0 = time.perf_counter()
                await send(ws, "input.text.append", text="scroll down")
                c = (await until(ws, "computer.commands"))["cmds"][0]
                to_command.append((time.perf_counter() - t0) * 1000)
                assert c["line"] == "scroll 64 48 0 360" and c["mode"] == "dry-run"
                await ack(ws, c)
                report = await until(ws, "clock.report", cmd_id=c["cmd_id"])
                to_ack.append((time.perf_counter() - t0) * 1000)
                assert report["inf"] is not None
                await until(ws, "computer.label.updated", label="Listening")
                await asyncio.wait_for(s.job, 1)

    asyncio.run(run())
    print(
        f"\ninstant scroll: text->posted median {statistics.median(to_command):.1f} ms "
        f"(max {max(to_command):.1f}), text->acknowledged median {statistics.median(to_ack):.1f} ms "
        f"(max {max(to_ack):.1f}), network calls {len(net.calls)}"
    )
    assert net.calls == []
    assert statistics.median(to_command) < 50
    assert statistics.median(to_ack) < 50


def test_instant_runs_through_gate_and_mode(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "input.text.append", text="next tab")
            safety = await until(ws, "computer.safety.finished")
            assert safety["outcome"] == "allow"  # control+tab is a safe navigation combo
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press control+tab" and c["mode"] == "background"
            await ack(ws, c)
            done = await until(ws, "task.updated", state="done")
            assert done["title"] == "next tab"
            await asyncio.wait_for(s.job, 1)

            # The gate's rules apply: dangerous text is denied, nothing is sent.
            await send(ws, "input.text.append", text='type "sudo rm -rf ~"')
            assert (await until(ws, "computer.safety.finished"))["outcome"] == "block"
            err = await until(ws, "error", code="instant")
            assert "did not run" in err["message"]
            await asyncio.wait_for(s.job, 1)
            assert not any(v == "type" for _, v, _ in s.acted)

    asyncio.run(run())


def test_again_repeats_the_last_scroll_and_click_uses_the_pointer(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("drive") as (ws, s):
            await send(ws, "input.text.append", text="scroll down 2", pointer=dict(x=110, y=60))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "scroll 20 20 0 240" and c["mode"] == "drive"
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            # No pointer with this request (typed): the frame centre.
            await send(ws, "input.text.append", text="a little more")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "scroll 64 48 0 120"
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            # A typed "click" has no pointer: nothing is clicked.
            await send(ws, "input.text.append", text="click")
            assert "pointer" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(s.job, 1)
            await send(ws, "input.text.append", text="click", pointer=dict(x=110, y=60))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 20 20" and c["target"] == dict(x=20, y=20, display=7)
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            # Outside the frame: no click, a plain-words error.
            await send(ws, "input.text.append", text="click", pointer=dict(x=10, y=10))
            assert "pointer" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(s.job, 1)
            # A client refusal ends the instant task with its reason.
            await send(ws, "input.text.append", text="open Nonexistent App")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'open "Nonexistent"'
            await ack(ws, c, ok=False, error="open_not_found")
            assert "no app or folder" in (await until(ws, "error", code="instant"))["message"]

    asyncio.run(run())


def test_spoken_click_lands_at_the_pointer_from_push_to_talk(monkeypatch):
    """Voice: synthesized PCM and a fake recognizer, never the microphone."""
    NoNetwork(monkeypatch)

    async def run():
        async with client("dry-run", stt="fake:click") as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 1200)  # a square wave, not silence
            await send(ws, "input.audio.end", pointer=dict(x=132, y=74))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 64 48" and c["mode"] == "dry-run"
            await ack(ws, c)
            await until(ws, "task.updated", title="click", state="done")

    asyncio.run(run())


def test_unmatched_text_still_goes_to_the_model(monkeypatch):
    built = []

    class Planner:
        name = "fake:test"
        timing = None

        async def stream(self, *a, **kw):
            yield 'done "ok"\n'

    def provider(*args, **kwargs):
        built.append(args[0])
        return Planner()

    monkeypatch.setattr("freefall.server.session.get_provider", provider)

    async def run():
        async with client("dry-run", decider="fake") as (ws, s):
            await send(ws, "input.text.append", text="find the cheapest flight")
            await until(ws, "computer.label.updated", label="Thinking")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])  # the model's done line
            await asyncio.wait_for(s.job, 3)
            # "again" with no scroll in the last 15 s is not instant either.
            await send(ws, "input.text.append", text="again")
            await until(ws, "computer.label.updated", label="Thinking")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await asyncio.wait_for(s.job, 3)

    asyncio.run(run())
    assert built == ["openai:gpt-6-luna", "openai:gpt-6-luna"]


@pytest.mark.parametrize(
    "text,line",
    [
        ("set volume to 30", "volume 30"),
        ("volume 0 per cent", "volume 0"),
        ("Please set the volume to forty-two per cent.", "volume 42"),
        ("volume one hundred PER  CENT", "volume 100"),
        ("volume 45 percent", "volume 45"),
        ("set volume to zero percent", "volume 0"),
        ("Please set the volume to thirteen percent.", "volume 13"),
        ("volume thirty percent", "volume 30"),
        ("volume forty-two percent", "volume 42"),
        ("set the volume to ninety nine percent", "volume 99"),
        ("volume one hundred percent", "volume 100"),
        ("set the volume to 100%", "volume 100"),
        ("volume 0", "volume 0"),
        ("volumen al 0%", "volume 0"),
        ("Pon el volumen a un 30%", "volume 30"),
        ("Establece el volumen al 30%", "volume 30"),
        ("Ajusta el volumen a un treinta por ciento, por favor.", "volume 30"),
        ("Por favor, establece el volumen a un 0 %.", "volume 0"),
        ("establece el volumen al cien por ciento", "volume 100"),
        ("Pon el volumen al 30 %.", "volume 30"),
        ("ajusta el volumen al 100 por ciento", "volume 100"),
        ("pon el volumen al uno por ciento", "volume 1"),
        ("volumen al dieciséis por ciento", "volume 16"),
        ("pon el volumen al veintiún por ciento", "volume 21"),
        ("ajusta el volumen al veintidós por ciento", "volume 22"),
        ("Pon el volumen al treinta y cinco por ciento.", "volume 35"),
        ("volumen al noventa y un por ciento", "volume 91"),
        ("volumen al cien por ciento", "volume 100"),
        ("Sube el volumen.", "volume +10"),
        ("baja el volumen", "volume -10"),
        ("silencia el sonido", "volume mute"),
        ("Activa el sonido.", "volume unmute"),
        ("Por favor, sube el volumen.", "volume +10"),
        ("por favor baja el volumen", "volume -10"),
        ("Silencia el sonido, por favor.", "volume mute"),
        ("activa el sonido por favor", "volume unmute"),
        ("Por favor, ajusta el volumen al 0%", "volume 0"),
        ("Pon el volumen al treinta por ciento, por favor.", "volume 30"),
        ("Pon el volumen a 30%.", "volume 30"),
        ("Ajusta el volumen a treinta por ciento, por favor.", "volume 30"),
        ("Establece el volumen a 100 por ciento", "volume 100"),
        ("Por favor, cambia el volumen a cero por ciento", "volume 0"),
        ("Cambia el volumen al 30%.", "volume 30"),
        ("Cambia el volumen a un 5%", "volume 5"),
        ("Pon el volumen a un por ciento", "volume 1"),
        ("Turn the volume to thirty per cent", "volume 30"),
        ("Turn volume to 30%", "volume 30"),
        ("Please turn the volume to forty-two percent.", "volume 42"),
        ("turn the volume to zero per cent", "volume 0"),
        ("turn the volume to 100%", "volume 100"),
        ("volume up", "volume +10"),
        ("turn the volume down", "volume -10"),
        ("turn up the volume", "volume +10"),
        ("raise the volume", "volume +10"),
        ("louder", "volume +10"),
        ("quieter", "volume -10"),
        ("please mute", "volume mute"),
        ("unmute the sound", "volume unmute"),
        ("switch the audio to my headphones", 'volume output "headphones"'),
        ("change the sound output to the TV", 'volume output "TV"'),
        ("set output to WH-1000XM4", 'volume output "WH-1000XM4"'),
        ("play the sound through the laptop speakers", 'volume output "laptop speakers"'),
    ],
)
def test_volume_phrases_are_instant_on_linux(text, line):
    intent = instant.match(text, platform="linux")
    assert intent is not None and instant.plan(intent, 640, 400) == [line]
    cmd = parse_line(line)
    assert isinstance(cmd, Command) and cmd.raw == line
    # The default output's volume: no risk call, but Guide mode refuses it
    # like every acting line.
    assert not SafetyGate().needs_risk_check(cmd)
    assert asyncio.run(SafetyGate().check(cmd)).action == "allow"


@pytest.mark.parametrize(
    "text",
    [
        "turn the volume to 30",
        "turn the volume to 101%",
        "turn the volume to thirty per cent more",
        "turn volume by 30%",
        "turn the volume down to 30%",
        "turn the volume to 30% in Firefox",
        "turn the volume to 30% and play music",
        "turn the volume to 30%?",
        "mute the call in zoom",
        "volume 150",
        "pon el volumen al 101%",
        "pon el volumen a 101%",
        "pon el volumen a 30",
        "volumen a treinta por ciento",
        "cambia el volumen un 30%",
        "cambia el volumen en un 30%",
        "cambia el volumen al 30% más",
        "cambia el volumen a 30% en Spotify",
        "cambia el volumen a un 30% y abre VLC",
        "¿cambia el volumen al 30%?",
        "no cambies el volumen a 30%",
        "baja el volumen a 30%",
        "sube el volumen a treinta por ciento",
        "pon el volumen a un 101%",
        "ajusta el volumen a un treinta",
        "establece el volumen al 1,5%",
        "pon el volumen a un un por ciento",
        "volumen a un 30%",
        "ajusta el volumen un 30%",
        "sube el volumen a un 30%",
        "baja el volumen a un 30%",
        "no establezcas el volumen al 30%",
        "¿establece el volumen al 30%?",
        "pon el volumen a un 30% en Spotify",
        "establece el volumen al 30% y abre Firefox",
        "volumen al menos diez por ciento",
        "volumen al 1,5%",
        "volumen al 30por ciento",
        "volumen al ciento uno por ciento",
        "volumen al treinta y diez por ciento",
        "pon el volumen al 30% y abre Spotify",
        "no pongas el volumen al 30%",
        "volumen al treinta",
        "pon el volumen al treinta percent",
        "set volume to treinta percent",
        "sube el volumen un 30%",
        "baja el volumen al 40%",
        "sube el volumen de Spotify",
        "no bajes el volumen",
        "baja el volumen y abre Firefox",
        "silencia el sonido de la llamada",
        "silencia el micrófono",
        "activa el micrófono",
        "activa el sonido de la tele",
        "activa el sonido y sube el volumen",
        "¿sube el volumen?",
        "por favor, no subas el volumen",
        "baja el volumen, por favor?",
        "por favor, sube el volumen y abre Firefox",
        "por favor, pon el volumen al 101%",
        "sube el volumen un 30%, por favor",
        "silencia el micrófono, por favor",
        "por favor, mute",
        "más alto",
        "silencia",
        "volume one",
        "volume one hundred and one percent",
        "volume 101 per cent",
        "volume thirty point five per cent",
        "set volume to 30 per cent more",
        "volume 30per cent",
        "volume thirty per cent?",
        "set volume to thirty per cent and mute",
        "volume two hundred percent",
        "volume twenty zero percent",
        "volume thirty point five percent",
        "set volume to thirty percent and mute",
        "set volume to 30 and open spotify",
        "turn it up",
        "volume",
        "set the sound to 30",
        "switch the audio to it",
        "switch the audio to headphones and play music",
        "play music through spotify",
    ],
)
def test_volume_tasks_and_out_of_range_go_to_the_model(text):
    assert instant.match(text, platform="linux") is None


@pytest.mark.parametrize(
    "text",
    [
        "por favor, baja el volumen",
        "pon el volumen al 30%, por favor",
        "pon el volumen a un 30%",
        "establece el volumen al 30%",
        "pon el volumen a 30%",
        "cambia el volumen al 30%",
        "set volume to 30 per cent",
        "volume thirty per cent",
        "turn the volume to thirty per cent",
        "turn volume to 30%",
    ],
)
def test_volume_variants_keep_the_planner_in_guide_and_off_linux(text):
    assert instant.match(text, platform="linux", guide=True) is None
    for platform in ("macos", "windows"):
        assert instant.match(text, platform=platform) is None


def test_volume_phrasing_is_preserved_in_other_commands():
    for text, expected in [
        ('type "turn the volume to 30%"', 'type "turn the volume to 30%"'),
        ("type thirty per cent", 'type "thirty per cent"'),
        ("switch the audio to Per Cent", 'volume output "Per Cent"'),
        ("type gracias por favor", 'type "gracias por favor"'),
        ("connect Altavoz por favor", 'bluetooth connect "Altavoz por favor"'),
    ]:
        intent = instant.match(text, platform="linux")
        assert intent is not None and instant.plan(intent, 640, 400) == [expected]


def test_volume_is_linux_only():
    for platform in ("macos", "windows"):
        assert instant.match("volume thirty percent", platform=platform) is None
        assert instant.match("pon el volumen al treinta por ciento", platform=platform) is None
        assert instant.match("volumen al 30%", platform=platform) is None
        for phrase in ("sube el volumen", "baja el volumen", "silencia el sonido", "activa el sonido"):
            assert instant.match(phrase, platform=platform) is None
        assert instant.match("mute", platform=platform) is None
        assert instant.match("set volume to 30", platform=platform) is None
        assert instant.match("switch the audio to headphones", platform=platform) is None


@pytest.mark.parametrize(
    "text,line",
    [
        ("Conecta mis auriculares Bluetooth.", 'bluetooth connect "auriculares"'),
        ("desconecta los auriculares por bluetooth", 'bluetooth disconnect "auriculares"'),
        ("conecta mi altavoz por Bluetooth", 'bluetooth connect "altavoz"'),
        ("desconecta el altavoz bluetooth", 'bluetooth disconnect "altavoz"'),
        ("Por favor, conecta mis auriculares Bluetooth.", 'bluetooth connect "auriculares"'),
        ("por favor desconecta el altavoz por bluetooth", 'bluetooth disconnect "altavoz"'),
        ("conecta mi altavoz bluetooth, por favor", 'bluetooth connect "altavoz"'),
        ("desconecta los auriculares por Bluetooth por favor", 'bluetooth disconnect "auriculares"'),
        ("Connect to Jo’s Headphones", 'bluetooth connect "Jo’s Headphones"'),
        ("Disconnect Jo’s Buds over Bluetooth.", 'bluetooth disconnect "Jo’s Buds"'),
        ("Connect to Jo's Headphones", 'bluetooth connect "Jo\'s Headphones"'),
        ("Please connect O’Brien's Buds", 'bluetooth connect "O’Brien\'s Buds"'),
        ("connect my Plantronics", 'bluetooth connect "Plantronics"'),
        ("disconnect the Hi-Fi_Speaker", 'bluetooth disconnect "Hi-Fi_Speaker"'),
        ("connect my headphones", 'bluetooth connect "headphones"'),
        ("connect to the Sony WH-1000XM5", 'bluetooth connect "Sony WH-1000XM5"'),
        ("disconnect from my keyboard", 'bluetooth disconnect "keyboard"'),
        ("connect headphones over bluetooth", 'bluetooth connect "headphones"'),
        ("please connect my AirPods Pro", 'bluetooth connect "AirPods Pro"'),
        ("connect bluetooth speaker", 'bluetooth connect "speaker"'),
        ("disconnect the bluetooth keyboard", 'bluetooth disconnect "keyboard"'),
    ],
)
def test_bluetooth_phrases_are_instant_on_linux(text, line):
    intent = instant.match(text, platform="linux")
    assert intent is not None and instant.plan(intent, 640, 400) == [line]
    cmd = parse_line(line)
    assert isinstance(cmd, Command) and cmd.raw == line and cmd.verb == "bluetooth"
    assert not SafetyGate().needs_risk_check(cmd)


@pytest.mark.parametrize(
    "text",
    [
        "por favor, conecta mis auriculares",
        "por favor, no conectes mis auriculares bluetooth",
        "conecta mis auriculares bluetooth, por favor?",
        "por favor, conecta mis auriculares Sony por bluetooth",
        "desconecta el altavoz bluetooth y abre Spotify, por favor",
        "por favor, conecta mi altavoz bluetooth, por favor",
        "conecta mis auriculares",
        "conecta el altavoz wifi",
        "desconecta el bluetooth",
        "conecta mi teléfono por bluetooth",
        "conecta mis auriculares Sony por bluetooth",
        "no conectes mis auriculares bluetooth",
        "desconecta el altavoz por bluetooth y abre Firefox",
        "conecta mis auriculares bluetooth al teléfono",
        "¿conecta el altavoz bluetooth?",
        "connect to wifi",
        "connect to the server and deploy",
        "connect",
        "disconnect it",
        "connect to the VPN",
        "connect to my work VPN",
        "disconnect the home network",
        "connect to the office wi-fi",
        "connect to my wi fi",
        "disconnect the Home-WiFi",
        "connect to office_VPN",
        "connect to vpn.example.com",
        "connect to the hot spot",
        "disconnect from my Wi_Fi",
        "connect to the Work-Wi-Fi",
        "connect to Wi Fi via Bluetooth",
        "connect bluetooth",
    ],
)
def test_bluetooth_lookalikes_go_to_the_model(text):
    # Never Bluetooth. A plain Wi-Fi join is now its own instant command.
    intent = instant.match(text, platform="linux")
    # "connect to the office wi-fi" too: the article may be part of the name.
    assert intent is None


def test_bluetooth_is_linux_only():
    assert instant.match("connect my headphones", platform="macos") is None


@pytest.mark.parametrize(
    "text,line",
    [
        ("turn off the wifi", "wifi off"),
        ("turn the wi-fi on", "wifi on"),
        ("wi fi off", "wifi off"),
        ("enable wi-fi", "wifi on"),
        ("Please turn off my Wi-Fi", "wifi off"),
        ("switch my wi-fi on", "wifi on"),
        ("disable my wifi", "wifi off"),
        ("disconnect from the wifi", "wifi disconnect"),
        ("connect to wifi Office Guest", 'wifi connect "Office Guest"'),
        ("connect to Wi-Fi Acme Inc. please", 'wifi connect "Acme Inc."'),
        ("connect to Office wi-fi", 'wifi connect "Office"'),
        ("connect to O’Brien’s wifi.", 'wifi connect "O’Brien’s"'),
        ("connect to Wi-Fi O'Brien", 'wifi connect "O\'Brien"'),
        ("Connect to wifi Office Guest.", 'wifi connect "Office Guest."'),
        ("connect to Wi-Fi O’Brien. please", 'wifi connect "O’Brien."'),
    ],
)
def test_wifi_phrases_are_instant_on_linux(text, line):
    intent = instant.match(text, platform="linux")
    assert intent is not None and instant.plan(intent, 640, 400) == [line]
    cmd = parse_line(line)
    assert isinstance(cmd, Command) and cmd.raw == line and cmd.verb == "wifi"


@pytest.mark.parametrize(
    "text",
    [
        "connect to my wi fi",
        "connect to wifi",
        "connect to it wifi",
        "connect to the office wi-fi and open slack",
        "connect to the work VPN wifi",
        "turn off the wifi on my phone",
        "connect to Wi Fi via Bluetooth",
    ],
)
def test_unclear_wifi_requests_go_to_the_model(text):
    assert instant.match(text, platform="linux") is None


def test_wifi_names_keep_their_apostrophes_or_go_to_the_model():
    # A saved network is matched exactly, so O’Brien must not become O'Brien.
    assert instant_linux.as_written("O'Brien", "connect to the O’Brien wifi") == "O’Brien"
    assert instant_linux.as_written("O'Brien", "O’Brien or O'Brien") is None


def test_wifi_is_linux_only():
    for platform in ("macos", "windows"):
        assert instant.match("turn off the wifi", platform=platform) is None
        assert instant.match("connect to Office wi-fi", platform=platform) is None


@pytest.mark.parametrize(
    "text", ["connect to my Beats Wireless", "connect to my Bose Wireless", "connect to the JBL wireless"]
)
def test_devices_named_wireless_are_never_wifi(text):
    intent = instant.match(text, platform="linux")
    assert intent is None or intent.kind == "bluetooth", intent


@pytest.mark.parametrize("text", ["turn off the wifi", "disconnect from the wifi", "connect to Office wi-fi"])
def test_wifi_stays_with_the_planner_in_guide(text):
    # Guide never acts: the planner explains how instead of an instant refusal.
    assert instant.match(text, platform="linux", guide=True) is None
    assert instant.match(text, platform="linux") is not None


@pytest.mark.parametrize(
    "text",
    [
        "conecta mis auriculares bluetooth",
        "desconecta el altavoz por bluetooth",
        "por favor, conecta mis auriculares bluetooth",
        "desconecta el altavoz por bluetooth, por favor",
    ],
)
def test_spanish_bluetooth_stays_with_the_planner_in_guide_and_off_linux(text):
    assert instant.match(text, platform="linux", guide=True) is None
    for platform in ("macos", "windows"):
        assert instant.match(text, platform=platform) is None


def test_a_restored_full_stop_keeps_the_instant_name_cap():
    name = "A" * instant.MAX_DEVICE_CHARS
    assert instant.match(f"connect to wifi {name}", platform="linux") is not None
    assert instant.match(f"connect to wifi {name}.", platform="linux") is None


def test_punctuation_apart_from_a_wifi_name_goes_to_the_planner():
    assert instant.match("connect to Wi-Fi Studio ! please", platform="linux") is None


def test_a_network_word_after_a_leading_wifi_goes_to_the_planner():
    # "Network 42" and "42" could both be saved: the planner asks.
    assert instant.match("connect to Wi-Fi Network 42", platform="linux") is None
    assert instant.match("connect to wifi network Office", platform="linux") is None


@pytest.mark.parametrize(
    "text",
    [
        "connect to the Office wi-fi",
        "connect to The Office Wi-Fi",
        "connect to my home wifi network",
        "connect to the Office wireless network",
        "Please connect to the O’Brien’s wifi.",
    ],
)
def test_an_article_before_a_trailing_wifi_goes_to_the_planner(text):
    # "The Office" and "Office" could both be saved: the planner asks.
    assert instant.match(text, platform="linux") is None


def test_a_bare_please_after_a_wifi_name_goes_to_the_planner():
    # "Office Please" may be the saved name: the planner asks.
    assert instant.match("connect to Wi-Fi Office Please", platform="linux") is None
    assert instant.match("connect to wifi Office please.", platform="linux") is None
    # Set off by a comma or a full stop, it is politeness.
    assert instant.plan(instant.match("connect to wifi Office, please", platform="linux"), 1, 1) == [
        'wifi connect "Office"'
    ]


@pytest.mark.parametrize(
    "text",
    [
        "connect to Wi-Fi now",
        "connect to wifi again",
        "connect to Wi-Fi right now",
        "connect to wifi back",
        "connect to Wi-Fi once more, please",
    ],
)
def test_timing_words_after_connect_to_wifi_go_to_the_planner(text):
    # A reconnect with no network named: never join a saved network
    # called "now" or "again" without asking.
    assert instant.match(text, platform="linux") is None


@pytest.mark.parametrize(
    "text,op",
    [
        ("play some music", "play"),
        ("Play music on Spotify.", "play"),
        ("turn on some music", "play"),
        ("pause the music", "pause"),
        ("stop the music, please", "pause"),
        ("next song", "next"),
        ("skip this track", "next"),
        ("previous song", "previous"),
        ("pon música", "play"),
        ("Por favor, pon algo de música", "play"),
        ("pausa la música", "pause"),
        ("pasa la canción", "next"),
        ("canción anterior", "previous"),
    ],
)
def test_music_requests_are_instant_media_lines_on_linux(text, op):
    intent = instant.match(text, platform="linux", supports_media=True)
    assert intent == instant.Intent("media", text=op)
    assert instant.match(text, platform="linux") is None  # older clients: the planner
    assert instant.match(text, platform="linux", supports_media=True, guide=True) is None
    assert instant.match(text, platform="linux", supports_media=True, private_target="Firefox") is None


@pytest.mark.parametrize(
    "text", ["stop", "pause", "next", "skip", "pause the video", "play the next level", "stop the build"]
)
def test_bare_or_unrelated_words_never_drive_music(text):
    intent = instant.match(text, platform="linux", supports_media=True)
    assert intent is None or intent.kind != "media"


@pytest.mark.parametrize(
    "text",
    [
        "What's playing?",
        "what is playing right now",
        "What song is this?",
        "what's this song called",
        "Who's this artist?",
        "who is singing",
        "who sings this song",
        "Hey, what am I listening to?",
        "¿Qué canción es esta?",
        "qué está sonando",
        "quién canta esta canción",
        "¿Quién es este artista?",
    ],
)
def test_whats_playing_is_an_instant_read_for_clients_that_can(text):
    assert instant.match(text, platform="linux", supports_media=True, supports_now_playing=True) == instant.Intent(
        "media", text="now"
    )
    # Clients without media.now, Guide and Private keep the old path.
    assert instant.match(text, platform="linux", supports_media=True) is None
    assert instant.match(text, platform="linux", supports_media=True, supports_now_playing=True, guide=True) is None
    assert (
        instant.match(text, platform="linux", supports_media=True, supports_now_playing=True, private_target="Firefox")
        is None
    )


@pytest.mark.parametrize(
    "text",
    [
        "who is this",
        "what's on the screen",
        "what is this",
        "who is the president",
        "what's playing tonight at the cinema",
    ],
)
def test_other_questions_are_not_now_playing(text):
    intent = instant.match(text, platform="linux", supports_media=True, supports_now_playing=True)
    assert intent is None or intent.text != "now"


@pytest.mark.parametrize(
    "text,line",
    [
        # Sergio's own words on 17 Dec, which went to the planner (7-16 s).
        ("Turn the music lower.", "volume -10"),
        ("Turn their music down a little bit.", "volume -10"),
        ("turn the music up", "volume +10"),
        ("turn up the music a bit", "volume +10"),
        ("lower the music", "volume -10"),
        ("make the music quieter", "volume -10"),
        ("music louder", "volume +10"),
        ("turn the sound down slightly", "volume -10"),
    ],
)
def test_natural_music_loudness_phrases_are_instant(text, line):
    intent = instant.match(text, platform="linux")
    assert intent is not None and instant.plan(intent, 1920, 1080) == [line]


@pytest.mark.parametrize(
    "text",
    [
        "Hey, let's play some music.",
        "lets play music",
        "can we play some music",
        "listen to some music",
        # Sergio's first spoken try (17 Dec): the question mark and the
        # "okay, can you" wrapper sent it to the planner (6 s).
        "Okay, can you play some music?",
        "could you please play some music for me?",
        "Let's play some more music.",
        "play some music now",
    ],
)
def test_lets_play_some_music_is_instant(text):
    assert instant.match(text, platform="linux", supports_media=True) == instant.Intent("media", text="play")


@pytest.mark.parametrize(
    "text", ["turn the music down and open firefox", "lower the music video quality", "turn the music off later"]
)
def test_longer_requests_about_music_still_go_to_the_model(text):
    intent = instant.match(text, platform="linux", supports_media=True)
    assert intent is None or intent.kind not in ("volume", "media")


@pytest.mark.parametrize(
    "text", ["pause", "Pause.", "Paws.", "okay, pause", "pause it please", "pausa", "stop", "okay, stop"]
)
def test_a_bare_pause_is_recognised_but_never_an_instant_line(text):
    # The session decides: music when idle, a stop while a task runs.
    assert instant.bare_pause(text)
    intent = instant.match(text, platform="linux", supports_media=True)
    assert intent is None or intent.kind != "media"


@pytest.mark.parametrize(
    "text",
    [
        "pause the video",
        "pause and open firefox",
        "paused",
        "paws and claws",
        "the cat has paws",
        "cancel",
        "never mind",
        "abort",
        "cancela",
        "para la música",
    ],
)
def test_pause_with_other_words_is_not_bare(text):
    assert not instant.bare_pause(text)


@pytest.mark.parametrize("text", ["I'm pause.", "I'm, pause.", "I’m pause.", "I'm pause it.", "Um, pause.", "Pause."])
def test_um_pause_heard_as_im_pause_is_a_bare_pause(text):
    # ThinkPad round 26: the transcript made at the pause read "I'm pause."
    # 12 of 12 and the request went to the router and the planner.
    assert instant.heard_bare_pause(text)


@pytest.mark.parametrize(
    "text",
    [
        "I'm paused.",
        "I'm pausing.",
        "I'm pause the video.",
        "I'm pause, never mind.",
        "That was nice. I'm pause.",
        "I'm pause. Play some music.",
        '"I\'m pause."',
        "I'm stop.",
        "I'm fine.",
        # Codex on #620.
        "I'm pause that.",
        "I'm pause now.",
        "I'm so pause.",
        "Okay, I'm pause.",
        "I'm pause, please.",
    ],
)
def test_im_pause_with_other_words_is_not_a_bare_pause(text):
    assert not instant.heard_bare_pause(text)


@pytest.mark.parametrize(
    "said,step",
    [
        ("Turn it up.", "+10"),
        ("Okay, turn it down a bit please.", "-10"),
        ("Make it louder.", "+10"),
        ("Could you make it a little quieter?", "-10"),
        ("make it softer", "-10"),
    ],
)
def test_said_aloud_it_is_the_sound(said, step):
    intent = instant.match(instant.spoken_form(said, said), platform="linux")
    assert intent is not None and (intent.kind, intent.text) == ("volume", step)
    # Without the whole utterance to judge by, "it" is not rewritten.
    assert instant.match(instant.spoken_form(said), platform="linux") is None
    # Typed, the planner still decides what "it" is.
    assert instant.match(said.strip(" .?"), platform="linux") is None


@pytest.mark.parametrize(
    "said",
    ["Turn it off.", "Make it bigger.", "Turn it up to eleven.", "Make it louder than before.", "Turn it around."],
)
def test_other_things_done_to_it_are_not_the_sound(said):
    assert instant.match(instant.spoken_form(said, said), platform="linux") is None


@pytest.mark.parametrize(
    "said,clause,sound",
    [
        ("Okay. Well, make it louder please.", "make it louder please.", True),
        # Even words about the sound do not settle it: another subject may
        # follow them.
        ("The music is too quiet. Make it louder.", "Make it louder.", False),
        ("The music is fine. The screen is too bright. Turn it down a bit.", "Turn it down a bit.", False),
        ("The volume is fine but the brightness is too low. Turn it up a bit.", "Turn it up a bit.", False),
        ("Okay so, um, turn it down.", "turn it down.", True),
        # Codex on #568: "it" is whatever was just talked about.
        ("The screen is too bright. Turn it down.", "Turn it down.", False),
        ("The brightness is too low. Turn it up a bit.", "Turn it up a bit.", False),
        ("The fan is too fast. Turn it down a bit.", "Turn it down a bit.", False),
        ("This jacket is too stiff. Make it softer.", "Make it softer.", False),
    ],
)
def test_it_is_the_sound_only_when_nothing_else_was_said(said, clause, sound):
    intent = instant.match(instant.spoken_form(clause, said), platform="linux")
    assert (intent is not None and intent.kind == "volume") is sound


_MUSIC_KW = {"supports_music_search": True, "supports_media": True, "platform": "linux"}


@pytest.mark.parametrize(
    ("said", "query"),
    [
        # 18 Dec, Sergio's spoken test: the planner got this and ran 20 s.
        ("Let's play some Guns and Roses.", "guns and roses"),
        ("Okay, let's play some Guns and Roses.", "guns and roses"),
        ("Play Simon and Garfunkel.", "simon and garfunkel"),
        ("play florence and the machine", "florence and the machine"),
        ("Play Hall and Oates on Spotify", "hall and oates"),
        ("Play Earth, Wind and Fire.", "earth, wind and fire"),
        ("Play some rock and roll.", "rock and roll"),
        ("play drum and bass music", "drum and bass music"),
        ("play guns and roses", "guns and roses"),
        # Anything else joined by "and" keeps the path it had, however it
        # is written (Codex on #684).
        ("play some rock and turn it up", None),
        ("play jazz and open the calculator", None),
        ("play jazz and then stop", None),
        ("play jazz and what time is it", None),
        ("play some music and dim the lights", None),
        ("play jazz and dim lights", None),
        ("play jazz and lock screen", None),
        ("play jazz and delete emails", None),
        ("play jazz and reboot", None),
        ("Play Queen and I changed my mind", None),
        ("Play Queen and I need a doctor", None),
        ("Play Queen and Stop", None),
        ("Play Queen and Open Spotify", None),
        ("Play rock and rolling down", None),
        ("Play Guns and Roses and turn it up", None),
        ("Play Guns and Roses and Queen", None),
        ("Play something and I will tell you", None),
        ("Play Tom and Jerry", None),
    ],
)
def test_an_and_inside_a_name_is_still_one_music_search(said, query):
    intent = instant.match(instant.spoken_form(said), **_MUSIC_KW)
    assert (intent and intent.kind == "music" and intent.text) == (query or None)


@pytest.mark.parametrize("said", ["Play.", "Let's play.", "Resume.", "Okay, play."])
def test_a_lone_play_resumes_the_music(said):
    intent = instant.match(instant.spoken_form(said), **_MUSIC_KW)
    assert intent is not None and (intent.kind, intent.text) == ("media", "play")


@pytest.mark.parametrize("said", ["play it", "play the video", "play that again", "player"])
def test_play_with_something_that_is_not_music_keeps_its_path(said):
    assert instant.match(instant.spoken_form(said), **_MUSIC_KW) is None


_URL = dict(platform="linux", supports_url=True, supports_url_brave=True)


@pytest.mark.parametrize(
    "text, url",
    [
        ("OK, let's look at my X feed.", "https://x.com/home"),
        ("Can you go into my X feed from the Brave browser?", "https://x.com/home"),
        ("Can you go into my ex-feed from the Brave browser?", "https://x.com/home"),
        ("Can you go into my X feed in my browser?", "https://x.com/home"),
        ("Open X.", "https://x.com/home"),
        ("Let's go to YouTube.", "https://www.youtube.com/"),
        ("Now, open up the WhatsApp application, please.", "https://web.whatsapp.com/"),
        ("Open Gmail", "https://mail.google.com/"),
    ],
)
def test_a_named_website_opens_by_its_address(text, url):
    intent = instant.match(text, **_URL)
    assert intent is not None and intent.kind == "open" and intent.text == url
    assert instant.plan(intent, 100, 100) == [f'open "{url}"']


@pytest.mark.parametrize(
    "text",
    [
        "Can you go to my ex?",  # a misheard letter alone is not the site
        "Look at X.",
        "Look at the X.",  # may be a mark on screen
        "Show me the X.",
        "Open YouTube and search for cats.",
        "Go to the kitchen.",
        "Go to YouTube, never mind.",
        "Show me black jackets.",
        "Look at the news.",
        "What about WhatsApp?",
    ],
)
def test_anything_beside_one_listed_site_keeps_its_path(text):
    intent = instant.match(text, **_URL)
    assert intent is None or not intent.text.startswith("https://")


def test_a_website_needs_a_client_that_opens_addresses_and_a_whole_desktop():
    text = "Let's go to YouTube."
    assert instant.match(text, platform="linux") is None
    assert instant.match(text, guide=True, **_URL) is None
    assert instant.match(text, private_target="Firefox", **_URL) is None
    assert instant.match(text, platform="macos", supports_url=True) is None


def test_a_request_that_names_brave_needs_brave_to_be_the_default_browser():
    text = "Can you go into my X feed from the Brave browser?"
    assert instant.match(text, platform="linux", supports_url=True) is None
    assert (
        instant.match("Go to my X feed in my browser.", platform="linux", supports_url=True).text
        == "https://x.com/home"
    )


def test_brave_browser_is_the_app_brave_and_other_browsers_keep_their_names():
    assert instant.match("open up Brave browser", platform="linux").text == "Brave"
    assert instant.match("open Tor Browser", platform="linux").text == "Tor Browser"
    assert instant.match("open the web browser", platform="linux").text == "web browser"


@pytest.mark.parametrize(
    "site, address",
    [
        ("youtube", "https://www.youtube.com/"),
        ("YouTube.com", "https://www.youtube.com/"),
        ("news.ycombinator.com", "https://news.ycombinator.com/"),
        ("http://example.org:8443/path", None),
        ("example.org/login?next=x", "https://example.org/"),
        ("x.org", "https://x.org/"),
        ("amazon.com", "https://amazon.com/"),
        ("www.shop.example", "https://www.shop.example/"),
        ("whatsapp.com", "https://web.whatsapp.com/"),
        ("x.com", "https://x.com/home"),
        ("user@example.org", None),
        ("localhost", None),
        ("192.168.1.1", None),
        ("javascript:alert(1)", None),
        ("file:///etc/passwd", None),
        ("words-he-said.more-words.attacker.example", None),  # no room to carry text in labels
        ("", None),
        (None, None),
    ],
)
def test_a_named_site_becomes_only_a_bare_https_host(site, address):
    assert instant.site_address(site) == address


def test_a_quit_intent_is_one_quit_line():
    assert instant.plan(instant.Intent("quit", text="brave"), 100, 100) == ['quit "brave"']
