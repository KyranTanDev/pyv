import asyncio
from pyv import assume, invariant

result = ""


async def _call() -> str:
    await asyncio.sleep(5)
    return "answered"


@assume.max_calls(1)
async def slow() -> None:
    global result
    try:
        result = await asyncio.wait_for(_call(), timeout=1)
    except TimeoutError:
        result = "timed out"


@invariant
def never_times_out() -> bool:
    return result != "timed out"
