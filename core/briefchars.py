"""The characters a worker's brief may not hold (lc-44da): bidirectional and other format characters (Unicode Cf),
control characters (Cc; newline, tab and a carriage return right before a newline excepted) and line and paragraph
separators (Zl, Zp). Briefs holding some of them were left unsent in a worker's composer. lane-spawn writes each as the
text U+XXXX (`lane-control lane brief <file>` for a brief, `lane new --note` for a note that goes into one) and says so
in one line."""
import unicodedata

KINDS = ("Cf", "Cc", "Zl", "Zp")
KEPT = "\n\t"
SHOWN = 8  # kinds of character one line names; the rest are counted


def as_text(text: str) -> "tuple[str, str]":
    """(`text` with each such character written as U+XXXX, what was rewritten: how many, each with its first line and
    count; "" when none was)."""
    out, found, line, total = [], {}, 1, 0
    for i, c in enumerate(text):
        if c not in KEPT and unicodedata.category(c) in KINDS and not text.startswith("\r\n", i):
            code = f"U+{ord(c):04X}"
            found.setdefault(code, [line, 0])[1] += 1
            total += 1
            out.append(code)
        else:
            out.append(c)
        line += c == "\n"
    if not total:
        return text, ""
    named = [f"{code} (line {first}{f', {n} times' if n > 1 else ''})" for code, (first, n) in found.items()]
    more = f" and {len(named) - SHOWN} more kinds" if len(named) > SHOWN else ""
    what = f"{total} invisible character{'s' if total > 1 else ''} written as text: {', '.join(named[:SHOWN])}{more}"
    return "".join(out), what
