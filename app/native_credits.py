"""The people who have had a change taken into one of Tesserae's repositories,
by the name they go by on GitHub, most changes first, and then those who have
sponsored Tesserae on GitHub. A lit screen that draws its own page rolls them
by on its sheet when the mark there is tapped.

Kept by hand: add a name when a first change of theirs is merged, and a
sponsor when they start. Only sponsors who sponsor in public are named here:
one who chose to sponsor privately is never listed.
"""

from __future__ import annotations

CREDITS: tuple[str, ...] = (
    "dmellok",
    "skynet01",
    "charmmmz",
    "vaibhav8a",
    "theiereman",
    "Zrad",
    "teyermann",
    "partridgeworks",
    "Depechie",
    "captSL",
    "bablokb",
    "varanu5",
    "robbiet480",
    "yxtay",
    "irekrog",
    "stumpigit",
    "siilky",
    "ibr",
    "BenFong10",
    "haron",
    "G2Dolphin",
    "biggy-spoon",
    "vivanshah",
    "tonyjamesstark",
    "p-w",
    "MunhozThiago",
    "melz",
    "mattlung",
    "lorenzph",
    "kayumovtd",
    "jseiden12",
    "jayhemnani9910",
    "Frankynov",
    "bfaist",
    "adrian-dotco",
)

# Public sponsors on GitHub, past and present, in the order they began.
SPONSORS: tuple[str, ...] = (
    "varanu5",
    "flinkazoid",
    "Frankynov",
    "haarts",
    "stefbontinckx",
    "RogerSiegristEscapeRoomMaker",
    "rdwilkinson",
    "hydro-b",
    "untruenorth",
    "puf",
)

# The line the roll gives the sponsors, after a blank one. The sheet skips an
# empty line, so the blank is a space.
SPONSORS_HEAD = "Sponsored by"


def shown() -> list[str]:
    """The lines as the sheet rolls them: each name as it is written on
    GitHub, with the @ before it, the makers first and then the sponsors
    under a line of their own."""
    lines = [f"@{name}" for name in CREDITS]
    if SPONSORS:
        lines += [" ", SPONSORS_HEAD, *(f"@{name}" for name in SPONSORS)]
    return lines
