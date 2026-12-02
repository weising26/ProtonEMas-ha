"""Paces e.BOX charging-current changes the way the app does.

The charger cloud answers "Failed" to a new setLoadBalance while it is still handling the
previous one (seen 2026-12-02: refusals 10-20 s after a change that went through). The app
avoids that by blocking its page for up to 10 s after each change, until the charger answers.
Here: one change at a time, at least `interval` seconds apart; values asked for in between
collapse to the latest; a value equal to the present setting is not sent; a refusal is retried
once after `interval`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time

_LOGGER = logging.getLogger(__name__)


class CurrentPacer:
    def __init__(
        self,
        interval: float,
        *,
        retry_on: type[BaseException] | tuple[type[BaseException], ...] = Exception,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval = interval
        self._retry_on = retry_on
        self._sleep = sleep
        self._clock = clock
        self._target: int | None = None
        self._sent_at: float | None = None

    async def _wait_turn(self) -> None:
        if self._sent_at is not None:
            wait = self._sent_at + self._interval - self._clock()
            if wait > 0:
                await self._sleep(wait)

    async def set(
        self,
        current: int,
        send: Callable[[int], Awaitable[None]],
        present: Callable[[], int | None],
    ) -> bool:
        """Send `current` when its turn comes. True if it was sent and accepted.

        False when a newer value replaced it while waiting, or the charger already has it.
        A second refusal is raised.
        """
        self._target = current
        await self._wait_turn()
        if self._target != current:
            return False
        if present() == current:
            _LOGGER.debug("e.BOX charging current already %s A, not sent", current)
            return False
        for attempt in (1, 2):
            self._sent_at = self._clock()
            try:
                await send(current)
                return True
            except self._retry_on as err:
                if attempt == 2:
                    raise
                _LOGGER.info(
                    "e.BOX charging current %s A refused (%s); trying again in %s s",
                    current, err, self._interval,
                )
            await self._wait_turn()
            if self._target != current:
                return False
        return False
