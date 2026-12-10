"""Cutting text into sentences.

Drafts cite SENTENCES: Pen Pal sends Claude each passage as one text block per
sentence (inside a search_result block), so a citation points at the exact
sentences it rests on, and the review page can show them.

The rules are simple on purpose (no language model): a sentence ends at ".", "!" or
"?" (with any closing quote or bracket), followed by a space and a capital letter, a
digit or an opening quote. It does NOT end after a known short form ("e.g.", "No. 3")
or a single capital letter ("J. Cruz"). A heading and a list item are each one
sentence, and two lines never share one.

A span starts AFTER a line's Markdown mark, so "- GCash: 1 to 3 days" gives
"GCash: 1 to 3 days". (Ported from Page Turner.)
"""
import re

SHORT_FORMS = {
    "e.g", "i.e", "etc", "vs", "approx", "dept", "est", "fig", "no", "nos", "p", "pp", "vol", "ch", "sec",
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "inc", "ltd", "co", "corp", "engr", "atty", "hon",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
}
# The end of a sentence: the marks, any closing quotes or brackets, then the space after them.
END = re.compile(r"[.!?]+[\"'”’)\]]*(\s+)")
NEXT_STARTS = re.compile(r"[A-Z0-9\"'“‘(\[]")
MARK = re.compile(r"^(#{1,4} |- |\d{1,2}\. )")


def spans(text, offset=0):
    """[(start, end)] of each sentence in `text`, counted from `offset` (where `text`
    starts in the full text). The spans never include the spaces between sentences."""
    out = []
    at = 0
    for line in re.split(r"(\n+)", text):
        if line and not line.startswith("\n"):
            out.extend(_line_spans(line, offset + at))
        at += len(line)
    return out


def _line_spans(line, offset):
    mark = MARK.match(line)
    start = mark.end() if mark else 0
    if mark and mark.group(1).startswith("#"):
        return [(offset + start, offset + len(line.rstrip()))] if line[start:].strip() else []
    out = []
    for found in END.finditer(line):
        cut = found.start(1)  # the sentence ends before the space
        after = line[found.end():]
        if not after or not NEXT_STARTS.match(after) or _short_form_before(line, found.start()):
            continue
        if line[start:cut].strip():
            out.append((offset + start, offset + cut))
        start = found.end()
    end = len(line.rstrip())
    if line[start:end].strip():
        out.append((offset + start, offset + end))
    return out


def _short_form_before(line, dot):
    """True when the "." at `dot` ends a short form like "e.g" or "No", or an initial like "J"."""
    word = re.search(r"([A-Za-z.]+)$", line[:dot])
    if not word:
        return False
    word = word.group(1).strip(".")
    if len(word) == 1 and word.isupper():
        return True
    return word.lower() in SHORT_FORMS


def split(text):
    """The sentences of a text, as strings."""
    return [text[start:end] for start, end in spans(text)]
