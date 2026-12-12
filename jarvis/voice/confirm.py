"""Spoken confirmation for risky actions. Only a clear "yes" counts; silence, noise or anything else is no."""

from __future__ import annotations

import re
from collections.abc import Callable

from jarvis.tools.base import RiskTier

YES = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|confirm(?:ed)?|do it|go ahead|ok(?:ay)?|affirmative|correct|please do|absolutely)\b"
)
NO = re.compile(r"\b(?:no|nope|don'?t|do not|cancel|stop|wait|never|negative|not)\b")


def is_yes(text: str) -> bool:
    """True only for an affirmative that has no negation in it ("yes, wait, no" is no)."""
    t = re.sub(r"[^\w\s']", " ", text.lower()).strip()
    t = re.sub(r"^(?:jarvis\s+)?", "", t)
    return bool(YES.match(t)) and not NO.search(t)


def question_for(description: str, tier: RiskTier) -> str:
    return f"Should I {description}? Say yes or no."


class VoiceConfirmer:
    """Asks aloud, listens once, and accepts only an explicit yes."""

    def __init__(self, speak: Callable[[str], None], listen: Callable[[], str], log: Callable[[str], None] = print):
        self.speak = speak  # blocking: returns when the question has been spoken
        self.listen = listen  # one utterance as text, "" on silence or timeout
        self.log = log

    def __call__(self, description: str, tier: RiskTier) -> bool:
        self.speak(question_for(description, tier))
        answer = self.listen()
        decision = is_yes(answer)
        self.log(f"  confirm: heard {answer!r} -> {'yes' if decision else 'no'}")
        return decision
