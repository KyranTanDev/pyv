import asyncio
from pyv import assume, invariant

count = 0
finished = False


async def _bump() -> None:
    global count
    seen = count
    await asyncio.sleep(0)
    count = seen + 1


@assume.max_calls(1)
async def fan_out() -> None:
    global finished
    await asyncio.gather(_bump(), _bump())
    finished = True


@invariant
def counts_both() -> bool:
    return not finished or count == 2
