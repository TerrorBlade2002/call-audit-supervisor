"""Pin each piece of the AI's evidence to the exact stretch of the call it came from.

The QA audit sees the transcript as numbered lines (``L1``, ``L2``, ...) and cites the
first and last line of its evidence next to the quote. Neither is trusted blindly:

* The quote is looked for in the lines the AI cited, then anywhere in the transcript. If it
  is found, the lines where it really is win, so a citation that is a line or two off is
  corrected rather than shown wrong. A quote stitched together with "..." counts as found
  when every piece of it is.
* Times always come from the transcript (the provider's timings for those lines), never
  from the AI. A clip runs from the first line's start to the last line's end, so it is as
  long as the evidence is. When a quote sits inside a long line (the transcription merged a
  long stretch of speech into one line), the clip is narrowed to the quote's place in that
  line, estimated from where its words fall in the line's text, with a margin either side.
* When the quote is not in the transcript word for word (paraphrased, or heard in the
  recording but transcribed differently), the cited lines are still used for the times,
  and ``quote_verified`` is False so the page can say so.

A call audited from the recording alone has no lines; its items keep the AI's own
time estimate, unverified.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from app.judge.quick_audit import AuditItemResult, ObjectionRow, QuickAuditOut
from app.stt import Transcript, Utterance

# A quote this close to the text of the cited lines is the same words with the small
# differences a model introduces when copying (a dropped "um", a changed contraction).
CLOSE_MATCH = 0.85
# How far around the cited lines a quote may sit and still count as "where the AI said".
NEARBY_LINES = 1
# A line longer than this is narrowed to the quote's place in it; shorter lines play whole.
LONG_LINE_SEC = 20.0
# Margin kept either side of a narrowed quote, for the estimate's error and context.
MARGIN_SEC = 2.0
_PIECES = re.compile(r"\.{3,}|…")
_NOT_WORD = re.compile(r"[^\w\[\]]+")
_EMPTY_QUOTES = {"", "null", "none", "na", "n/a", "nil", "no evidence"}


def normalize(text: str) -> str:
    """Lower case, punctuation dropped, spaces collapsed. Redaction placeholders such as
    [PERSON_NAME] keep their brackets so they still match the transcript."""
    return _NOT_WORD.sub(" ", text.lower()).strip()


def _cited_span(lines: list[int], count: int) -> tuple[int, int] | None:
    """The 0-based (first, last) lines the AI cited, or None when it cited none that exist."""
    valid = [n - 1 for n in lines if isinstance(n, int) and 1 <= n <= count]
    if not valid:
        return None
    return min(valid), max(valid)


class _Index:
    """The transcript as one normalized string, with the line each character came from."""

    def __init__(self, utterances: list[Utterance]) -> None:
        self.utterances = utterances
        self.lines = [normalize(u.text) for u in utterances]
        self.starts: list[int] = []
        parts: list[str] = []
        pos = 0
        for line in self.lines:
            self.starts.append(pos)
            parts.append(line)
            pos += len(line) + 1
        self.text = " ".join(parts)

    def line_at(self, char: int) -> int:
        lo, hi = 0, len(self.starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.starts[mid] <= char:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def occurrences(self, piece: str) -> list[tuple[int, int]]:
        """Every place the piece appears as whole words, as (first, last) character."""
        padded, needle = f" {self.text} ", f" {piece} "
        found = []
        at = padded.find(needle)
        while at != -1:
            # padded[at] is the space before the piece, so the piece starts at text[at].
            found.append((at, at + len(piece) - 1))
            at = padded.find(needle, at + 1)
        return found

    def lines_of(self, chars: tuple[int, int]) -> tuple[int, int]:
        return self.line_at(chars[0]), self.line_at(chars[1])

    def time_at(self, char: int, *, end: bool) -> float:
        """When the character at ``char`` was spoken. Its whole line's start (or end) for a
        short line; inside a long line, estimated from its place in the line's text."""
        i = self.line_at(char)
        u, line = self.utterances[i], self.lines[i]
        length = u.end_sec - u.start_sec
        if length <= LONG_LINE_SEC or not line:
            return u.end_sec if end else u.start_sec
        share = (char + (1 if end else 0) - self.starts[i]) / len(line)
        at = u.start_sec + min(1.0, max(0.0, share)) * length
        if end:
            return min(u.end_sec, at + MARGIN_SEC)
        return max(u.start_sec, at - MARGIN_SEC)

    def clip(self, lines: tuple[int, int]) -> tuple[float, float]:
        return self.utterances[lines[0]].start_sec, self.utterances[lines[1]].end_sec

    def window(self, span: tuple[int, int]) -> str:
        first = max(0, span[0] - NEARBY_LINES)
        last = min(len(self.lines) - 1, span[1] + NEARBY_LINES)
        return " ".join(self.lines[first : last + 1])


def _distance(span: tuple[int, int], target: tuple[int, int] | None) -> int:
    if target is None:
        return span[0]  # no hint: the earliest occurrence
    if span[1] < target[0]:
        return target[0] - span[1]
    if span[0] > target[1]:
        return span[0] - target[1]
    return 0


def locate(index: _Index, quote: str, hint: tuple[int, int] | None) -> tuple[float, float] | None:
    """When the quote was said (start, end seconds), or None when it isn't in the transcript."""
    pieces = [p for p in (normalize(x) for x in _PIECES.split(quote)) if p]
    if not pieces:
        return None
    spans: list[tuple[int, int]] = []
    for piece in pieces:
        found = index.occurrences(piece)
        if not found:
            break
        spans.append(min(found, key=lambda c: _distance(index.lines_of(c), hint)))
    else:
        first = min(c[0] for c in spans)
        last = max(c[1] for c in spans)
        return index.time_at(first, end=False), index.time_at(last, end=True)
    # Not word for word anywhere: accept it at the cited lines when it is nearly the same,
    # judged on whole words in runs of two or more, so scattered common words ("the",
    # "you") in a long stretch of call cannot add up to a match.
    if hint is not None:
        words = " ".join(pieces).split()
        window = index.window(hint).split()
        matcher = SequenceMatcher(None, words, window, autojunk=False)
        matched = sum(b.size for b in matcher.get_matching_blocks() if b.size >= 2)
        if words and matched / len(words) >= CLOSE_MATCH:
            return index.clip(hint)
    return None


def _line_for_time(utterances: list[Utterance], sec: float | None) -> tuple[int, int] | None:
    """The line being spoken at ``sec`` (the AI's own time estimate), as a weak hint."""
    if sec is None:
        return None
    found = -1
    for i, u in enumerate(utterances):
        if u.start_sec <= sec + 0.5:
            found = i
    return (found, found) if found >= 0 else None


def _has_quote(text: str) -> bool:
    return text.strip(" :;.,-–—\"'`").lower() not in _EMPTY_QUOTES


def anchor_item(result: AuditItemResult, index: _Index | None) -> None:
    """Set the item's clip (start / end seconds) and whether its quote is in the transcript."""
    if index is None or not index.utterances:
        return  # no transcript: the AI's own time estimate stands, unverified
    cited = _cited_span(result.evidence_lines, len(index.utterances))
    verified: bool | None = None
    found: tuple[float, float] | None = None
    if _has_quote(result.evidence_quote):
        # The lines the AI cited; failing that, the line at the time it gave.
        cited = cited or _line_for_time(index.utterances, result.evidence_offset_sec)
        found = locate(index, result.evidence_quote, cited)
        verified = found is not None
    clip = found or (index.clip(cited) if cited else None)
    # Nothing to pin it to: no time rather than a guess.
    result.evidence_offset_sec, result.evidence_end_sec = clip or (None, None)
    result.quote_verified = verified


def anchor_objection(row: ObjectionRow, index: _Index | None) -> None:
    if index is None or not index.utterances:
        return
    span = _cited_span(row.lines, len(index.utterances))
    if span is not None:
        row.start_sec, row.end_sec = index.clip(span)


def anchor_evidence(out: QuickAuditOut, transcript: Transcript | None) -> QuickAuditOut:
    """Pin every item's evidence and every objection to its stretch of the call (in place)."""
    index = _Index(transcript.utterances) if transcript and transcript.utterances else None
    for result in out.items:
        anchor_item(result, index)
    for row in out.objections:
        anchor_objection(row, index)
    return out
