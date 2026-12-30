class PyvError(Exception):
    """Any error pyv raises on purpose."""


class PyvPythonError(PyvError):
    """The Python file can't be read as a model."""


class PyvUnsupportedError(PyvError):
    """The file uses something pyv can't handle yet."""


class PyvIncompleteError(PyvError):
    """The search stopped before it had seen every state."""


NO_PROCESS = (
    "pyv can't check code that starts a process (multiprocessing, os.fork): what the process "
    "does is outside the state pyv keeps. Hand the model a stand-in for it: a function that "
    "does the process's work in the call, or pyv.environment(...) in a model with async actions"
)
