"""Starts child processes for hostile or heavy work. All of them share one memory budget, so that many
customers at once cannot use more memory than the worker's container has. Each program limits its own memory."""

from __future__ import annotations

import asyncio
import sys
from asyncio.subprocess import PIPE
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakKeyDictionary

BUDGET_MB = 1800  # The worker itself needs about 700 MB of its 3 GB.


@dataclass(frozen=True)
class Ended:
    output: bytes
    errors: bytes
    code: int | None  # None if it was stopped because it took too long

    @property
    def killed(self) -> bool:
        """By a signal, which is how the system enforces most limits."""
        return self.code is not None and self.code < 0


class MemoryBudget:
    def __init__(self, total_mb: int):
        self._total = self._left = total_mb
        self._turn, self._changed = asyncio.Lock(), asyncio.Condition()

    @asynccontextmanager
    async def reserve(self, mb: int) -> AsyncIterator[None]:
        if mb > self._total:
            raise ValueError("This child needs more than the whole budget")
        async with self._turn, self._changed:  # In order of arrival, so small children cannot starve a large one.
            await self._changed.wait_for(lambda: self._left >= mb)
            self._left -= mb
        try:
            yield
        finally:
            self._left += mb
            async with self._changed:
                self._changed.notify_all()


_budgets: WeakKeyDictionary[asyncio.AbstractEventLoop, MemoryBudget] = WeakKeyDictionary()


async def run_child(
    program: Path, *arguments: str, data: bytes, seconds: float, memory_mb: int, env: Mapping[str, str] | None = None
) -> Ended:
    """Waiting for memory does not count as time."""
    budget = _budgets.setdefault(asyncio.get_running_loop(), MemoryBudget(BUDGET_MB))
    async with budget.reserve(memory_mb):
        # An empty environment and isolated mode: the child sees no passwords and no local modules.
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(program), *arguments, stdin=PIPE, stdout=PIPE, stderr=PIPE, env=dict(env or {})
        )
        try:
            async with asyncio.timeout(seconds):
                output, errors = await child.communicate(data)
            return Ended(output, errors, child.returncode)
        except TimeoutError:
            return Ended(b"", b"", None)
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
