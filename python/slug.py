import unicodedata


def slug(text):
    """Lower case, punctuation removed, words joined by dashes."""
    kept = "".join(ch for ch in text if not unicodedata.category(ch).startswith("P"))
    return "-".join(kept.lower().split())
