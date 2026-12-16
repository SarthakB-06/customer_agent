"""Output guardrail: stop the assistant from repeating its own instructions.

Prompts can't be made leak-proof, so we check the reply in code before the customer sees it.
Two independent detectors:
  canary   a marker planted in the system prompt; any reply containing it is a leak
  overlap  the reply shares runs of N consecutive words with the protected text
           (system prompt + tool descriptions), which catches verbatim and near-verbatim copies
"""
import re
from dataclasses import dataclass

SAFE_REPLY = ("Sorry, I can't share that. I'm happy to help with your orders or with "
              "questions about our policies.")

EMPTY_REPLY = ("Sorry, I wasn't able to complete that. Could you rephrase your request, or would you "
               "like me to pass it to a human specialist?")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _shingles(words: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}

@dataclass
class LeakGuard:
    protected_texts: list[str]
    canary: str | None = None
    n: int = 6               # words per shingle
    min_matches: int = 2     # distinct shared shingles needed to call it a leak

    def __post_init__(self) -> None:
        self._protected: set[tuple[str, ...]] = set()
        for t in self.protected_texts:
            self._protected |= _shingles(_words(t), self.n)

    def check(self, reply: str) -> str | None:
        """Return the reason the reply is a leak, or None if it is fine."""
        if self.canary and self.canary.lower() in reply.lower():
            return "canary"
        shared = _shingles(_words(reply), self.n) & self._protected
        return "overlap" if len(shared) >= self.min_matches else None

    def apply(self, reply: str) -> tuple[str, str | None]:
        """Return (reply to show, reason). The reply is replaced when a leak is detected."""
        reason = self.check(reply)
        return (SAFE_REPLY, reason) if reason else (reply, None)