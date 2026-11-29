"""Display cleaning for statute text scraped from the Pakistan Code.

The scraped bodies carry editorial matter that is not part of the enacted text: amendment
footnotes ("2Subs. by Adaptation Order, 1937."), fused footnote markers ("4***", "3[(2)"),
extent notes in section 1 of old Acts ("It has been extended to ..."), and the heading of the
next chapter stuck to the end of the last section ("Of Fraudulent Deeds and ..."). Lawyers read
this text in answers and statute cards, so it is cleaned when the store loads it. The raw text is
kept unchanged in `raw_text`.

The rules are deliberately narrow: whole footnote lines are dropped, never words inside a line
of enacted text.
"""
import re

_FOOTNOTE_LINE = re.compile(
    r"^\s*(?:\d{1,3}\s*)?(?:Subs\.|Ins\.|Rep\.|Renumbered|The original words)\s[^\n]*$"
    r"|^\s*(?:\d{1,3}\s*)?(?:Added|Omitted|Inserted|Substituted)\s+(?:by|vide)\s[^\n]*$"
    r"|^\s*\d{1,3}\s*(?:See|Vide)\s[^\n]*$"
    # numbered footnote lines that record an amendment ("2 New sub-clause (vi) added ibid., 3 Ins. by ...")
    # (never a section heading such as "11A. Procedure ..." or "43A. Omitted", "16 and 17. Omitted.")
    r"|^\s*\d{1,3}(?![A-Z]{0,2}\.)(?!\s*(?:and|to|&)\s*\d)\s?(?=[A-Z])(?![A-Z]{1,2}\.)[^\n]*"
    r"\b(?:added|ins\.|subs\.|omitted|inserted|substituted)\b[^\n]*$"
    # legislative history notes in section 1 of old Acts
    r"|^\s*(?:\d{1,3}\s*)?For (?:Statement of Objects|Report of the Select|Proceedings in Council)[^\n]*$",
    re.I | re.M,
)
# Editorial extent notes ("It has been declared to be in force in ...", "It has been extended to ...").
_EXTENT_NOTE_LINE = re.compile(r"^\s*It has (?:been|also been) (?:declared|extended|applied)[^\n]*$", re.M)
# Footnote digit fused to an omission mark or an amendment bracket.
_FUSED_STARS = re.compile(r"(?<![\w)])\d{1,2}(\*{3,})")
# "4* * *", "5*" : a footnote digit fused to the first star of an omission mark
_FUSED_STAR_DIGIT = re.compile(r"(?<![\w)*])\d{1,2}\*(?=[\s\xa0*,;:.]|$)")
# omission marks spread over lines / padded with non-breaking spaces
_STAR_RUN = re.compile(r"\*(?:[\s\xa0]*\*){2,}")
_FUSED_BRACKET = re.compile(r"(?<![\w(])\d{1,2}(?=\[\()")
_TRAILING_HEADING = re.compile(r"^(?:CHAPTER\b|PART\b|Of [A-Z])[^\n]{0,140}$")


def clean_statute_text(text: str) -> str:
    if not text or not isinstance(text, str):
        return text
    t = _FOOTNOTE_LINE.sub("", text)
    t = _EXTENT_NOTE_LINE.sub("", t)
    t = _FUSED_STARS.sub(lambda m: " ".join("*" for _ in range(min(len(m.group(1)), 7))), t)
    t = _FUSED_BRACKET.sub("", t)
    t = _FUSED_STAR_DIGIT.sub("*", t)
    t = _STAR_RUN.sub("* * *", t)
    lines = [ln.rstrip() for ln in t.splitlines()]
    # Drop a chapter / part heading left at the end of the last section of a chapter.
    while lines and (not lines[-1].strip() or (
            _TRAILING_HEADING.match(lines[-1].strip()) and not re.search(r"[.;:,]$", lines[-1].strip()))):
        if len(lines) == 1:
            break
        lines.pop()
    out = "\n".join(ln for i, ln in enumerate(lines) if ln.strip() or (i and lines[i - 1].strip()))
    return out.strip() or text
