import asyncio
from pathlib import Path

import pytest

from foundation.infrastructure.children import MemoryBudget, run_child

pytestmark = pytest.mark.anyio


async def test_children_wait_for_memory_in_order() -> None:
    budget, started = MemoryBudget(1000), []
    free = asyncio.Event()

    async def work(name: str, mb: int, until: asyncio.Event | None = None) -> None:
        async with budget.reserve(mb):
            started.append(name)
            if until:
                await until.wait()

    tasks = [asyncio.create_task(work("a", 600, free))]
    await asyncio.sleep(0)
    tasks += [asyncio.create_task(work("large", 900)), asyncio.create_task(work("small", 100))]
    await asyncio.sleep(0.01)
    assert started == ["a"]  # The small one would fit, but the large one came first.
    free.set()
    await asyncio.gather(*tasks)
    assert started == ["a", "large", "small"]


async def test_memory_comes_back_after_errors_and_cancelling() -> None:
    budget = MemoryBudget(100)
    with pytest.raises(RuntimeError):
        async with budget.reserve(100):
            raise RuntimeError
    async with budget.reserve(100):
        waiting = asyncio.create_task(budget.reserve(100).__aenter__())
        await asyncio.sleep(0.01)
        waiting.cancel()
    async with asyncio.timeout(1), budget.reserve(100):
        pass
    with pytest.raises(ValueError):
        async with budget.reserve(101):
            pass


async def test_a_child_is_stopped_and_sees_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_APP_PASSWORD", "secret")
    program = tmp_path / "child.py"
    program.write_text("import os, sys; print(sorted(os.environ), sys.argv[1], sys.stdin.read())")
    ended = await run_child(program, "x", data=b"input", seconds=20, memory_mb=100)
    assert ended.code == 0 and b"PASSWORD" not in ended.output and b"x input" in ended.output
    program.write_text("import time; time.sleep(60)")
    stopped = await run_child(program, data=b"", seconds=0.5, memory_mb=100)
    assert stopped.code is None and not stopped.killed
