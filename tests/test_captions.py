"""The hook banner's rendering rules — accent, casing, placement, layers."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsmith import captions as C  # noqa: E402


def test_accent_picked_by_valence() -> None:
    assert C._accent_for("HE JUST WON THE CLUTCH") == C._ACCENT_GREEN
    assert C._accent_for("HE JUST BROKE THE GAME MODE") == C._ACCENT_GREEN
    assert C._accent_for("HE LOST THE WHOLE ROUND") == C._ACCENT_RED
    assert C._accent_for("NOBODY EXPECTED THIS") == C._ACCENT_YELLOW
    assert C._accent_for("CAN GEMINI DOORDASH A CHICKEN") == C._ACCENT_YELLOW


def test_ass_colour_byte_order() -> None:
    # &H AABBGGRR & — getting this backwards renders yellow as cyan
    for name, rgb in (("yellow", (0xF7, 0xC2, 0x04)), ("green", (0x00, 0xE6, 0x76)),
                      ("red", (0xFF, 0x3B, 0x30))):
        hexed = getattr(C, f"_ACCENT_{name.upper()}")
        body = hexed[2:-1]                       # drop "&H" and the trailing "&"
        alpha, bb, gg, rr = body[0:2], body[2:4], body[4:6], body[6:8]
        assert (int(rr, 16), int(gg, 16), int(bb, 16)) == rgb, name


def test_exactly_one_accented_word() -> None:
    out = C._hook_with_accent("can Gemini actually DoorDash a whole chicken?", ["DoorDash"])
    assert out.count("{\\c&H") == 1, out
    assert "DoorDash" in out


def _visible(text: str) -> str:
    """The banner text with its colour override blocks removed."""
    return re.sub(r"\{[^}]*\}", "", text)


def test_casing_stays_consistent() -> None:
    short = _visible(C._hook_with_accent("WAIT, DID HE JUST WIPE THE LOBBY??"))
    assert short == short.upper(), short
    long = _visible(C._hook_with_accent("can Gemini actually DoorDash a whole chicken?"))
    assert long.startswith("Can ") and "Gemini" in long, long
    # an all-caps hook repaired into a question must not come out half-shouted
    mixed = _visible(C._hook_with_accent("DID ONE DECK JUST BECOME THREE SACKS?"))
    assert mixed == mixed.upper(), mixed


def test_hook_sits_out_of_the_top_dead_zone() -> None:
    # TikTok owns the top ~192 px with the username / tabs / sound label
    for fs, lines in ((112, 1), (75, 2), (48, 2)):
        mv = C._hook_margin(fs, lines, split_mode=False)
        assert mv >= 260, f"margin {mv} is inside the dead zone"
        assert mv <= 780, f"margin {mv} pushes the banner off the centre band"
    assert C._hook_margin(112, 1, split_mode=True) == 575   # split keeps the seam


def test_glow_layer_is_optional() -> None:
    on = C.build_ass([], 0.0, [], hook_text="HE JUST WON THE CLUTCH", clip_dur=6.0)
    off = C.build_ass([], 0.0, [], hook_text="HE JUST WON THE CLUTCH", clip_dur=6.0,
                      hook_glow=False)
    assert "Style: HookGlow" in on and "HookGlow," in on
    assert "Style: HookGlow" not in off and "HookGlow," not in off


def test_unrepairable_hook_is_dropped_not_burned() -> None:
    ass = C.build_ass([], 0.0, [], hook_text="Mmm, that makes sense, that makes sense.",
                      clip_dur=6.0)
    assert ",Hook," not in ass


def test_hook_layers_stack_in_order() -> None:
    # plate (0) under the halo (1) under the sharp banner (2)
    ass = C.build_ass([], 0.0, [], hook_text="HE JUST WON THE CLUTCH", clip_dur=9.0,
                      cta_text="FOLLOW for part 2", hook_plate=True)
    layers = {m.group(2): int(m.group(1))
              for m in re.finditer(r"^Dialogue: (\d+),[^,]*,[^,]*,(\w+),", ass, re.M)}
    assert layers["HookPlate"] < layers["HookGlow"] < layers["Hook"], layers


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all captions tests passed")