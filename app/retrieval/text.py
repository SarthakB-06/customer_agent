import re

STOPWORDS = {
    "a", "an", "the", "i", "my", "me", "is", "are", "was", "to", "of", "and", "or", "for",
    "it", "in", "on", "do", "does", "can", "how", "what", "when", "will", "you", "your",
    "be", "have", "has", "with", "this", "that", "not", "if", "at", "we", "our",
}


def stem(word: str) -> str:
    """Crude suffix stripping so 'limits' matches 'limit' and 'refunded' matches 'refund'."""
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9$]+", text.lower())
    return [stem(w) for w in words if w not in STOPWORDS]