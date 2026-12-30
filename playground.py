"""A small library to try pyv on: books move between a shelf and two members.

Run it from this folder:

    uv run pyv playground.py   # tries every order of calls, with small values

The numbered "TRY" notes at the bottom each break one thing so you can see what is reported.
"""

import enum

from pyv import always, assume, invariant, leads_to

# ---------------------------------------------------------------------------
# STATE: every module-level variable. pyv copies these between steps.
# ---------------------------------------------------------------------------

# An UPPER_CASE name is a constant. It is not part of the state.
TOTAL = 3


class Status(enum.Enum):
    OPEN = "open"
    CLOSED = "closed"


shelf = TOTAL

# A dict is state too, with everything in it.
loans = {"ann": 0, "bob": 0}

status = Status.OPEN

# None until the first book is borrowed.
last_borrower: str | None = None

days = 0


# ---------------------------------------------------------------------------
# ACTIONS: every public function. Each call is one step, tried in every order.
# ---------------------------------------------------------------------------


# @assume.values lists the values to try. Without it, pyv picks some from the type.
@assume.values(who=["ann", "bob"], count=[1, 2, 3])
def borrow(who: str, count: int):
    global shelf, last_borrower
    if status is Status.CLOSED or count > shelf:
        return
    shelf -= count
    loans[who] += count
    last_borrower = who


@assume.values(who=["ann", "bob"])
def give_back(who: str):
    global shelf
    if loans[who] == 0:
        return
    loans[who] -= 1
    shelf += 1
    # An assert that could fail is reported like a broken rule.
    assert shelf <= TOTAL


@assume.fair
def collect_all():
    """`@assume.fair` promises this keeps being called while it can do something.

    Without that promise, "eventually" rules fail: nothing forces anyone to act.
    """
    global shelf
    for who in loans:
        shelf += loans[who]
        loans[who] = 0


def close():
    global status
    status = Status.CLOSED


def reopen():
    global status
    status = Status.OPEN


def next_day():
    global days
    days += 1


# ---------------------------------------------------------------------------
# RULES: what must be true. pyv checks these; your program never calls them.
# ---------------------------------------------------------------------------


@invariant
def shelf_never_negative():
    return shelf >= 0


@invariant
def nothing_lost():
    """True in every state: every book is on the shelf or on loan."""
    on_loan = 0
    for count in loans.values():
        on_loan += count
    return shelf + on_loan == TOTAL


@invariant
def no_negative_loans():
    """No member can hold less than nothing."""
    return loans["ann"] >= 0 and loans["bob"] >= 0


@invariant
def borrower_is_recorded():
    return (loans["ann"] == 0 and loans["bob"] == 0) or last_borrower is not None


@always
def closed_means_no_borrowing(before):
    """A rule about a step: it compares the state before with the state now."""
    return not (before.status is Status.CLOSED and shelf < before.shelf)


@assume.within
def first_few_days():
    """A fence, not a rule: `days` grows forever, so the run stops looking past day 2."""
    return days <= 2


def _all_back():
    """A leading underscore makes a helper. pyv never calls it as a step."""
    return shelf == TOTAL


@leads_to(_all_back)
def something_on_loan():
    """A rule about the future: whenever a book is out, all of them come back later."""
    return shelf < TOTAL


# ---------------------------------------------------------------------------
# TRY: change one thing, run again, then undo it.
#
# 1. In `borrow`, delete `or count > shelf`.
#      The run reports `shelf_never_negative` broken, with the calls that do it.
#
# 2. Remove `@assume.fair` from `collect_all`.
#      The run reports `something_on_loan`: the run can stay put with a book out forever.
#
# 3. Remove `@assume.within` from `first_few_days` (leave the function, or delete it).
#      The run no longer finishes, because `days` never stops growing.
#
# 4. In `collect_all`, change `shelf += loans[who]` to `shelf += 1`.
#      `nothing_lost` breaks, with the calls that lose a book.
# ---------------------------------------------------------------------------
