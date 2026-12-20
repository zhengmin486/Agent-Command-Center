"""ACC v0.7 continuity demo: tiny text tools (deterministic, stdlib only)."""


def slugify(text):
    """Lowercase ASCII-ish slug: non-alnum -> space, collapse to hyphen."""
    out = []
    for ch in str(text).lower():
        out.append(ch if ch.isalnum() else " ")
    return "-".join("".join(out).split())
def word_count(text):
    """Count whitespace-separated words."""
    return len(str(text).split())
