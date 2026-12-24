"""Runs a function on hostile or very large input in a child process, which can be stopped. A thread cannot."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from foundation.domain.errors import InvalidInput

from .children import run_child

CHILD = Path(__file__).with_name("limited_child.py")
MEMORY_MB = 400  # as in the program


class LimitedProcess:
    def __init__(self, seconds: int = 30):
        self._seconds = seconds

    async def run(self, function: str, argument: object) -> Any:
        """Call `package.module:function` with one JSON value and return its JSON result.

        Raises InvalidInput if the function does, or if the input needs too much time or memory."""
        data = await asyncio.to_thread(lambda: json.dumps(argument).encode())
        # The child limits its own processor time.
        ended = await run_child(
            CHILD, function, str(self._seconds), data=data, seconds=self._seconds * 2, memory_mb=MEMORY_MB
        )
        if ended.code != 0:
            raise InvalidInput(f"This needs more than {self._seconds} seconds or too much memory. Try a smaller part.")
        result = await asyncio.to_thread(json.loads, ended.output)
        if "crash" in result:
            raise RuntimeError(f"{function} failed with {result['crash']}")
        if "refused" in result:
            raise InvalidInput(result["refused"])
        return result["value"]
