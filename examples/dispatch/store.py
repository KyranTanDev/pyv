class Store:
    """A stand-in for a key-value server."""

    def __init__(self):
        self.keys = {}

    async def set_if_absent(self, key, value):
        if key in self.keys:
            return False
        self.keys[key] = value
        return True

    async def exists(self, key):
        return key in self.keys
