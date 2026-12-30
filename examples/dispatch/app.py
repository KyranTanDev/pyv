from store import Store

store = Store()
jobs = []


async def dispatch(conversation, call):
    key = f"dispatch:{conversation}:{call}"
    if not await store.set_if_absent(key, "1"):
        return
    jobs.append(call)
