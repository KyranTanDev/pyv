from pyv import always, assume, eventually, invariant, leads_to

light = "red"
waiting = False


@assume.fair
def change():
    global light, waiting
    if light == "red":
        light = "green"
        waiting = False
    elif light == "green":
        light = "amber"
    else:
        light = "red"


def arrive():
    global waiting
    if light == "red":
        waiting = True


@invariant
def known_colour() -> bool:
    return light in {"red", "amber", "green"}


@eventually
def turns_green() -> bool:
    return light == "green"


def _served() -> bool:
    return not waiting


@leads_to(_served)
def car_waiting() -> bool:
    return waiting


@always
def never_skips_amber(before) -> bool:
    return not (before.light == "green" and light == "red")
