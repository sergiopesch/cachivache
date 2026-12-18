import asyncio
from unittest.mock import patch

import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig, timing_table
from freefall.brain.prompt import build_context
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.telemetry import Telemetry
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)


def make(script, decider=None, delay=0.0, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    backend = DryRunBackend()
    ks = KillSwitch()
    provider = FakeProvider(script=script, chunk=5, delay_s=delay)
    decider = decider or FakeDecider({"risk": 0, "step_done": 0.9})
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(backend, clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(**{"max_turns": 3, **cfg}),
        printer=lambda msg: None,
    )
    return brain, provider, backend, decider


@pytest.mark.parametrize("disabled_logger", [False, True])
def test_without_run_logging_only_the_model_context_is_rendered(tmp_path, disabled_logger):
    brain, provider, _, _ = make('done "ok"\n')
    if disabled_logger:
        brain.telemetry = Telemetry(tmp_path, brain.clock, enabled=False)
    with patch("freefall.brain.loop.build_context", wraps=build_context) as render:
        assert asyncio.run(brain.run("find the jacket")).status == "done"
    assert len(provider.calls) == render.call_count == 1
    assert not list(tmp_path.iterdir())


def test_commands_dispatch_while_model_is_still_streaming():
    script = "click 10 10\n" + "x" * 200 + '\ndone "ok"\n'
    brain, provider, backend, _ = make(script, delay=0.005)
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    first = result.timings[0]
    # The click was dispatched long before the provider finished streaming.
    assert first.dispatched_t is not None
    assert provider.timing.done_at is not None
    assert brain.clock.from_mono(provider.timing.done_at) - first.dispatched_t > 0.1
    assert [e.kind for e in backend.posted][:3] == ["mouse_move", "mouse_down", "mouse_up"]


def test_lines_after_done_never_run():
    brain, provider, backend, _ = make('click 10 10\ndone "ok"\nclick 20 20\ntype "late"\n')
    result = asyncio.run(brain.run("test"))
    assert result.status == "done" and result.commands == 2
    assert [t.command for t in result.timings] == ["click 10 10", 'done "ok"']
    assert [e.kind for e in backend.posted].count("mouse_down") == 1
    assert not any(e.kind == "unicode" for e in backend.posted)


def test_cancelled_run_releases_held_input():
    brain, provider, backend, _ = make("hold shift\n" + "x" * 2000 + "\n", delay=0.01)

    async def go():
        task = asyncio.create_task(brain.run("t"))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if brain.executor.held.keys:
                break
        assert brain.executor.held.keys == ["shift"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    assert brain.executor.held.keys == []
    assert [(e.kind, e.key) for e in backend.posted][-1] == ("key_up", "shift")


def test_planner_keeps_one_copy_of_the_active_request_and_names_a_switched_task():
    title = "Show the blue jacket\nKeep the price visible"
    brain, provider, _, _ = make(["task activate 3\n", 'done "ok"\n'])
    try:
        tasks = brain.tasks
        tasks.add(title)
        tasks.add(title)  # A distinct queued task must keep its own title.
        tasks.add("Other jacket")
        tasks.note("Compare the two prices", 3)
        tasks.done(tasks.add("Old task").id)
        assert asyncio.run(brain.run(title)).status == "done"
        first, second = [call["messages"][1].content for call in provider.calls]
        assert first.startswith(f"Task: {title}\nTasks:\n#1 [active]\n#2 [queued] {title}\n#3 [queued] Other jacket\n")
        assert first.count(title) == 2 and "Old task" not in first
        assert f"#1 [queued] {title}" in second and "#3 [active] Other jacket" in second
        assert "Notes: Compare the two prices" in second
        assert "#3 [active] Other jacket" in tasks.summary()
    finally:
        brain.tasks.close()


@pytest.mark.parametrize(
    "speech, show_history",
    [
        (["Show the blue jacket"], False),
        (["Show the blue jacket."], True),
        (["Show the blue jacket", "Actually, the green one"], True),
        (["Show the green jacket", "Show the blue jacket"], True),
    ],
)
def test_planner_skips_only_a_single_utterance_identical_to_the_task(speech, show_history):
    task = "Show the blue jacket"
    brain, provider, _, _ = make('done "ok"\n')
    try:
        for line in speech:
            brain.add_utterance(line)
        assert asyncio.run(brain.run(task)).status == "done"
        context = provider.calls[0]["messages"][1].content
        assert context.startswith(f"Task: {task}\n")
        if not show_history:
            assert context.count(task) == 1 and "User said" not in context
        else:
            assert "User said (latest last): " + " | ".join(speech) + "\n" in context
        assert brain.transcript == speech
    finally:
        brain.tasks.close()


def test_context_carries_held_modifiers_and_confirmed_commands():
    scripts = ["hold shift\nclick 5 5\n", 'release shift\ndone "ok"\n']
    brain, provider, backend, _ = make(scripts)
    result = asyncio.run(brain.run("select things"))
    assert result.status == "done" and result.turns == 2
    second_ctx = provider.calls[1]["messages"][1].content
    assert "Held modifiers: shift" in second_ctx
    # Held keys no longer need a confirmation: only sends, deletes, payments, credentials do.
    assert "click 5 5 (ok, simulated" in second_ctx and "would ask user" not in second_ctx
    assert "Mode: dry-run" in second_ctx
    assert brain.executor.held.describe() == "none"


def test_rejected_lines_feed_back_and_risky_commands_are_flagged():
    scripts = ["click 99999 1\n", 'type "pay now"\ndone "x"\n']
    decider = FakeDecider({"risk": 4})
    brain, provider, backend, _ = make(scripts, decider=decider)
    result = asyncio.run(brain.run("t"))
    ctx2 = provider.calls[1]["messages"][1].content
    assert "rejected 'click 99999 1'" in ctx2
    typed = [t for t in result.timings if t.command.startswith("type")][0]
    assert typed.extra["verdict"] == "confirm" and typed.extra["risk"] == 1.0
    assert "risk" in decider.calls[0]["questions"]


def test_live_mode_denies_unconfirmed_risky_action():
    brain, provider, backend, _ = make(['type "delete everything"\ndone "x"\n'], decider=FakeDecider({"risk": 4}))
    brain.cfg.dry_run = False
    brain.gate.live = True  # no confirm callback -> deny
    result = asyncio.run(brain.run("t"))
    assert backend.posted == []
    assert result.timings[0].extra["verdict"] == "deny"


def test_kill_switch_stops_run():
    brain, provider, backend, _ = make(["click 1 1\n" * 50], delay=0.01)

    async def go():
        async def kill():
            await asyncio.sleep(0.05)
            brain.killswitch.trigger("test")

        asyncio.create_task(kill())
        return await brain.run("t")

    result = asyncio.run(go())
    assert result.status == "stopped"
    assert len(result.timings) < 50


def test_step_done_verification_and_timing_table():
    brain, provider, backend, decider = make(['done "finished"\n'])
    result = asyncio.run(brain.run("t"))
    assert result.summary == "finished"
    assert any("step_done" in c["questions"] for c in decider.calls)
    table = timing_table(result.timings)
    assert "obs" in table and "done" in table


def test_no_commands_produces_feedback():
    brain, provider, backend, _ = make(["I think I should click.\n", 'done "ok"\n'])
    asyncio.run(brain.run("t"))
    assert "no valid command lines" in provider.calls[1]["messages"][1].content


def test_note_and_task_commands_update_store():
    brain, provider, backend, _ = make(['note "the button is blue"\ntask add "second job"\ndone "ok"\n'])
    asyncio.run(brain.run("first job"))
    titles = [t.title for t in brain.tasks.list()]
    assert titles == ["first job", "second job"]
    assert brain.tasks.notes() == ["the button is blue"]


def test_done_with_low_step_done_is_unverified_in_dry_run():
    brain, provider, backend, _ = make(['done "searched"\n'], decider=FakeDecider({"risk": 0, "step_done": 0.0}))
    result = asyncio.run(brain.run("t"))
    assert result.status == "unverified" and result.verified_p == 0.0
    assert "step_done p=0.00" in result.error and "dry-run" in result.error
    assert len(provider.calls) == 1


def clicks(backend):
    return [e for e in backend.posted if e.kind == "mouse_down"]


def test_early_step_done_ends_task_before_the_next_turn_acts():
    # The model would click again; step_done already sees the task complete.
    scripts = ["click 10 10\n", 'click 20 20\ndone "x"\n']
    decider = FakeDecider({"risk": 0, "step_done": 0.9}, delay_s=0.05)
    brain, provider, backend, _ = make(scripts, decider=decider, app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and result.verified_p == 0.9 and result.turns == 1
    assert "step_done" in result.summary
    # The second turn streamed (overlapped) but its click was held, then dropped.
    assert len(provider.calls) == 2
    assert len(clicks(backend)) == 1
    assert [t.command for t in result.timings] == ["click 10 10"]


def test_early_step_done_below_threshold_lets_the_turn_act():
    scripts = ["click 10 10\n", 'click 20 20\ndone "x"\n']
    decider = FakeDecider({"risk": 0, "step_done": 0.6}, delay_s=0.05)
    brain, provider, backend, _ = make(scripts, decider=decider, app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and result.turns == 2 and result.summary == "x"
    assert len(clicks(backend)) == 2


def test_early_step_done_is_off_in_dry_run_and_when_disabled():
    scripts = ["click 10 10\n", 'done "x"\n']
    for dry, thr in ((True, 0.8), (False, None)):
        brain, provider, backend, decider = make(scripts, app_response_timeout_s=0.05, early_done_threshold=thr)
        brain.cfg.dry_run = dry
        result = asyncio.run(brain.run("t"))
        assert result.turns == 2 and result.summary == "x"


def test_small_changes_never_trigger_needs_replan():
    brain, *_ = make(['done "x"\n'])
    f = Frame(b"", 1000, 500, 0.0)
    f.meta["changed_rect"] = []
    assert brain._small_change(f)
    f.meta["changed_rect"] = [0, 0, 50, 50]
    assert brain._small_change(f)
    f.meta["changed_rect"] = [0, 0, 400, 300]
    assert not brain._small_change(f)
    f.meta["changed_rect"] = "junk"
    assert not brain._small_change(f)
    # No region and nothing to compare with: the change counts.
    del f.meta["changed_rect"]
    assert not brain._small_change(f)


def _jpeg(w=640, h=360, box=None):
    from io import BytesIO

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (w, h), (240, 240, 240))
    if box:
        ImageDraw.Draw(img).rectangle(box, fill=(20, 20, 20))
    out = BytesIO()
    img.save(out, "JPEG", quality=80)
    return Frame(out.getvalue(), w, h, 0.0)


def _light_dialog(w, h, k, dialog=True):
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    if not dialog:
        out = BytesIO()
        img.save(out, "JPEG", quality=80)
        return Frame(out.getvalue(), w, h, 0.0)
    d.rounded_rectangle([340 * k, 198 * k, 940 * k, 522 * k], radius=18 * k, fill="#f6f6f6", outline="#ccc")
    try:
        font, small = ImageFont.load_default(size=18 * k), ImageFont.load_default(size=15 * k)
    except TypeError:
        font = small = ImageFont.load_default()
    d.text((380 * k, 245 * k), "Save changes?", fill="#222", font=font)
    d.text((710 * k, 465 * k), "Cancel         Save", fill="#222", font=small)
    out = BytesIO()
    img.save(out, "JPEG", quality=80)
    return Frame(out.getvalue(), w, h, 0.0)


def test_a_client_without_regions_gets_the_change_measured_from_the_pixels():
    # The Rust clients send no changed_rect and, full screen, no window count
    # (16 Dec ThinkPad test). A caret-sized change is small; a dialog-sized
    # one or a whole new screen at the same size still asks needs_replan.
    from freefall.brain.loop import changed_rect

    brain, *_ = make(['done "x"\n'])
    base = _jpeg()
    assert changed_rect(base, _jpeg()) == []
    assert brain._small_change(_jpeg(), base)
    assert brain._small_change(_jpeg(box=(100, 100, 108, 116)), base)  # a caret
    dialog = _jpeg(box=(200, 120, 440, 240))
    rect = changed_rect(base, dialog)
    assert rect and rect[2] >= 230 and rect[3] >= 110
    assert not brain._small_change(dialog, base)
    assert not brain._small_change(_jpeg(box=(0, 0, 639, 359)), base)
    # Private captures keep the window count check and the same measurement.
    for fr in (base, dialog):
        fr.meta["windows"] = 1
    assert not brain._small_change(dialog, base)
    # A light confirmation dialog at higher resolutions (Codex recheck).
    for w, h in ((1280, 720), (1600, 900), (1920, 1080), (2560, 1440)):
        k = w / 1920
        plain, light = _light_dialog(w, h, k, dialog=False), _light_dialog(w, h, k)
        assert changed_rect(plain, _light_dialog(w, h, k, dialog=False)) == []
        assert not brain._small_change(light, plain), (w, h)
        assert brain._small_change(_jpeg(w, h, box=(100, 100, 100 + 8 * k, 100 + 16 * k)), _jpeg(w, h)), (w, h)
    # Undecodable frames count as a large change.
    assert not brain._small_change(Frame(b"junk", 640, 360, 1.0), base)


def test_only_a_real_takeover_is_reported_as_the_user_interrupting():
    brain, *_ = make(['done "x"\n'])
    for reason, said in (("needs_replan", False), ("command rejected", False), ("user key", True)):
        brain.feedback.clear()
        brain.interrupt(reason)
        assert brain._interrupt_reason == reason
        assert brain._interrupt_reason.startswith("user") is said


def test_a_new_window_is_never_a_small_change():
    brain, *_ = make(['done "x"\n'])
    base = Frame(b"", 1000, 500, 0.0)
    base.meta["windows"] = 1
    f = Frame(b"", 1000, 500, 1.0)
    f.meta.update(changed_rect=[10, 10, 40, 20], windows=1)
    assert brain._small_change(f, base)
    f.meta["windows"] = 2  # a small dialog opened
    assert not brain._small_change(f, base)
    g = Frame(b"", 1000, 560, 1.0)  # the captured area grew
    g.meta.update(changed_rect=[10, 10, 40, 20], windows=1)
    assert not brain._small_change(g, base)


def test_done_with_low_step_done_keeps_going_in_live_mode():
    scripts = ['done "too early"\n', 'done "really done"\n']
    brain, provider, backend, _ = make(scripts, decider=FakeDecider({"risk": 0, "step_done": 0.1}), max_turns=2)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert len(provider.calls) == 2
    assert "not done yet" in provider.calls[1]["messages"][1].content
    assert result.status == "unverified" and "no turns left" in result.error


def test_step_done_timeout_does_not_report_success_or_repeat_an_action():
    class TimeoutDecider(FakeDecider):
        async def decide(self, questions, **kwargs):
            if questions[0].name == "step_done":
                raise TimeoutError("offline test")
            return await super().decide(questions, **kwargs)

    brain, provider, backend, _ = make(
        'click 10 10\ndone "selected"\n',
        decider=TimeoutDecider({"risk": 0}),
        dry_run=False,
        app_response_timeout_s=0.01,
    )
    result = asyncio.run(brain.run("select the row"))
    assert result.status == "unverified" and result.verified_p is None
    assert result.summary == "selected" and "step_done" in result.error
    assert len(provider.calls) == 1 and len(clicks(backend)) == 1


def test_missing_step_done_probability_is_unverified():
    from freefall.decide.base import Answer

    class NoProbability(FakeDecider):
        async def decide(self, questions, **kwargs):
            return [Answer("step_done", "predicate")]

    brain, *_ = make('done "ready"\n', decider=NoProbability(), dry_run=False)
    result = asyncio.run(brain.run("check the label"))
    assert result.status == "unverified" and result.verified_p is None


def test_missing_verifier_preserves_dry_run_and_explicit_opt_out():
    for options in ({"dry_run": True}, {"dry_run": False, "verify_done": False}):
        brain, *_ = make('done "ready"\n', **options)
        brain.decider = None
        result = asyncio.run(brain.run("check the label"))
        assert result.status == "done" and result.verified_p is None


def test_a_question_to_the_user_ends_the_run_instead_of_asking_again():
    """#94: the prompt says "If you need the user, use say". A turn that only
    asks must hand over to the user, not start another turn on the same
    screen and ask the same question again until max_turns."""
    question = 'say "Should I search YouTube or Google?"\n'
    brain, provider, backend, _ = make(question, max_turns=6, dry_run=False, app_response_timeout_s=0.01)
    result = asyncio.run(brain.run("search for news"))
    assert result.status == "asked" and result.turns == 1
    assert result.summary == "Should I search YouTube or Google?"
    assert len(provider.calls) == 1


def test_saying_while_acting_or_waiting_is_not_a_question():
    # Narration with an action, or with a wait for the page, keeps the run going.
    for turn in ('say "Opening Chrome"\npress cmd+space\n', 'say "Waiting for the page"\nwait 100\n'):
        brain, provider, _, _ = make(
            [turn, 'done "ok"\n'], dry_run=False, app_response_timeout_s=0.01, early_done_threshold=None
        )
        result = asyncio.run(brain.run("open chrome"))
        assert result.status == "done" and result.turns == 2, turn


def test_saying_while_drawing_is_not_a_question():
    # A say with a drawing shows the user something; the run keeps going.
    brain, provider, _, _ = make(
        ['circle 40 18 12\nsay "This is the button"\n', 'done "ok"\n'],
        dry_run=False,
        app_response_timeout_s=0.01,
        early_done_threshold=None,
    )
    result = asyncio.run(brain.run("show me the button"))
    assert result.status == "done" and result.turns == 2


def test_a_question_after_some_work_still_hands_over():
    scripts = ["click 10 10\n", 'note "two results"\nsay "Which of the two results do you want?"\n']
    brain, provider, _, _ = make(
        scripts,
        decider=FakeDecider({"risk": 0, "step_done": 0.1}),
        max_turns=6,
        dry_run=False,
        app_response_timeout_s=0.01,
    )
    result = asyncio.run(brain.run("open the result"))
    assert result.status == "asked" and result.turns == 2 and len(provider.calls) == 2


def _live(script, decider=None, **cfg):
    return make(
        script,
        decider=decider or FakeDecider({"risk": 0, "step_done": 0.1}),
        dry_run=False,
        app_response_timeout_s=0.01,
        **{"max_turns": 6, **cfg},
    )


def _clicks(backend):
    return sum(e.kind == "mouse_down" for e in backend.posted)


def test_the_same_actions_three_turns_running_stop_the_run():
    """#95: a click that does nothing used to be posted every turn until max_turns."""
    brain, provider, backend, _ = _live("click 746 519\n")
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3
    assert len(provider.calls) == 3 and _clicks(backend) == 2  # the third copy never ran
    assert "click 746 519" in result.error
    # The model was told before its third turn.
    assert "exactly the same actions as last turn: click 746 519" in provider.calls[2]["messages"][1].content


def test_doing_something_different_after_the_warning_continues():
    scripts = ["click 746 519\n", "click 746 519\n", "click 100 200\n", 'done "opened"\n']
    brain, provider, backend, _ = _live(
        scripts, decider=FakeDecider({"risk": 0, "step_done": 0.9}), early_done_threshold=None
    )
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "done" and result.turns == 4 and _clicks(backend) == 3


def test_a_repeated_line_is_skipped_but_the_rest_of_the_turn_runs():
    scripts = ["click 746 519\n", "click 746 519\n", 'click 746 519\ntype "cats"\n', 'done "searched"\n']
    brain, provider, backend, _ = _live(
        scripts, decider=FakeDecider({"risk": 0, "step_done": 0.9}), early_done_threshold=None
    )
    result = asyncio.run(brain.run("search cats"))
    assert result.status == "done" and _clicks(backend) == 2
    assert any(e.kind == "unicode" for e in backend.posted)
    assert "click 746 519 (skipped: the same action already ran" in provider.calls[3]["messages"][1].content


def _screen_moves_after_each_action(brain):
    run = brain.executor.execute

    async def execute(cmd, frame):
        res = await run(cmd, frame)
        # The screen moved: a new, changed frame arrives after each action. It
        # reuses the last frame's time, as a coarse clock (Windows) can: the
        # guard must not depend on timestamps to see the change.
        brain.ring.push(
            Frame(b"\xff\xd8moved" + bytes([brain.ring.seq]), 1280, 831, brain.ring.newest().t, display=DISPLAY)
        )
        return res

    brain.executor.execute = execute


def test_scrolling_that_moves_the_screen_is_not_stuck():
    brain, provider, backend, _ = _live("scroll 640 400 0 500\n", max_turns=5)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("find the pricing table"))
    assert result.status == "max_turns" and result.turns == 5


def test_the_same_click_that_keeps_changing_the_screen_is_not_stuck():
    """A wizard's Next button sits in the same place on every page: clicking it
    again is progress as long as each click changes the screen."""
    brain, provider, backend, _ = _live("click 900 700\n", max_turns=5)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("finish the setup wizard"))
    assert result.status == "max_turns" and result.turns == 5 and _clicks(backend) == 5
    assert not any("exactly the same actions" in c["messages"][1].content for c in provider.calls)


def test_the_same_click_stops_once_the_screen_stops_changing():
    """The wizard's last page: Next no longer changes anything, so the
    following repeats count and the run ends as stuck."""
    brain, provider, backend, _ = _live("click 900 700\n", max_turns=8)
    run = brain.executor.execute
    pages = iter(range(2))  # the first two clicks turn a page, later ones do nothing

    async def execute(cmd, frame):
        res = await run(cmd, frame)
        if next(pages, None) is not None:
            brain.ring.push(
                Frame(b"\xff\xd8page" + bytes([brain.ring.seq]), 1280, 831, brain.ring.newest().t, display=DISPLAY)
            )
        return res

    brain.executor.execute = execute
    result = asyncio.run(brain.run("finish the setup wizard"))
    # Clicks 1-2 turn pages, click 3 changes nothing (warned), the 4th copy is skipped.
    assert result.status == "stuck" and result.turns == 4 and _clicks(backend) == 3
    assert "exactly the same actions as last turn: click 900 700" in provider.calls[3]["messages"][1].content
    assert not any("exactly the same actions" in c["messages"][1].content for c in provider.calls[:3])


def test_scrolling_that_changes_nothing_is_stuck():
    brain, provider, backend, _ = _live("scroll 640 400 0 500\n")
    result = asyncio.run(brain.run("find the pricing table"))
    assert result.status == "stuck" and result.turns == 3


class Acking(Executor):
    """A client that confirms every system line, as WireSink does."""

    async def execute(self, cmd, frame):
        res = await super().execute(cmd, frame)
        res.acked = res.error is None and cmd.verb in ("volume", "media", "bluetooth", "wifi")
        return res


def acking(brain, backend):
    brain.executor = Acking(backend, brain.clock, brain.killswitch)


def test_done_after_confirmed_system_actions_only_skips_the_screen_check():
    # 17 Dec: "turn the music lower" ran volume -10 twice after step_done
    # scored the unchanged screen p=0.01. Nothing on screen shows a volume or
    # music change, so a confirmed one ends the task without a screenshot check.
    decider = FakeDecider({"risk": 0, "step_done": 0.01})
    brain, provider, backend, _ = make(['volume -10\nmedia play\ndone "quieter"\n'], decider=decider)
    acking(brain, backend)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("turn the music lower"))
    assert result.status == "done" and result.summary == "quieter"
    assert result.verified_p is None
    assert len(provider.calls) == 1
    assert not any("step_done" in c["questions"] for c in decider.calls)


def test_a_failed_system_action_is_still_checked():
    class Failing(Acking):
        async def execute(self, cmd, frame):
            res = await super().execute(cmd, frame)
            if cmd.verb == "volume":
                res.error = "no acknowledgement"
            return res

    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain, provider, backend, _ = make(['volume -10\ndone "quieter"\n'], decider=decider)
    brain.executor = Failing(backend, brain.clock, brain.killswitch)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("turn the music lower"))
    assert result.status != "done" and not brain._off_screen_ok


def test_a_screen_action_beside_a_system_action_is_still_checked():
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain, provider, backend, _ = make(['click 10 10\nvolume -10\ndone "ok"\n'], decider=decider)
    acking(brain, backend)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and result.verified_p == 0.9
    assert any("step_done" in c["questions"] for c in decider.calls)


def test_the_trust_does_not_carry_into_the_next_task():
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain, provider, backend, _ = make(['volume -10\ndone "a"\n', 'done "b"\n'], decider=decider)
    acking(brain, backend)
    brain.cfg.dry_run = False
    asyncio.run(brain.run("first"))
    assert not any("step_done" in c["questions"] for c in decider.calls)
    result = asyncio.run(brain.run("second"))
    assert result.verified_p == 0.9


def test_a_system_line_no_client_confirmed_is_still_checked():
    # The terminal runner's local executor treats system lines as no-ops:
    # nothing changed, so nothing may be trusted.
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain, provider, _, _ = make(['volume -10\ndone "quieter"\n'], decider=decider)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("turn the music lower"))
    assert result.verified_p == 0.9
    assert any("step_done" in c["questions"] for c in decider.calls)


def test_a_task_the_commands_cannot_do_ends_with_one_sentence_and_no_done():
    # 18 Dec, Sergio's spoken test: the planner said it could not pick an
    # artist and wrote done; the screen check scored that p=0.00 and it went
    # round six turns (20 s) to the turn limit. The prompt now asks for the
    # sentence alone, which ends the run in one turn like a question does.
    from freefall.brain.prompt import system_prompt

    rules = system_prompt()
    assert "cannot do the task" in rules and "Do not write done" in rules
    brain, provider, backend, _ = make(
        'say "I can\'t dim the lights with these controls."\n', max_turns=6, dry_run=False, app_response_timeout_s=0.01
    )
    result = asyncio.run(brain.run("dim the lights"))
    assert result.status == "asked" and result.turns == 1 and len(provider.calls) == 1


class NoTarget(Executor):
    """A full-screen background client: `open` works, input has no app to go to."""

    def __init__(self, *a):
        super().__init__(*a)
        self.ran = []

    async def execute(self, cmd, frame):
        res = await super().execute(cmd, frame)
        self.ran.append(cmd.raw)
        if cmd.verb in ("click", "press", "type"):
            res.error = "no_target_app: no app is receiving input yet"
        return res


def test_input_with_no_app_to_go_to_stops_after_two_turns_and_opens_no_second_window():
    # 18 Dec, Sergio's spoken test: "close all Brave windows" ran six turns
    # over 23 s; every key press failed with no_target_app and each turn's
    # open "Brave" made another window.
    turn = 'open "Brave"\nkey ctrl+shift+q\n'
    decider = FakeDecider({"risk": 0, "step_done": 0.0})
    brain, provider, backend, _ = make(
        [turn] * 6, decider=decider, max_turns=6, dry_run=False, app_response_timeout_s=0.01
    )
    brain.executor = NoTarget(backend, brain.clock, brain.killswitch)
    brain.stops_on_refused_line = False  # as in a client session (WireSink)
    result = asyncio.run(brain.run("close all Brave windows"))
    assert result.status == "stuck" and result.turns == 2 and "no_target_app" in result.error
    assert brain.executor.ran.count('open "Brave"') == 1
    assert any("already opened it" in line for line in brain.confirmed)


def test_a_done_written_beside_input_that_reached_no_app_is_not_believed():
    turn = 'key ctrl+w\ndone "Closed the window."\n'
    decider = FakeDecider({"risk": 0, "step_done": 0.9})
    brain, provider, backend, _ = make([turn] * 6, decider=decider, max_turns=6, dry_run=False)
    brain.executor = NoTarget(backend, brain.clock, brain.killswitch)
    brain.stops_on_refused_line = False  # as in a client session (WireSink)
    result = asyncio.run(brain.run("close that window"))
    assert result.status == "stuck" and result.turns == 2
