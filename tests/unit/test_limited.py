import pytest

from foundation.domain.errors import InvalidInput
from foundation.infrastructure.limited import LimitedProcess

pytestmark = pytest.mark.anyio


async def test_results_and_refusals_come_back() -> None:
    process = LimitedProcess()
    assert await process.run("json:loads", "[1, 2]") == [1, 2]
    with pytest.raises(InvalidInput, match="easy to guess"):
        await process.run("foundation.domain.identity:check_password", "aaaaaaaaaaaaaaa")
    with pytest.raises(RuntimeError, match="failed with JSONDecodeError"):
        await process.run("json:loads", "private text")


async def test_endless_work_is_stopped() -> None:
    with pytest.raises(InvalidInput, match="more than 1 seconds"):
        await LimitedProcess(seconds=1).run("fractions:Fraction", "1e300000000")
