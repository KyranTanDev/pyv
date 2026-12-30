import asyncio
from pyv import invariant

count = 0
started = 0
finished = 0


async def increment() -> None:
    global count, started, finished
    if started == 2:
        return
    started += 1
    seen = count
    await asyncio.sleep(0)   # another request can run here
    count = seen + 1
    finished += 1


@invariant
def counts_every_increment() -> bool:
    return count == finished
