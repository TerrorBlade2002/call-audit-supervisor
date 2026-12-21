# ruff: noqa: E501  — transcript fixtures read best on one line each.
"""Evidence clips: the QA audit's cited lines and quotes pinned to times in the recording.

Pure logic, no database: the AI cites transcript lines next to each quote, and the code
checks the quote is really there, corrects the lines when it sits elsewhere, and takes the
times from the transcript (never from the AI).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.judge.client import transcript_block
from app.judge.quick_audit import (
    AuditItemResult,
    GeminiQuickAuditor,
    ObjectionRow,
    QuickAuditOut,
)
from app.scorecards.evidence import anchor_evidence
from app.stt import Transcript, Utterance

_LINES = [
    ("A", 0.0, 4.2, "Thank you for calling, this call is recorded for quality purposes."),
    ("B", 4.5, 6.0, "Hi, yes."),
    ("A", 6.3, 12.8, "Can you confirm your date of birth for me, please?"),
    ("B", 13.0, 15.1, "March ninth, nineteen seventy-eight."),
    ("A", 15.4, 31.0, "Thanks. This is a communication from a debt collector. The balance is $694.65."),
    ("B", 31.5, 40.2, "I can't pay that right now, I've been in hospital."),
    ("A", 40.5, 52.0, "I'm sorry to hear that. Could you manage a smaller amount today?"),
    ("B", 52.3, 55.0, "Maybe fifty in January."),
]
TRANSCRIPT = Transcript(
    transcript_id="t",
    duration_sec=55.0,
    text=" ".join(t for *_, t in _LINES),
    utterances=[Utterance(speaker=s, start_sec=a, end_sec=b, text=t) for s, a, b, t in _LINES],
)


def _item(quote: str = "", lines: list[int] | None = None, **kw: object) -> AuditItemResult:
    return AuditItemResult(
        item_id="Q1", outcome="NO", evidence_quote=quote, evidence_lines=lines or [], **kw  # type: ignore[arg-type]
    )


def _anchor(*items: AuditItemResult, objections: list[ObjectionRow] | None = None,
            transcript: Transcript | None = TRANSCRIPT) -> QuickAuditOut:
    return anchor_evidence(
        QuickAuditOut(items=list(items), objections=objections or []), transcript
    )


def test_a_quote_on_the_cited_line_plays_exactly_that_line() -> None:
    (r,) = _anchor(_item("this is a communication from a debt collector", [5, 5])).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (15.4, 31.0, True)


def test_a_multi_line_citation_runs_from_the_first_line_to_the_end_of_the_last() -> None:
    (r,) = _anchor(_item("Can you confirm your date of birth", [3, 4])).items
    # The quote is on line 3 only: the clip is where the quote is, not the wider citation.
    assert (r.evidence_offset_sec, r.evidence_end_sec) == (6.3, 12.8)
    (r,) = _anchor(_item("", [6, 7], needs_review=True)).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (31.5, 52.0, None)


def test_a_citation_that_is_off_by_some_lines_is_corrected_to_where_the_quote_is() -> None:
    (r,) = _anchor(_item("Could you manage a smaller amount today?", [2, 2])).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (40.5, 52.0, True)


def test_a_quote_spanning_two_lines_or_stitched_with_an_ellipsis_is_found() -> None:
    (r,) = _anchor(_item("March ninth, nineteen seventy-eight. Thanks. This is a communication", [4, 5])).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (13.0, 31.0, True)
    (r,) = _anchor(_item("Thank you for calling ... the balance is $694.65", [1, 5])).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (0.0, 31.0, True)


def test_a_nearly_verbatim_quote_at_the_cited_line_counts_as_found() -> None:
    (r,) = _anchor(_item("I can't pay that now, I have been in hospital.", [6, 6])).items
    assert (r.evidence_offset_sec, r.quote_verified) == (31.5, True)


def test_a_quote_that_is_nowhere_in_the_transcript_keeps_the_cited_time_but_is_marked() -> None:
    (r,) = _anchor(_item("I will pay the full amount on Friday", [8, 8])).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (52.3, 55.0, False)


def test_a_wrong_quote_is_not_passed_off_as_found() -> None:
    # Common words scattered across a long citation don't add up to a match.
    (r,) = _anchor(_item("you have to pay the balance in full to me today", [1, 8])).items
    assert r.quote_verified is False and (r.evidence_offset_sec, r.evidence_end_sec) == (0.0, 55.0)
    # A word is matched whole: "hi" is not found inside "this".
    t = Transcript(transcript_id="t", duration_sec=9.0, text="", utterances=[
        Utterance(speaker="A", start_sec=0.0, end_sec=3.0, text="This is it."),
        Utterance(speaker="B", start_sec=4.0, end_sec=9.0, text="Hi there."),
    ])
    (r,) = _anchor(_item("hi", []), transcript=t).items
    assert (r.evidence_offset_sec, r.quote_verified) == (4.0, True)


def test_no_time_is_invented_when_there_is_nothing_to_pin_it_to() -> None:
    (r,) = _anchor(_item("I will pay the full amount on Friday", [], evidence_offset_sec=None)).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (None, None, False)
    # Lines that don't exist are ignored, and an item with no evidence gets no time even if
    # the model wrote one.
    (r,) = _anchor(_item("", [40, 99], evidence_offset_sec=12.0)).items
    assert (r.evidence_offset_sec, r.evidence_end_sec) == (None, None)


def test_without_line_numbers_the_ais_time_is_used_to_find_a_repeated_quote() -> None:
    lines = [*_LINES, ("A", 56.0, 58.0, "Thank you for calling, this call is recorded for quality purposes.")]
    t = Transcript(transcript_id="t", duration_sec=58.0, text="",
                   utterances=[Utterance(speaker=s, start_sec=a, end_sec=b, text=x) for s, a, b, x in lines])
    (r,) = _anchor(_item("this call is recorded", [], evidence_offset_sec=56.0), transcript=t).items
    assert (r.evidence_offset_sec, r.evidence_end_sec) == (56.0, 58.0)


def test_redaction_placeholders_match_as_written() -> None:
    t = Transcript(transcript_id="t", duration_sec=5.0, text="", utterances=[
        Utterance(speaker="A", start_sec=1.0, end_sec=5.0, text="Am I speaking with [PERSON_NAME]?")
    ])
    (r,) = _anchor(_item("speaking with [PERSON_NAME]", [1, 1]), transcript=t).items
    assert r.quote_verified is True


def test_a_call_audited_from_the_recording_alone_keeps_the_ais_own_estimate() -> None:
    (r,) = _anchor(_item("said the balance", [], evidence_offset_sec=21.0), transcript=None).items
    assert (r.evidence_offset_sec, r.evidence_end_sec, r.quote_verified) == (21.0, None, None)


def test_an_objection_gets_the_stretch_from_raising_it_to_the_agents_answer() -> None:
    row = ObjectionRow(objection="Can't pay right now", handling="PARTIAL", lines=[6, 7])
    out = _anchor(objections=[row, ObjectionRow(objection="x", handling="WELL", lines=[0])])
    assert (out.objections[0].start_sec, out.objections[0].end_sec) == (31.5, 52.0)
    assert (out.objections[1].start_sec, out.objections[1].end_sec) == (None, None)


def test_the_ai_is_asked_for_line_numbers_but_never_for_the_times_set_in_code() -> None:
    schema = str(QuickAuditOut.model_json_schema())
    assert "evidence_lines" in schema and "'lines'" in schema
    for computed in ("evidence_end_sec", "quote_verified", "start_sec", "end_sec"):
        assert f"'{computed}'" not in schema
    # The audit's transcript is numbered; the other agents' transcripts are unchanged.
    numbered = transcript_block(TRANSCRIPT, "data", numbered=True)
    assert "L1 [A @ 0s] Thank you for calling" in numbered and "L8 [B @ 52s]" in numbered
    assert "L1 " not in transcript_block(TRANSCRIPT, "data")
    _static, call_text = GeminiQuickAuditor(
        client=None, model="m", retry=None  # type: ignore[arg-type]
    )._prompt(TRANSCRIPT, [], None, None)
    assert "L3 [A @ 6s]" in call_text


def test_the_local_recording_route_is_dev_only_and_serves_byte_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import dev_media
    from app.config import Settings

    prod = Settings.model_validate({"ENV": "production", "R2_ENDPOINT_URL": ""})
    with_r2 = Settings.model_validate({"ENV": "local", "R2_ENDPOINT_URL": "https://r2.example"})
    local = Settings.model_validate({"ENV": "local", "R2_ENDPOINT_URL": ""})
    assert not dev_media.enabled(prod) and not dev_media.enabled(with_r2)
    assert dev_media.enabled(local)

    (tmp_path / "recordings" / "p").mkdir(parents=True)
    (tmp_path / "recordings" / "p" / "call.wav").write_bytes(bytes(range(256)) * 4)
    (tmp_path / "secret.txt").write_text("no")
    monkeypatch.setattr(dev_media.settings, "dev_storage_dir", str(tmp_path))
    app = FastAPI()
    app.include_router(dev_media.router)
    web = TestClient(app)
    part = web.get("/_dev/recordings/p/call.wav", headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == bytes(range(10, 20))
    assert web.get("/_dev/recordings/%2E%2E/secret.txt").status_code == 404
    assert web.get("/_dev/recordings/p/%2E%2E/%2E%2E/secret.txt").status_code == 404
    assert web.get("/_dev/recordings/p/missing.wav").status_code == 404


def test_a_short_quote_inside_a_long_line_plays_near_its_own_moment() -> None:
    # The transcription merged 80 seconds of the agent into one line.
    words = [f"word{n}" for n in range(200)]
    words[150:154] = ["may", "i", "know", "why"]
    t = Transcript(transcript_id="t", duration_sec=100.0, text="", utterances=[
        Utterance(speaker="B", start_sec=0.0, end_sec=10.0, text="Hello."),
        Utterance(speaker="A", start_sec=10.0, end_sec=90.0, text=" ".join(words)),
    ])
    (r,) = _anchor(_item("May I know why?", [2, 2]), transcript=t).items
    # Its words are three quarters of the way through: about 70 s, give or take the margin.
    assert r.quote_verified is True
    assert 65.0 <= r.evidence_offset_sec <= 70.0 <= r.evidence_end_sec <= 74.0  # type: ignore[operator]
    # With no quote to place, the whole cited line plays.
    (r,) = _anchor(_item("", [2, 2]), transcript=t).items
    assert (r.evidence_offset_sec, r.evidence_end_sec) == (10.0, 90.0)
