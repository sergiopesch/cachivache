"""Exercise the actual stage with fictional cards on an isolated display."""

import argparse
import statistics
import time
from threading import Event

from cachivache_desktop.stage_window import Adw, GLib, StageWindow
from gi.repository import Gio


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("No response from the stage")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def card(kind, title, **data):
    return dict(type="card", v=1, id=kind, kind=kind, state="ready", private=True, title=title, data=data, actions=[])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--narrow", action="store_true")
    parser.add_argument("--timings-only", action="store_true", help="Skip layout assertions on the baseline")
    args = parser.parse_args()
    app = Adw.Application(application_id="org.example.StageCheck", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register()
    actions = []
    stage = StageWindow(app, lambda *event: actions.append(event), lambda *_: None)
    if args.narrow:
        stage.window.set_default_size(375, 700)
    wait_for(lambda: stage.state.loaded and not stage.view.is_loading())

    def evaluate(script):
        replies = []

        def finish(view, result, *_):
            replies.append(view.evaluate_javascript_finish(result).to_boolean())

        stage.view.evaluate_javascript(script, -1, None, None, None, finish, None)
        wait_for(lambda: replies)
        return replies[0]

    def show(message):
        start = time.monotonic()
        stage.show(message)
        wait_for(lambda: message["id"] not in stage.state.arrived)
        return (time.monotonic() - start) * 1000

    track = card(
        "info",
        "Tide",
        variant="now_playing",
        track="Tide",
        artists=["Ada Lake"],
        album="Low Sun",
        status="Playing",
        source="Spotify",
    )
    volume = card("system", "Volume changed", what="volume", to="30%", undoable=True)
    volume["data"]["from"] = "40%"
    volume["actions"].append({"id": "undo", "label": "Undo"})
    hours = [
        dict(t=f"{hour}:00", icon=icon, temp_c=temp)
        for hour, (icon, temp) in enumerate(
            zip(("rain", "rain", "cloud", "sun", "sun", "moon"), (12, 12, 13, 14, 13, 11), strict=True), 14
        )
    ]
    forecast = card(
        "info",
        "Weather in London",
        variant="weather",
        place="London",
        now=dict(temp_c=12, summary="Light rain", icon="rain"),
        hours=hours,
    )
    forecast["id"] = "forecast"
    for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
        Adw.StyleManager.get_default().set_color_scheme(scheme)
        dark = scheme == Adw.ColorScheme.FORCE_DARK
        show(track)
        wait_for(lambda dark=dark: evaluate("matchMedia('(prefers-color-scheme: dark)').matches") == dark)
        if not args.timings_only:
            assert evaluate(
                "Math.abs(document.querySelector('#focus').getBoundingClientRect().x + "
                "document.querySelector('#focus').clientWidth / 2 - innerWidth / 2) < 2"
            )
        show(volume)
        show(forecast)
        if not args.timings_only:
            axis, start = ("bottom", "top") if args.narrow else ("right", "left")
            assert evaluate(
                f"document.querySelector('#focus').getBoundingClientRect().{axis} < "
                f"document.querySelector('#rail').getBoundingClientRect().{start}"
            )
            assert evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert evaluate("document.querySelectorAll('article[data-private=true]').length === 3")
        assert evaluate("!!document.querySelector('#rail .cc-action')")
        samples = []
        for i in range(35):
            forecast["data"]["now"]["temp_c"] = 12 + i % 2
            samples.append(show(forecast))
        times = sorted(samples[5:])
        print(f"{scheme.value_nick} n=30 median={statistics.median(times):.1f} ms p95={times[28]:.1f} ms")
        evaluate("document.querySelector('#focus .cc-close').click(); true")
        wait_for(lambda: bool(actions))
        assert actions.pop() == ("forecast", "dismiss")
        stage.show({"type": "dismiss", "v": 1, "id": "forecast"})
        wait_for(lambda: evaluate("document.querySelector('#focus article')?.dataset.cardId === 'system'"))
        cleared = Event()
        stage.mask(cleared.set)
        wait_for(cleared.is_set)
        assert not stage.window.get_visible()
        assert evaluate("document.querySelectorAll('article').length === 0")
    stage.window.destroy()


if __name__ == "__main__":
    main()
