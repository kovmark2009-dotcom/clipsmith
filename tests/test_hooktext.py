"""Grammar repair for hook banners — checked against hooks that actually shipped.

Every "before" below is a real banner pulled out of work/*/clips.json, so the
suite encodes the defects that reached the video rather than hypothetical ones.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clipsmith.hooktext import (base_form, compose_hook, is_hooky, polish,
                                problems, to_question)

# (input, expected-after-polish). "" means "reject — do not burn".
CASES = [
    # truncated mid-thought — the old fallback cut at 62 chars on a word boundary
    ("So I'm just playing music and let's just say like, he's", "I'm just playing music"),
    ("Vietnamese Swedish Translation from Jason tomorrow was very",
     "Vietnamese Swedish Translation from Jason tomorrow"),
    ("Hmm Wow so buy these three cards, what would you say my",
     "buy these three cards, what would you say"),
    ("So you can just simply create a note summarizing what you",
     "you can just simply create a note summarizing"),
    ("If I wanted to say, like, I need to know, like, a couple of",
     "If I wanted to say, I need to know, a couple"),
    # disfluency, repeated restarts, interjections
    ("If they, if they can do that...", "if they can do that"),
    ("Mmm, that makes sense, that makes sense.", "that makes sense"),
    ("Yo, this is actually crazy, like, yo.", "this is actually crazy"),
    # a filler dropped between two clauses must not weld them into a run-on
    ("You walked in the room Wow, I really like this tweet",
     "You walked in the room, I really like this tweet"),
    # spoken word order the written form fixes
    ("Okay, and what is this third card on the end here mean that",
     "what does this third card on the end here mean"),
    # spoken numbers
    ("Five hundred thirty -five hundred ninety calories of damage.",
     "530-590 calories of damage"),
    ("three hundred thousand people watched this", "300,000 people watched this"),
    # missing article
    ("rafaelsharon locked in and crazy thing happened",
     "rafaelsharon locked in and a crazy thing happened"),
    # trailing full stop the prompt forbids
    ("So you have to choose the cards.", "you have to choose the cards"),
    # good hooks survive untouched, and casing stays consistent
    ("can Gemini actually DoorDash a whole chicken?",
     "can Gemini actually DoorDash a whole chicken?"),
    ("why is the AI asking him to reevaluate life??",
     "why is the AI asking him to reevaluate life??"),
    ("is this the new world record?!", "is this the new world record?!"),
    ("WAIT, DID HE JUST WIPE THE WHOLE LOBBY??", "WAIT, DID HE JUST WIPE THE WHOLE LOBBY??"),
    # a "?" on a statement becomes a real question, in the hook's own casing
    ("one deck just becomes three sacks??", "did one deck just become three sacks?"),
    ("ONE DECK JUST BECOMES THREE SACKS??", "DID ONE DECK JUST BECOME THREE SACKS?"),
]

BASE_FORMS = {
    "wiped": "wipe", "becomes": "become", "stopped": "stop", "played": "play",
    "loved": "love", "danced": "dance", "walked": "walk", "happened": "happen",
    "cried": "cry", "guessed": "guess", "missed": "miss", "passed": "pass",
    "shipped": "ship", "flew": "fly", "went": "go",
}

QUESTIONS = {
    "he just wiped the whole lobby": "did he just wipe the whole lobby",
    "this is the new world record": "is this the new world record",
    "one deck just becomes three sacks": "did one deck just become three sacks",
    "nobody expected this": "did nobody expect this",
    "it was a complete upset": "was it a complete upset",
}


def test_polish() -> None:
    bad = []
    for src, want in CASES:
        got = polish(src)
        if got != want:
            bad.append(f"  {src!r}\n    want {want!r}\n    got  {got!r}")
    assert not bad, "polish() mismatches:\n" + "\n".join(bad)


def test_base_form() -> None:
    bad = {v: (k, base_form(k)) for k, v in BASE_FORMS.items() if base_form(k) != v}
    assert not bad, f"base_form() mismatches: {bad}"


def test_to_question() -> None:
    for src, want in QUESTIONS.items():
        assert to_question(src) == want, f"{src!r} -> {to_question(src)!r}, want {want!r}"
    assert to_question("what is this") is None          # already a wh-question
    assert to_question("short") is None


def test_gate_rejects_what_should_not_be_burned() -> None:
    for src in ("So you have to choose the cards.", "Mmm, that makes sense.",
                "Yo, this is actually crazy, like, yo.",
                "crowd all eyes and the moment wants that bang", ""):
        assert not is_hooky(src), f"gate accepted a non-hook: {src!r}"


def test_gate_accepts_good_hooks() -> None:
    for src in ("can Gemini actually DoorDash a whole chicken?",
                "why is the AI asking him to reevaluate life??",
                "is this the new world record?!"):
        assert is_hooky(src), f"gate rejected a good hook: {src!r}"


def test_polish_is_idempotent() -> None:
    for src, _ in CASES:
        once = polish(src)
        assert polish(once) == once, f"polish is not idempotent on {src!r}"


def test_compose_hook_is_grammatical() -> None:
    for t in ("So I'm just playing music. He just wiped the whole lobby with one hp.",
              "Nobody expected this. It was a complete upset.",
              "The crowd went wild when he hit the clutch at 1v5.",
              "nothing usable here"):
        out = compose_hook(t)
        assert out and not problems(out), f"{t!r} -> {out!r}"


def test_problems_flags_what_survives() -> None:
    assert "ends mid-clause" in problems("he just did")
    assert problems("a great clip") == []


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all hooktext tests passed")