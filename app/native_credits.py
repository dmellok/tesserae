"""The people who have had a change taken into one of Tesserae's repositories,
by the name they go by on GitHub, most changes first. A lit screen that draws
its own page rolls them by on its sheet when the mark there is tapped.

Kept by hand: add a name when a first change of theirs is merged.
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


def shown() -> list[str]:
    """The names as the sheet rolls them: each as it is written on GitHub,
    with the @ before it."""
    return [f"@{name}" for name in CREDITS]
