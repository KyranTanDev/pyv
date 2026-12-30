import pyv
from pyv import assume, invariant

import app
from store import Store

store = pyv.environment(Store(), name="store")
pyv.bind(app, store=store)
in_flight = 0


@assume.max_calls(2)
async def deliver() -> None:
    global in_flight
    in_flight += 1
    try:
        await app.dispatch("c1", "t1")
    finally:
        in_flight -= 1


@invariant
def claim_is_never_stranded() -> bool:
    claimed = pyv.peek(store.exists("dispatch:c1:t1"))
    return in_flight > 0 or not claimed or "t1" in app.jobs
