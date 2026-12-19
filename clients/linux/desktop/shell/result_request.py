"""Offline prototype. Route an embedded stage's one-use reveal to Shell."""

from collections.abc import Callable

from cachivache_desktop.stage_page import PageState

from .reveal_sender import RevealSender


class ShellPageState(PageState):
    def __init__(self, clock: Callable[[], float], sender: RevealSender):
        super().__init__(clock, embedded=True)
        self._sender = sender
        self._deliver: Callable[[], None] | None = None

    def from_brain(self, msg: dict) -> list[tuple]:
        previous = self.latest_acceptance_us
        effects = super().from_brain(msg)
        if self.latest_acceptance_us > previous:
            # Reserve on a fresh Working mark. A helper that connects
            # later must not inherit a request, even for the same card.
            self._deliver = self._sender.queue()
        return effects

    def from_page(self, raw: str, *, mapped=False) -> list[tuple]:
        effects = super().from_page(raw, mapped=mapped)
        # PageState checks the card, current paint, request and deadline.
        # Leave the result unread in the tray even when Shell is absent.
        for i, effect in enumerate(effects):
            if effect == ("present", True):
                effects[i] = ("present", False)
                deliver, self._deliver = self._deliver, None
                if deliver is not None:
                    deliver()
        return effects

    def mask(self) -> list[tuple]:
        # Also covers close and stage link disconnect.
        self._deliver = None
        return super().mask()

    def gone(self) -> list[tuple]:
        self._deliver = None
        return super().gone()
