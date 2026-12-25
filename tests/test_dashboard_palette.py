"""The dashboard's palette, measured rather than asserted in a comment.

This dashboard carried a dark of its own, with a mint accent and the system typeface --
close to the Synaptic Four design system's console theme, which is the worst kind of
near-miss: near enough to look like a mistake rather than a choice. It is the same dark
as the other interfaces now.

A note asking the next person to keep a palette in sync is not a check. These read the
page itself, so a value cannot drift without a test saying so.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "src/helios/dashboard/static/index.html"
HTML = PAGE.read_text(encoding="utf-8")
FONT_DIR = PAGE.parent / "fonts"

#: The page colour and the panel a tile sits on: the two grounds text is put on here.
GROUNDS = ("bg", "panel")


def token(name: str) -> str:
    """The value of a ``--name`` custom property in the page's ``:root`` block."""
    root = re.search(r":root \{(.*?)\}", HTML, re.S)
    assert root, "the page has no :root block"
    found = re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", root.group(1))
    assert found, f"--{name} is not defined in :root"
    return found.group(1).lower()


def luminance(hex_colour: str) -> float:
    """Relative luminance per WCAG 2.1."""
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("name", ["text", "muted", "accent", "ok", "warn", "bad"])
@pytest.mark.parametrize("ground", GROUNDS)
def test_every_text_colour_reads_on_both_grounds(name: str, ground: str) -> None:
    ratio = contrast(token(name), token(ground))
    assert ratio >= 4.5, f"--{name} reads {ratio:.2f}:1 on --{ground}, below the 4.5:1 text needs"


@pytest.mark.parametrize("ground", GROUNDS)
def test_a_keyboard_user_can_see_where_they_are(ground: str) -> None:
    """There was no focus style here at all before, only whatever the browser drew."""
    ratio = contrast(token("focus"), token(ground))
    assert ratio >= 3.0, f"the focus ring reads {ratio:.2f}:1 on --{ground}, below 3:1"
    assert ":focus-visible" in HTML, "the ring is defined but nothing uses it"


def test_the_surfaces_are_the_shared_ones() -> None:
    assert token("bg") == "#111318"
    assert token("panel") == "#171a21"
    assert token("accent") == "#4fc1b8", "the accent is the data path's teal"
    # Pinned apart from the contrast test above, which the old mint also passes at 9.88:1:
    # it was visible enough, it simply was not ours. Contrast says whether a colour can be
    # seen; only this says whose colour it is.
    assert token("focus") == "#4fc1b8"


def test_the_brand_faces_are_served_from_here() -> None:
    """These dashboards run inside institutions whose networks do not reach a font host."""
    assert "'Instrument Sans'" in HTML
    assert "'JetBrains Mono'" in HTML
    assert "fonts.googleapis" not in HTML
    assert "fonts.gstatic" not in HTML
    for name in (
        "instrument-sans-latin-400-normal.woff2",
        "instrument-sans-latin-600-normal.woff2",
        "instrument-sans-latin-ext-400-normal.woff2",
        "instrument-sans-latin-ext-600-normal.woff2",
        "jetbrains-mono-latin-400-normal.woff2",
    ):
        assert f"/static/fonts/{name}" in HTML, f"{name} is not referenced by the page"
        assert (FONT_DIR / name).is_file(), f"{name} is referenced but not shipped"
    for licence in ("instrument-sans-ofl.txt", "jetbrains-mono-ofl.txt"):
        assert (FONT_DIR / licence).is_file(), f"{licence} is missing beside the fonts"


def test_no_pair_is_worse_than_the_palette_this_replaced() -> None:
    """The swap had to improve the palette, not merely change it."""
    # The weakest pair of the old palette: --bad on --panel, #ef4444 on #171a23.
    previous_weakest = contrast("#ef4444", "#171a23")
    weakest = min(
        contrast(token(name), token(ground))
        for name in ("text", "muted", "accent", "ok", "warn", "bad")
        for ground in GROUNDS
    )
    assert weakest >= previous_weakest, (
        f"the weakest pair is now {weakest:.2f}:1, worse than the "
        f"{previous_weakest:.2f}:1 this palette replaced"
    )
