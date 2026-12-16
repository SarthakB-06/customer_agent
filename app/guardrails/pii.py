"""Input guardrail: remove payment card numbers before the text reaches the model, the
logs, or the database. The store never needs a full card number (see the privacy article)."""
import re

_CANDIDATE = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?!\d)")
CARD_PLACEHOLDER = "[card number removed]"


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return total % 10 == 0


def redact_cards(text: str) -> str:
    """Replace card-like numbers that pass the Luhn checksum. The checksum keeps order IDs,
    tracking numbers, and phone numbers from being redacted by mistake."""
    def sub(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group())
        return CARD_PLACEHOLDER if 13 <= len(digits) <= 19 and _luhn_ok(digits) else m.group()
    return _CANDIDATE.sub(sub, text)


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
EMAIL_PLACEHOLDER = "[email removed]"


def redact_emails(text: str) -> str:
    """Replace email addresses. Used for session history / logs, not for the live
    tool-calling path (tools still need the authenticated email to do their job)."""
    return _EMAIL.sub(EMAIL_PLACEHOLDER, text)


def redact_for_logs(text: str) -> str:
    """Belt-and-suspenders redaction for anything that lands in session history or
    request logs: card numbers first (so a card number embedded next to an email
    doesn't confuse either regex), then emails."""
    return redact_emails(redact_cards(text))