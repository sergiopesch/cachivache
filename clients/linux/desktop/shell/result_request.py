"""Offline prototype. Route an embedded stage's one-use reveal to Shell."""

from collections.abc import Callable

from cachivache_desktop.stage_page import PageState

from .reveal_sender import RevealSender


class ShellPageState(PageState):
    def __init__(self, clock: Callable[[], float], sender: RevealSender):
        super().__init__(clock, embedded=True)
        self._sender = sender
        self._requested: str | None = None
        self._deliver: Callable[[], None] | None = None

    def from_brain(self, msg: dict) -> list[tuple]:
        previous = self.latest_acceptance_us
        effects = super().from_brain(msg)
        if self.latest_acceptance_us > previous:
            # Reserve on a fresh Working mark. A helper that connects
            # later must not inherit a request, even for the same card.
            if self._requested is not None:
                self.stop()
            self._requested = msg["id"]
            self._deliver = self._sender.queue()
        else:
            self._check_retired()
        return effects

    def from_page(self, raw: str, *, mapped=False) -> list[tuple]:
        effects = super().from_page(raw, mapped=mapped)
        self._check_retired()
        # PageState checks the card, current paint, request and deadline.
        # Leave the result unread in the tray even when Shell is absent.
        for i, effect in enumerate(effects):
            if effect == ("present", True):
                effects[i] = ("present", False)
                deliver, self._deliver = self._deliver, None
                if deliver is not None:
                    deliver()
        return effects

    def _check_retired(self) -> None:
        # Dismiss and eviction can remove just one card from the rail.
        if self._requested is not None and self._requested not in self.live:
            self.stop()

    def stop(self, *, mask: bool = False) -> None:
        self._requested = self._deliver = None
        self._sender.interrupt(mask=mask)

    def mask(self) -> list[tuple]:
        # Also covers close and stage link disconnect.
        effects = super().mask()
        self.stop(mask=True)
        return effects

    def gone(self) -> list[tuple]:
        effects = super().gone()
        self.stop()
        return effects
