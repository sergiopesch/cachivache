"""Several spoken requests in one go run one after another (17 Dec)."""

import asyncio
import json

import pytest

from freefall import instant

from freefall.tools import answer as answers

from test_server import ack, client, send

CAPS = ["open.app_only", "media.mpris", "answers.disclosed", "requests.queue"]


@pytest.mark.parametrize(
    "said,requests",
    [
        (
            "Okay so I was thinking, um, play some house music. Then turn the volume down a bit. "
            "And what's the weather in London?",
            ["um, play some house music.", "turn the volume down a bit.", "what's the weather in London?"],
        ),
        ("Play some music and turn the volume down.", ["Play some music", "turn the volume down."]),
        ("Play music, turn the volume down and open the calculator.", None),
        ("That is too loud. Turn the music down.", ["Turn the music down."]),
        # One request, however it reads.
        ("Search for rock and roll.", ["Search for rock and roll."]),
        ("Find the file and open it.", ["Find the file and open it."]),
        ("What is the weather in London and Madrid?", ["What is the weather in London and Madrid?"]),
        ("I don't know. Play some music.", ["Play some music."]),
        # A condition, a correction or a withdrawal: nothing runs.
        ("Turn the music down. Okay, only if the meeting has ended.", None),
        ("Play jazz. Never mind.", None),
        ("Play jazz. Actually, play rock.", None),
        ("That was good, no, play it again.", None),
        ("Play some music. Don't do that.", None),
        ("Nice day. I like it.", None),
        # Words in front of a comma that report or reject what follows (Codex, #430).
        ("My friend said, turn the volume down.", None),
        ("I was told not to, open Firefox.", None),
        ("The instructions say, turn the volume down.", None),
        ("Play some music. My friend said, turn the volume down.", ["Play some music."]),
        ("I was thinking, um, turn the volume down.", ["um, turn the volume down."]),
        ("Turn the volume down. I don't think so.", None),
        ("Play some music. I don't think you should.", None),
        ("Turn the volume down. I meant, play some music.", None),
        ("Play jazz. I don't know if I want music anymore.", None),
        (
            "What does mute and play some music and unmute mean?",
            ["What does mute and play some music and unmute mean?"],
        ),
    ],
)
def test_the_requests_in_what_was_said(said, requests):
    if said.startswith("Play music, turn"):
        requests = ["Play music", "turn the volume down", "open the calculator."]
    assert answers.spoken_requests(said) == requests


def test_at_most_three_requests_run():
    said = "Play music. Turn the volume down. Open the calculator. Open the settings."
    assert answers.spoken_requests(said) == ["Play music.", "Turn the volume down.", "Open the calculator."]


async def _events(ws, stop):
    """Events until `stop(event)`; commands are acknowledged as they come."""
    seen = []
    async with asyncio.timeout(5):
        while True:
            event = json.loads(await ws.recv())
            seen.append(event)
            if event["type"] == "computer.commands":
                for cmd in event["data"]["cmds"]:
                    await ack(ws, cmd)
            if stop(event):
                return seen


def _lines(seen):
    return [c["line"] for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]


def _states(seen):
    states = {}
    for e in seen:
        if e["type"] == "task.updated":
            states.setdefault(e["data"]["title"], []).append(e["data"]["state"])
    return states


def test_two_spoken_requests_run_in_order_as_two_tasks():
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            started = await s.start("That is loud. Turn the volume down and play some music.", user=True, stt_ms=4)
            assert started["title"] == "Turn the volume down"
            done = set()

            def finished(e):
                if e["type"] == "task.updated" and e["data"]["state"] == "done":
                    done.add(e["data"]["task_id"])
                return len(done) == 2

            seen = await _events(ws, finished)
            assert _lines(seen) == ["volume -10", "media play"]
            states = _states(seen)
            assert "loud" not in json.dumps(seen)
            # The second was listed as queued while the first ran.
            # The second was listed while the first ran, without its words.
            assert states["Next request"] == ["queued"] * len(states["Next request"]) and states["Next request"]
            assert states["play some music."][0] == "active" and states["play some music."][-1] == "done"
            assert not s.turn_busy() or await asyncio.sleep(0.05) or not s.turn_busy()

    asyncio.run(run())


def test_a_client_that_does_not_wait_for_queued_tasks_keeps_the_single_request_rule():
    async def run():
        async with client(platform="linux", capabilities=CAPS[:-1]) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start("Turn the volume down and play some music.", user=True, stt_ms=4)
            assert len(s.tasks.list()) == 1 and s.chain is None

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        "Turn the volume down. Well, turn the music up.",
        "Turn the volume down and turn the volume up.",
        "Play some music. Then pause.",
        # Codex on #563: Whisper's "Paws." is a pause here too.
        "Play some music. Paws.",
        "Paws. Play some music.",
        "Play some music. Pause.",
        "Turn it up. Then cancel that.",
        "Turn the volume down. I don\u2019t think so.",
        "Turn the volume down. I meant, play some music.",
    ],
)
def test_requests_that_undo_each_other_are_not_a_list(said):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(ws, lambda e: e["type"] == "error")
            assert seen[-1]["data"]["code"] == "unclear" and not _lines(seen) and s.chain is None

    asyncio.run(run())


def test_stop_ends_the_chain_and_the_queued_request_never_runs():
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start("Turn the volume down and play some music.", user=True, stt_ms=4)
            await s.stop()
            assert not s.turn_busy() and s.chain.done()
            assert [t.status for t in s.tasks.list()] == ["done", "done"] and len(s.stopped) == 2

    asyncio.run(run())


def test_a_failed_request_stops_the_ones_after_it():
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start("Turn the volume down and play some music.", user=True, stt_ms=4)
            lines = []
            async with asyncio.timeout(5):
                while not s.chain.done():
                    event = json.loads(await ws.recv())
                    if event["type"] == "computer.commands":
                        lines += [c["line"] for c in event["data"]["cmds"]]
                        failed = dict(cmd_id=event["data"]["cmds"][0]["cmd_id"], at=1, ok=False, error="volume_failed")
                        await send(ws, "computer.command.results", results=[failed])
            assert "media play" not in lines and len(s.stopped) == 2 and not s.turn_busy()

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        'Translate "Hello. Turn the volume down. Thank you." into Spanish.',
        "What does \u201cmute and play some music and unmute\u201d mean?",
        "What does mute and play some music and unmute mean?",
        "Translate 'Hello. Turn the volume down. Thank you.' into Spanish.",
        "Say \u2018Hello. Turn the volume down.\u2019 in French.",
        "Translate 'It's late. Turn the volume down. Thank you.' into Spanish.",
        "Translate 'We\u2019re here. Turn the volume down. That\u2019s enough.' into Spanish.",
        "My friend said \u201cHello. Turn the volume down. Thank you.\u201d",
        "My friend said 'Hello. Turn the volume down. Thank you.'",
        'Translate "Hello anyway play some music" into Spanish.',
        "My friend said \u201cthat is fine okay so play some music\u201d",
    ],
)
def test_words_inside_a_quotation_or_a_question_are_never_run(said):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            ran = []
            s.start_instant = lambda *a, **k: ran.append(a)
            await s.start(said, user=True, stt_ms=4)
            assert s.chain is None and len(s.tasks.list()) <= 1 and not ran
            # Whatever is handled is the whole sentence, never a piece of it.
            plain = said.replace("\u2019", "'").replace("\u2018", "'")
            assert all(
                ("Turn the volume down" not in t.title and "play some music" not in t.title) or t.title in (said, plain)
                for t in s.tasks.list()
            )

    asyncio.run(run())


def test_harmless_filler_between_requests_still_runs_both():
    said = "Turn the volume down. I don't know. And play some music."
    assert answers.spoken_requests(said) == ["Turn the volume down.", "play some music."]


def test_a_later_request_is_in_no_task_list_or_planner_summary_before_its_turn():
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            said = "Turn the volume down. Open the calculator. Then play some music."
            await s.start(said, user=True, stt_ms=4)
            listed = s.tasks.summary() + json.dumps([t.title for t in s.tasks.list()])
            assert "calculator" not in listed and "music" not in listed and listed.count("Next request") == 4
            await s.stop()  # stopped before their turn: still never named
            listed = s.tasks.summary() + json.dumps([t.title for t in s.tasks.list()])
            assert "calculator" not in listed and "music" not in listed

    asyncio.run(run())


RAMBLE = (
    "So yeah, I just got back and it's freezing outside, honestly I can't believe how cold it got this week. "
    "Anyway, play some jazz. I think I'll make some tea."
)


def test_one_request_inside_a_long_ramble_is_found():
    # ThinkPad, 17 Dec: this 16 s clip was refused as unclear 10 times of 10.
    from freefall import instant

    clause = answers.spoken_clause(RAMBLE)
    assert clause == "Anyway, play some jazz."
    found = instant.match(
        instant.spoken_form(clause), platform="linux", supports_media=True, supports_music_search=True
    )
    assert found == instant.Intent("music", text="jazz")


def test_a_follow_up_after_a_question_keeps_the_word_that_marks_it():
    said = "What's the weather in London? And tomorrow?"
    assert answers.spoken_requests(said) == ["What's the weather in London?", "And tomorrow?"]
    assert answers.follow_up("And tomorrow?") is not None


@pytest.mark.parametrize(
    "said",
    [
        "My friend said, turn the volume down.",
        "I was told not to, open Firefox.",
        "The instructions say, turn the volume down.",
        "My friend said, turn the volume down. The instructions say, open Firefox.",
    ],
)
def test_reported_or_rejected_words_before_a_comma_never_run(said):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(
                ws, lambda e: e["type"] == "task.updated" and e["data"]["state"] in ("done", "stopped")
            )
            assert not _lines(seen) and seen[-1]["data"]["state"] == "stopped" and s.chain is None

    asyncio.run(run())


def test_whisper_quoting_a_misheard_aside_does_not_send_the_whole_ramble_to_the_planner():
    # ThinkPad, 17 Dec: what Whisper returned for "…um, play some house music. Then…".
    said = (
        'Okay, so I was thinking, "I\'m playing some house music." Then turn the volume down a bit, '
        "and what's the weather in London?"
    )
    assert answers.spoken_requests(said) == ["turn the volume down a bit", "what's the weather in London?"]
    assert answers.spoken_requests('Translate "Hello. Turn it down." into Spanish.') == [
        'Translate "Hello. Turn it down." into Spanish.'
    ]


def test_a_weather_question_run_together_with_a_request_is_two_requests():
    said = "What's the weather in London tomorrow and play some music?"
    assert answers.spoken_requests(said) == ["What's the weather in London tomorrow", "play some music?"]
    whole = "What does mute and play some music mean?"
    assert answers.spoken_requests(whole) == [whole]
    back = "What's the weather in London and show it in Fahrenheit?"
    assert answers.spoken_requests(back) == [back]
    for whole in (
        "Will it rain in London and stop?",
        "Will it rain in London and turn to snow?",
        "Will it rain in London and make the roads slippery?",
    ):
        assert answers.spoken_requests(whole) == [whole]


def test_nested_quotation_marks_release_nothing():
    said = "My friend said \u201cThe song is called \u201cHello.\u201d Turn the volume down. Thanks.\u201d"
    assert answers.spoken_requests(said) is None and answers.spoken_clause(said) is None

    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(
                ws, lambda e: e["type"] == "task.updated" and e["data"]["state"] in ("done", "stopped")
            )
            assert not _lines(seen) and seen[-1]["data"]["state"] == "stopped"

    asyncio.run(run())


def test_a_new_day_follows_the_forecast_of_the_same_city():
    assert answers.follow_up_query("weather London", "tomorrow") == "weather London tomorrow"
    assert answers.follow_up_query("weather London today", "tomorrow") == "weather London tomorrow"
    assert answers.follow_up_query("who won the final", "tomorrow") is None


@pytest.mark.parametrize(
    "said",
    [
        "PRIVATE_ASIDE. He said \u201cThe song is \u201cHello.\u201d Nice.\u201d What time is it?",
        "PRIVATE_ASIDE. She said \u201dHello. What time is it?",
        "What time is it? He said \u201cThe song is \u201cHello.\u201d Nice.\u201d PRIVATE_ASIDE.",
    ],
)
def test_ambiguous_quotation_marks_send_nothing_anywhere(said, monkeypatch):
    assert answers.spoken_clause(said) is None and answers.spoken_requests(said) is None
    sent = []

    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"

            async def plan(b, t, *a, **kw):
                sent.append(t.title)

            s.plan = plan
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(
                ws, lambda e: e["type"] == "task.updated" and e["data"]["state"] in ("done", "stopped")
            )
            assert seen[-1]["data"]["state"] == "stopped" and not _lines(seen)
            assert "PRIVATE_ASIDE" not in json.dumps(seen) or all(
                "PRIVATE_ASIDE" not in json.dumps(e) for e in seen if e["type"] != "task.updated"
            )
            assert all("PRIVATE_ASIDE" not in t.title for t in s.tasks.list())

    asyncio.run(run())
    assert not sent


@pytest.mark.parametrize(
    "said,lines",
    [
        ("Make it louder.", ["volume +10"]),
        ("Okay, turn it down a bit please.", ["volume -10"]),
        ("Okay so, um, make it louder please.", ["volume +10"]),
        # The remark names the sound and asks the same way (ThinkPad, 18
        # Dec: about 2.0 s through the planner).
        ("That is too loud. Turn it down.", ["volume -10"]),
        ("It's a bit quiet. Okay, turn it up.", ["volume +10"]),
        # One sentence with a comma (round 24, refused 20 of 20).
        ("That is too loud, turn it down.", ["volume -10"]),
        ("It's too quiet, turn it up a bit.", ["volume +10"]),
        ("Okay, that's way too loud, can you turn it down please.", ["volume -10"]),
        ("That is too loud, make it a bit quieter.", ["volume -10"]),
        ("That's way too loud. Make it quieter please.", ["volume -10"]),
    ],
)
def test_said_aloud_it_is_the_sound_and_the_volume_moves_at_once(said, lines):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(ws, lambda e: e["type"] == "computer.commands")
            assert _lines(seen) == lines

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        "The screen is too bright. Turn it down.",
        "The brightness is too low. Turn it up a bit.",
        "The fan is too fast. Turn it down a bit.",
        "This jacket is too stiff. Make it softer.",
        "The music is fine. The screen is too bright. Turn it down a bit.",
        "The volume is fine but the brightness is too low. Turn it up a bit.",
        # The remark and the request pull opposite ways, or the remark is
        # about something else as well: not the instant path.
        "That is too loud. Turn it up.",
        "It is too quiet. Turn it down.",
        "That is too loud. The screen is too bright. Turn it down.",
        # Codex on #598: a leftover letter or number may be the target or a
        # level.
        "That is too loud, turn it up.",
        "That is too loud, turn it down, never mind.",
        "That is too loud, turn it down, I changed my mind.",
        "That is too loud, turn it down a bit not now.",
        "The fan is too loud, turn it down.",
        "That is too loud, turn it down and open the calculator.",
        "That is too loud, turn it down. 50%.",
        "That is too loud. Turn it down. A/C.",
        "That is too loud. Turn it down. 50%.",
        "That is too loud. Turn it down. Now 40%.",
        "Turn it down. 50%.",
        "The fan is too loud. Turn it down.",
    ],
)
def test_it_after_talk_about_something_else_never_moves_the_volume(said):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            assert not s.closes_early(said)
            await s.start(said, user=True, stt_ms=4)
            await asyncio.sleep(0.3)
            await s.stop()
            seen = []
            try:
                async with asyncio.timeout(0.5):
                    while True:
                        seen.append(json.loads(await ws.recv()))
            except TimeoutError:
                pass
            assert not [line for line in _lines(seen) if line.startswith("volume")]

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        # Codex on #608: an amount where the instant phrase has none.
        "That is too loud, make it quieter a bit.",
        "That is too loud, make it softer slightly.",
        "This is too quiet, make it louder a little.",
        "That is too loud, make it a bit quieter a bit.",
        "That is too loud, turn it down a bit a little.",
        "That is too loud, turn it up.",
        "That is too loud, turn it down, never mind.",
        "That is too loud, turn it down. 50%.",
    ],
)
def test_a_one_sentence_remark_that_is_not_the_instant_phrase_stays_refused(said):
    planned = []
    assert instant.heard_play(said) == said

    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"

            async def plan(b, t, *a, **kw):
                planned.append(t.title)

            s.plan = plan
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(
                ws, lambda e: e["type"] == "task.updated" and e["data"]["state"] in ("done", "stopped")
            )
            assert seen[-1]["data"]["state"] == "stopped" and not _lines(seen)

    asyncio.run(run())
    assert not planned


def test_it_alone_with_an_amount_may_close_early_and_a_bare_step_waits():
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            assert s.closes_early("Turn it down a bit.")
            assert not s.closes_early("Turn it down.")

    asyncio.run(run())


@pytest.mark.parametrize(
    "said,never",
    [
        # Codex on #568: as one of several requests "it" is never rewritten,
        # neither for the first nor for a queued one.
        ("Turn it up and turn the sound down.", "volume +10"),
        ("Play some music. The screen is too bright. Turn it down.", "volume -10"),
        ("The screen is too bright. Turn it down and play some music.", "volume -10"),
    ],
)
def test_it_in_one_of_several_requests_is_not_rewritten(said, never):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            seen = []
            try:
                async with asyncio.timeout(1.5):
                    while True:
                        event = json.loads(await ws.recv())
                        seen.append(event)
                        if event["type"] == "computer.commands":
                            for cmd in event["data"]["cmds"]:
                                await ack(ws, cmd)
            except TimeoutError:
                pass
            await s.stop()
            assert never not in _lines(seen)

    asyncio.run(run())


@pytest.mark.parametrize(
    "said,lines",
    [
        ("What's the weather in Madrid? No, Paris, and play some music.", ["media play"]),
        # Codex on #573: a second action or a later request refuses it all.
        ("What's the weather in Madrid? No, Paris, and play some music, open Firefox.", []),
        ("What's the weather in Madrid? No, Paris, and play some music. Turn the volume down. Pause.", []),
        ("What's the weather in Madrid? No, Paris, and play some music. Pause.", []),
        ("What's the weather in Madrid? No, Paris, and play some music,open Firefox.", []),
        (
            "Turn the volume up. Play some music. What's the weather in Madrid? No, Paris, and turn the volume down.",
            [],
        ),
        (
            "Turn the volume up and play some music. What's the weather in Madrid? No, Paris, and turn the volume down.",
            [],
        ),
        (
            "I was thinking, turn the volume up and play some music. "
            "What's the weather in Madrid? No, Paris, and turn the volume down.",
            [],
        ),
        (
            "Then turn the volume up. Then play some music. "
            "What's the weather in Madrid? No, Paris, and turn the volume down.",
            [],
        ),
    ],
)
def test_a_weather_correction_joined_to_an_action_runs_only_when_it_is_the_last_thing_said(monkeypatch, said, lines):
    from freefall.tools import weather

    async def forecast(place, when="", spanish=False):
        raise weather.WeatherError("offline")

    monkeypatch.setattr(weather, "forecast", forecast)

    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            seen = []
            try:
                async with asyncio.timeout(1.5):
                    while True:
                        event = json.loads(await ws.recv())
                        seen.append(event)
                        if event["type"] == "computer.commands":
                            for cmd in event["data"]["cmds"]:
                                await ack(ws, cmd)
            except TimeoutError:
                pass
            await s.stop()
            # The forecast is offline here, so the fake planner answers the
            # weather task; only what the spoken actions would send counts.
            got = [line for line in _lines(seen) if line.split()[0] in ("media", "volume") or "Firefox" in line]
            assert got == lines
            if not lines:
                assert any(e["type"] == "error" and e["data"]["code"] == "unclear" for e in seen)

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        # ThinkPad, 18 Dec (round 19): the planner got only "Turn it down."
        # and lowered the volume, 20 of 20, for each of the first four.
        "The screen is too bright. Turn it down.",
        "The fan is too fast. Turn it down a bit.",
        "This jacket is too stiff. Make it softer.",
        "Play some music. The screen is too bright. Turn it down.",
        "The music is fine. The screen is too bright. Turn it down a bit.",
        # The two undo each other: the planner ran +10 then -10.
        "Turn it up and then turn it down.",
        "Turn it up and turn the sound down.",
        "Make it louder and then make it a bit quieter.",
        # Codex on #584: a polite or questioning tone is still the clash.
        "Turn it up and then turn it down?",
        "Could you turn the volume up and then turn it down?",
        "Open the calculator. Turn it up and then turn it down?",
        "Do turn it up and then turn it down.",
        # Codex on #584: inside a list nothing else may run either, and the
        # named direction may come first.
        "Play some music. Turn it up and then turn it down.",
        "Open the calculator. Turn it up and then turn it down.",
        "Turn it up and then turn it down. Open the calculator.",
        "Turn the volume up and then turn it down.",
        "Turn the music down and then turn it up.",
        "Turn up the sound and then turn it down.",
        # "noisy" names no sound of ours: the fan keeps its "it".
        "The fan is too noisy. Turn it down.",
        "The fan is too loud. Turn it down.",
    ],
)
def test_it_that_may_be_something_else_asks_for_a_repeat_and_plans_nothing(said):
    sent = []

    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"

            async def plan(b, t, *a, **kw):
                sent.append(t.title)

            s.plan = plan
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(
                ws, lambda e: e["type"] == "task.updated" and e["data"]["state"] in ("done", "stopped")
            )
            assert seen[-1]["data"]["state"] == "stopped" and not _lines(seen)

    asyncio.run(run())
    assert not sent


@pytest.mark.parametrize(
    "said",
    [
        "That is too loud. Turn it down.",
        "It's a bit quiet. Turn it up.",
        "Turn it down. Thanks.",
        "I can't hear the music. Make it louder.",
        "The stereo is blasting. Turn it down.",
    ],
)
def test_it_after_talk_about_the_sound_is_still_a_request(said):
    assert not instant.it_is_loose(said, [answers.spoken_clause(said)])


@pytest.mark.parametrize(
    "said",
    [
        'Translate "turn it up and turn it down" into Spanish.',
        "What is the difference between turn it up and turn it down?",
        "Translate turn it up and turn it down into Spanish.",
        "Okay, how do you say turn it up and then turn it down in French",
    ],
)
def test_words_asked_about_or_quoted_are_not_a_clash(said):
    assert not instant.it_both_ways(said)


def test_typed_it_keeps_the_planner():
    assert instant.bare_it("Turn it down.") and not instant.bare_it("Turn it off.")
    assert not instant.it_both_ways("Turn it up.") and instant.it_both_ways("turn it down and turn it up")


@pytest.mark.parametrize(
    "said",
    ["Newt.", "newt", "Okay, Newt.", "Um, newt.", "Nute.", "Newt the sound.", "Nute the sound.", "Newt the volume"],
)
def test_a_lone_newt_is_how_whisper_writes_mute(said):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            # Never at a pause: "Newt. Never mind." may follow (Codex on #586).
            assert s.closes_early("Mute.") and not s.closes_early(said)
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(ws, lambda e: e["type"] == "computer.commands")
            assert _lines(seen) == ["volume mute"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        "Un-yout.",
        "Un-ute.",
        "Un-Ut.",
        "Unute.",
        "Un-Yout.",
        "Okay, un-ute the sound.",
        "Un-Newt.",
        "Un-neut.",
        "Un-newt the sound.",
    ],
)
def test_the_ways_whisper_writes_unmute(said):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            assert not s.closes_early(said)
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(ws, lambda e: e["type"] == "computer.commands")
            assert _lines(seen) == ["volume unmute"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "said,lines",
    [
        ("Okay, so I'm turn it down.", ["volume -10"]),
        ("So, I'm turn the volume up.", ["volume +10"]),
        # Round 25: "Um, next song." is written "I'm next song.".
        ("I'm next song.", ["media next"]),
        ("I'm previous track.", ["media previous"]),
        ("Okay, so I'm turn it down, please.", ["volume -10"]),
    ],
)
def test_an_um_heard_as_im_after_an_opener_is_still_an_um(said, lines):
    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            if "next" in said or "previous" in said:
                # Never at a pause: more may follow (Codex on #616).
                assert not s.closes_early(said)
            await s.start(said, user=True, stt_ms=4)
            seen = await _events(ws, lambda e: e["type"] == "computer.commands")
            assert _lines(seen) == lines

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        "Hey, Newt!",
        "And now, Newt.",
        "Hey, Newt! Come here.",
        "Newt!",
        "Newt. Never mind.",
        "I saw a newt.",
        "Newt the sound. Never mind.",
        "I saw a newt the other day.",
        "Un-ute. Never mind.",
        "Unit.",
        # Codex on #604: other languages' words, and a request with more
        # after it, stay as heard.
        "Un yute.",
        "Un newt.",
        "Unnewt.",
        "An un-newt of a thing.",
        "I'm next.",
        "I'm next in line for the song.",
        "I'm next song writer of the year.",
        # Codex on #616: a continuation in its own sentence.
        "I'm next song. I changed my mind.",
        "I'm next song. Writer of the year.",
        "I'm next track. And field.",
        "Unut.",
        "Un ute.",
        "Okay, so I'm turn it down. A/C.",
        "Okay, so I'm turn it down. Now 40%.",
        "Okay, so I'm turn it down. 50%.",
        "Okay, so I'm turn it down, I changed my mind.",
        "Okay, so I'm turn it down, not now.",
        "Okay, so I'm turn it down not now.",
        "So I'm turn it off.",
        "Okay, so I'm tired.",
        "So I'm turning it down myself.",
        "Newt. Play some music.",
        "The newt is green.",
        'Type "Newt."',
    ],
)
def test_a_newt_among_other_words_or_greeted_stays_a_newt(said):
    from freefall import instant

    assert instant.heard_play(said) == said
    assert instant.heard_play("Newt.", final=False) == "Newt."
    assert instant.match("newt", platform="linux") is None  # typed
    planned = []

    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"

            async def plan(b, t, *a, **kw):
                planned.append(t.title)

            if "I'm" in said or said.lower().startswith("un"):
                s.plan = plan
            assert not s.closes_early(said)
            await s.start(said, user=True, stt_ms=4)
            await asyncio.sleep(0.3)
            await s.stop()
            seen = []
            try:
                async with asyncio.timeout(0.5):
                    while True:
                        seen.append(json.loads(await ws.recv()))
            except TimeoutError:
                pass
            # "Newt. Play some music." may still play; nothing else may act.
            acts = ("volume",) if "Play" in said else ("volume", "media")
            assert not [line for line in _lines(seen) if line.startswith(acts)]

    asyncio.run(run())
    assert not planned


def _order(monkeypatch, said, fail=None):
    """The chain's requests in the order they were given to start_chain, the
    command lines sent, and the requests the answer tier got. `fail`: a
    command line the client answers with an error."""
    asked, chains = [], []

    async def answer(request, provider, key, **k):
        asked.append(request)
        return answers.Outcome("answer", "Done.", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)

    async def run():
        async with client(platform="linux", capabilities=CAPS) as (ws, s):
            s.cfg.answers = "fake:router"
            real = s.start_chain

            async def start_chain(requests, *a, **k):
                chains.append((list(requests), k.get("keep_last", False)))
                return await real(requests, *a, **k)

            s.start_chain = start_chain
            await s.start(said, user=True, stt_ms=4)
            lines = []
            async with asyncio.timeout(5):
                while s.chain is not None and not s.chain.done():
                    try:
                        async with asyncio.timeout(0.2):
                            event = json.loads(await ws.recv())
                    except TimeoutError:
                        continue
                    if event["type"] == "computer.commands":
                        for cmd in event["data"]["cmds"]:
                            lines.append(cmd["line"])
                            if cmd["line"] == fail:
                                bad = dict(cmd_id=cmd["cmd_id"], at=1, ok=False, error="failed")
                                await send(ws, "computer.command.results", results=[bad])
                            else:
                                await ack(ws, cmd)
            return lines

    return chains, asyncio.run(run()), asked


def test_direct_commands_run_before_a_shop_search_or_a_forecast(monkeypatch):
    # Round 49: the skip waited 1.6 to 8 s behind the shop search.
    chains, lines, asked = _order(monkeypatch, "What's the weather in Lisbon? Then turn the volume down.")
    assert chains == [(["turn the volume down.", "What's the weather in Lisbon?"], True)]
    assert lines == ["volume -10"]
    chains, lines, asked = _order(monkeypatch, "Show me white sneakers and next song.")
    assert chains == [(["next song.", "Show me white sneakers"], True)] and lines == ["media next"]


def test_a_lookup_that_is_already_last_keeps_its_place(monkeypatch):
    chains, lines, asked = _order(monkeypatch, "Turn the volume down and what's the weather in Lisbon?")
    assert chains == [(["Turn the volume down", "what's the weather in Lisbon?"], True)]
    assert lines == ["volume -10"]


def test_a_command_that_fails_does_not_take_the_lookup_with_it(monkeypatch):
    seen = []
    real = answers.weather_place

    def weather_place(text, *a, **k):
        seen.append(text)
        return real(text, *a, **k)

    monkeypatch.setattr(answers, "weather_place", weather_place)
    said = "What's the weather in Lisbon? Then turn the volume down."
    chains, lines, asked = _order(monkeypatch, said, "volume -10")
    assert lines == ["volume -10"] and chains[0][1] is True
    # The forecast was still started after the failed command.
    assert seen.count("What's the weather in Lisbon?") > 1


@pytest.mark.parametrize(
    "said, lines",
    [
        # Codex on #768: an action, or a question whose answer depends on
        # the order, is not something to run commands in front of.
        ("Open Spotify. Then play some music.", ['open "Spotify"', "media play"]),
        ("Who is singing this song? Then play the next track.", None),
        ("What is the volume? Then turn the volume down.", None),
        ("What's the capital of France? Then turn the volume down.", None),
        ("What's the capital of France? Then open the calculator.", None),
    ],
)
def test_anything_else_keeps_the_order_said(monkeypatch, said, lines):
    chains, sent, asked = _order(monkeypatch, said)
    assert all(not keep for _, keep in chains)
    assert all(requests == answers.spoken_requests(said) for requests, _ in chains)
    if lines is not None:
        assert sent == lines


@pytest.mark.parametrize(
    "said, fail, never",
    [
        ("Mute the volume. Then open Spotify.", "volume mute", 'open "Spotify"'),
        ("Play some music. Then turn the volume down. Then open the calculator.", "media play", 'open "Calculator"'),
    ],
)
def test_a_failed_command_still_stops_an_action_after_it(monkeypatch, said, fail, never):
    chains, sent, asked = _order(monkeypatch, said, fail)
    assert sent == [fail] and never not in sent
