"""QA scorecards: scoring maths, the builder, the audit pipeline, the dashboard, retention.

The scorecard score is tied to agent incentives, so the properties pinned here are the ones
an agent or supervisor would argue about: nothing that did not apply can cost marks, the
model never does the arithmetic, a stored score never changes when the scorecard is edited,
and results outlive the recording.
"""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.api import audits as audits_api
from app.api import insights as insights_api
from app.api import transcripts as transcripts_api
from app.checklists.service import create_default_checklist
from app.config import get_settings
from app.db import session_scope
from app.judge.client import StubJudge
from app.judge.gemini import AudioRef
from app.judge.merged import StubMerged
from app.judge.narrative import StubNarrative
from app.judge.quick_audit import (
    AuditItem,
    AuditItemResult,
    ImprovePoint,
    ObjectionRow,
    QuickAuditOut,
    StubQuickAuditor,
)
from app.judge.routing import RoutingConfig
from app.models import (
    Agent,
    Call,
    CallAudit,
    CallAuditItem,
    Job,
    JobState,
    Portfolio,
    Report,
    Scorecard,
)
from app.orchestration import queue
from app.orchestration.engine import EngineDeps, default_make_daily_cap, process_one
from app.orchestration.handlers import JobView, handle_audit, handle_judge
from app.orchestration.stubs import StubStt
from app.ratelimit import build_limiters
from app.ratelimit.backoff import FatalError
from app.retention import run_once
from app.scorecards import audit as audit_mod
from app.scorecards import insights as insights_mod
from app.scorecards import reapply as reapply_mod
from app.scorecards import scoring, service
from app.scorecards.audit import MAX_BULLETS, MAX_SUMMARY_CHARS
from app.scorecards.scoring import ItemSpec
from app.scorecards.templates import TEMPLATES
from app.storage import FakeStorage, transcript_key
from app.stt import Transcript, Utterance

_CFG = RoutingConfig(confidence_threshold=0.75, min_evidence_chars=24, max_escalation_fraction=0.6)
_TRANSCRIPT = Transcript(
    transcript_id="t-1",
    duration_sec=120.0,
    text="Agent and consumer talk.",
    utterances=[Utterance(speaker="A", start_sec=0.0, end_sec=3.0, text="Hello, recorded line.")],
)


# ── scoring: pure maths ─────────────────────────────────────────────────────────────────────
def _spec(weight: float, **kw: object) -> ItemSpec:
    return ItemSpec(id=uuid.uuid4(), weight=weight, **kw)  # type: ignore[arg-type]


def test_yes_no_partial_points() -> None:
    a, b, c = _spec(10), _spec(10), _spec(10, scoring="SUBJECTIVE")
    out = scoring.score([a, b, c], {a.id: "YES", b.id: "NO", c.id: "PARTIAL"})
    assert (out.points_awarded, out.points_possible) == (15.0, 30.0)
    assert out.score_pct == 50.0


def test_na_and_non_auditable_never_reduce_the_score() -> None:
    """An item that did not apply leaves BOTH the numerator and the denominator."""
    a, b, c = _spec(40), _spec(30), _spec(30)
    out = scoring.score([a, b, c], {a.id: "YES", b.id: "NA", c.id: "NON_AUDITABLE"})
    assert out.points_possible == 40.0
    assert out.score_pct == 100.0


def test_a_call_that_ended_early_can_score_full_marks() -> None:
    """Everything reached was right; everything after the hang-up is NA."""
    specs = [_spec(5) for _ in range(20)]
    outcomes = {s.id: ("YES" if i < 4 else "NA") for i, s in enumerate(specs)}
    out = scoring.score(specs, outcomes)
    assert out.score_pct == 100.0
    assert out.points_possible == 20.0


def test_partial_on_an_objective_item_is_a_no() -> None:
    """Objective = all or nothing. The model cannot hand out half marks there."""
    item = _spec(10, scoring="OBJECTIVE")
    out = scoring.score([item], {item.id: "PARTIAL"})
    assert out.items[0].outcome == "NO"
    assert out.score_pct == 0.0


def test_an_item_flagged_non_auditable_is_excluded_whatever_the_model_says() -> None:
    crm = _spec(50, auditable=False)
    spoken = _spec(50)
    out = scoring.score([crm, spoken], {crm.id: "NO", spoken.id: "YES"})
    assert out.items[0].outcome == "NON_AUDITABLE"
    assert out.score_pct == 100.0


def test_a_missing_or_garbled_outcome_is_excluded_not_zeroed() -> None:
    """No usable judgement must never silently cost the agent marks."""
    a, b, c = _spec(10), _spec(10), _spec(10)
    out = scoring.score([a, b, c], {a.id: "YES", b.id: "maybe"})
    assert [i.outcome for i in out.items] == ["YES", "NON_AUDITABLE", "NON_AUDITABLE"]
    assert out.score_pct == 100.0


def test_nothing_scorable_is_not_scored_rather_than_zero() -> None:
    a = _spec(10)
    out = scoring.score([a], {a.id: "NA"})
    assert out.score_pct is None
    assert scoring.passed(out.score_pct, 70) is None


def test_hrd_counts_only_scored_items_and_only_a_no_is_a_failure() -> None:
    h1, h2, h3, h4 = (_spec(5, severity="HRD", scoring="SUBJECTIVE") for _ in range(4))
    m1 = _spec(5, severity="MRD")
    out = scoring.score(
        [h1, h2, h3, h4, m1],
        {h1.id: "YES", h2.id: "NO", h3.id: "NA", h4.id: "PARTIAL", m1.id: "NO"},
    )
    assert out.hrd_total == 3  # the NA one was never checked
    assert out.hrd_failed == 1  # PARTIAL loses marks but is not an HRD failure


def test_pass_mark_is_inclusive() -> None:
    assert scoring.passed(70.0, 70) is True
    assert scoring.passed(69.9, 70) is False


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t["key"])
def test_built_in_templates_are_well_formed(template: dict[str, object]) -> None:
    items = template["items"]
    assert isinstance(items, list) and items
    assert round(sum(i["weight"] for i in items), 6) == 100
    assert all(i["severity"] in scoring.SEVERITIES for i in items)
    assert all(i["scoring"] in scoring.SCORING_TYPES for i in items)
    assert any(i["severity"] == "HRD" for i in items)
    assert all(str(i["text"]).strip() and str(i["guidance"]).strip() for i in items)


def test_templates_use_only_hrd_and_lrd() -> None:
    """Confirmed by the process owner: an item that was not marked is LRD, not MRD."""
    for template in TEMPLATES:
        assert {i["severity"] for i in template["items"]} == {"HRD", "LRD"}, template["key"]


# ── helpers ─────────────────────────────────────────────────────────────────────────────────
async def _login(client: AsyncClient, email: str, **kw: object) -> dict[str, str]:
    resp = await client.post("/auth/dev-login", json={"email": email, **kw})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _portfolio(client: AsyncClient, admin: dict[str, str]) -> str:
    return str((await client.post("/portfolios", json={"name": "P"}, headers=admin)).json()["id"])


_ITEMS = [
    {"text": "Greeting", "weight": 20, "severity": "LRD", "scoring": "OBJECTIVE"},
    {"text": "Mini-Miranda", "weight": 30, "severity": "HRD", "scoring": "OBJECTIVE"},
    {"text": "Negotiation", "weight": 30, "severity": "MRD", "scoring": "SUBJECTIVE"},
    {"text": "CRM notes", "weight": 20, "severity": "HRD", "auditable": False},
]


async def _create(
    client: AsyncClient, pid: str, headers: dict[str, str], name: str = "Card"
) -> dict[str, object]:
    resp = await client.post(
        f"/portfolios/{pid}/scorecards",
        json={"name": name, "pass_threshold": 70, "items": _ITEMS},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


async def _seed_call(pid: str, *, option: str = "QUICK_AUDIT", name: str = "call.mp3",
                     agent: str = "Agent A", created_at: datetime | None = None) -> uuid.UUID:
    async with session_scope() as s:
        a = await s.scalar(
            select(Agent).where(Agent.portfolio_id == uuid.UUID(pid), Agent.name == agent)
        )
        if a is None:
            a = Agent(portfolio_id=uuid.UUID(pid), name=agent)
            s.add(a)
            await s.flush()
        call = Call(
            agent_id=a.id, portfolio_id=uuid.UUID(pid), r2_audio_uri=f"{pid}/{a.id}/{name}",
            original_filename=name, option=option,
        )
        if created_at is not None:
            call.created_at = created_at
        s.add(call)
        await s.flush()
        return call.id


class _FixedAuditor:
    """Returns a scripted outcome per item position (Q1, Q2, ...)."""

    def __init__(self, outcomes: dict[str, str], **note: object) -> None:
        self._outcomes = outcomes
        self._note = note
        # Tracked metrics: the reason the scripted model gives for a "NO" (ref -> label).
        self._categories: dict[str, str] = dict(note.get("categories") or {})  # type: ignore[call-overload]
        # Items the scripted model is unsure about (ref -> what is unclear).
        self._reviews: dict[str, str] = dict(note.get("reviews") or {})  # type: ignore[call-overload]
        # Evidence the scripted model cites (ref -> (quote, [first line, last line])).
        self._evidence: dict[str, tuple[str, list[int]]] = dict(note.get("evidence") or {})  # type: ignore[call-overload]
        self.seen: list[AuditItem] = []
        self.calls = 0
        self.system_prompt: str | None = None
        self.process_brief: str | None = None
        self.call_types: list[tuple[str, str]] | None = None

    async def audit(
        self,
        *,
        transcript: Transcript | None,
        items: list[AuditItem],
        audio: AudioRef | None = None,
        kb: object = None,
        system_prompt: str | None = None,
        process_brief: str | None = None,
        call_types: list[tuple[str, str]] | None = None,
        model: str | None = None,
        thinking: str | None = None,
    ) -> QuickAuditOut:
        self.seen = items
        self.calls += 1
        self.transcript = transcript
        self.audio = audio
        self.kb = kb
        self.model = model
        self.system_prompt = system_prompt
        self.process_brief = process_brief
        self.call_types = call_types
        return QuickAuditOut(
            executive_summary=str(self._note.get("summary", "Short summary.")),
            call_outcome="Promise to pay",
            agent_speaker="A",
            call_type=str(self._note.get("call_type", "")),
            call_type_reason=str(self._note.get("call_type_reason", "")),
            did_well=list(self._note.get("did_well", ["Verified the consumer."])),  # type: ignore[call-overload]
            improve=[ImprovePoint(issue="Skipped the disclosure.", instead="Read it in full.")],
            objections=[
                ObjectionRow(
                    objection="I cannot afford it", category="Cannot Afford", handling="FAILED",
                    agent_did="Ended the call", missing="No rebuttal",
                    rebuttal="What can you manage?",
                    lines=list(self._note.get("objection_lines", [])),  # type: ignore[call-overload]
                )
            ],
            items=[
                AuditItemResult(
                    item_id=ref,
                    outcome=outcome,  # type: ignore[arg-type]
                    reason="because",
                    reason_category=self._categories.get(ref, ""),
                    needs_review=ref in self._reviews,
                    review_reason=self._reviews.get(ref, ""),
                    evidence_quote=self._evidence.get(ref, ("", []))[0],
                    evidence_lines=self._evidence.get(ref, ("", []))[1],
                )
                for ref, outcome in self._outcomes.items()
            ],
        )


async def _run(
    pid: str, call_id: uuid.UUID, auditor: object, *, full: bool = False,
    transcript: Transcript = _TRANSCRIPT,
) -> None:
    storage = FakeStorage()
    storage.transcripts[transcript_key(call_id)] = transcript
    job = JobView(
        id=uuid.uuid4(), call_id=call_id, portfolio_id=uuid.UUID(pid),
        transcript_id="t-1", audio_uri="x", transcript_uri="stored",
    )
    async with session_scope() as session:
        await handle_judge(
            job,
            session=session,
            limiters=build_limiters(get_settings().ratelimit),
            stt=None,  # type: ignore[arg-type]
            storage=storage,
            judge=StubJudge(),
            routing_config=_CFG,
            merged=StubMerged() if full else None,
            rewriter=StubNarrative() if full else None,
            quick_auditor=auditor,  # type: ignore[arg-type]
        )


# ── builder API ─────────────────────────────────────────────────────────────────────────────
async def test_first_scorecard_is_switched_on_and_only_one_is_ever_in_use(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    first = await _create(client, pid, admin, "First")
    second = await _create(client, pid, admin, "Second")
    assert first["in_use"] is True and second["in_use"] is False
    assert first["total_weight"] == 100 and first["hrd_count"] == 2

    resp = await client.post(
        f"/portfolios/{pid}/scorecards/{second['id']}/in-use", json={"on": True}, headers=admin
    )
    assert resp.status_code == 200, resp.text
    listing = (await client.get(f"/portfolios/{pid}/scorecards", headers=admin)).json()
    assert {c["name"]: c["in_use"] for c in listing} == {"First": False, "Second": True}


async def test_an_item_with_no_severity_is_low_risk(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    resp = await client.post(
        f"/portfolios/{pid}/scorecards",
        json={"name": "Bare", "items": [{"text": "Greeting", "weight": 5}]},
        headers=admin,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["items"][0]["severity"] == "LRD"
    assert resp.json()["hrd_count"] == 0


async def test_items_keep_the_order_they_were_saved_in(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    detail = (await client.get(f"/portfolios/{pid}/scorecards/{card['id']}", headers=admin)).json()
    assert [i["text"] for i in detail["items"]] == [i["text"] for i in _ITEMS]


async def test_templates_are_offered(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    templates = (await client.get(f"/portfolios/{pid}/scorecard-templates", headers=admin)).json()
    assert {t["key"] for t in templates} == {
        "ability_cascade", "asset_recovery", "credit_control", "key2_recovery",
        "customer_service", "sales",
    }
    # Every template says what its process is, so the AI is not left to guess.
    assert all(t["process_brief"] and t["group"] for t in templates)


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "X", "items": []},
        {"name": " ", "items": _ITEMS},
        {"name": "X", "items": [{"text": "a", "weight": 0}]},
        {"name": "X", "items": [{"text": " ", "weight": 5}]},
        {"name": "X", "items": [{"text": "a", "weight": 5, "severity": "URGENT"}]},
        {"name": "X", "pass_threshold": 101, "items": _ITEMS},
    ],
)
async def test_invalid_scorecards_are_rejected(client: AsyncClient, bad: dict[str, object]) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    resp = await client.post(f"/portfolios/{pid}/scorecards", json=bad, headers=admin)
    assert resp.status_code == 422, resp.text


async def test_supervisors_build_agents_cannot_and_only_admins_delete(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    supervisor = await _login(client, "sup@example.com", role="SUPERVISOR")
    agent = await _login(client, "agent@example.com", role="AGENT")

    card = await _create(client, pid, supervisor)
    body = {"name": "Nope", "items": _ITEMS}
    assert (
        await client.post(f"/portfolios/{pid}/scorecards", json=body, headers=agent)
    ).status_code == 403
    assert (await client.get(f"/portfolios/{pid}/scorecards", headers=agent)).status_code == 403
    url = f"/portfolios/{pid}/scorecards/{card['id']}"
    assert (await client.delete(url, headers=supervisor)).status_code == 403
    assert (await client.delete(url, headers=admin)).status_code == 204
    assert (await client.get(f"/portfolios/{pid}/scorecards", headers=admin)).json() == []


async def test_editing_an_unused_scorecard_changes_it_in_place(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    resp = await client.put(
        f"/portfolios/{pid}/scorecards/{card['id']}",
        json={"name": "Renamed", "pass_threshold": 80, "items": _ITEMS[:2]},
        headers=admin,
    )
    saved = resp.json()
    assert resp.status_code == 200, resp.text
    assert (saved["id"], saved["version"], saved["name"]) == (card["id"], 1, "Renamed")
    assert saved["pass_threshold"] == 80 and saved["item_count"] == 2


async def test_editing_a_scorecard_that_scored_a_call_publishes_a_new_version(
    client: AsyncClient,
) -> None:
    """The stored score must keep pointing at the items and weights it was computed from."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES"}))

    resp = await client.put(
        f"/portfolios/{pid}/scorecards/{card['id']}",
        json={"name": "Card", "pass_threshold": 90, "items": _ITEMS[:1]},
        headers=admin,
    )
    saved = resp.json()
    assert saved["id"] != card["id"] and saved["version"] == 2
    assert saved["in_use"] is True, "the new version takes over scoring"

    async with session_scope() as s:
        old = await s.get(Scorecard, uuid.UUID(str(card["id"])))
        audit = await s.scalar(select(CallAudit).where(CallAudit.call_id == call_id))
        kept = await s.scalar(
            select(func.count()).select_from(CallAuditItem).where(
                CallAuditItem.audit_id == audit.id  # type: ignore[union-attr]
            )
        )
    assert old is not None and old.status == "archived" and old.in_use is False
    assert audit is not None and audit.scorecard_id == old.id
    assert (audit.score_pct, audit.pass_threshold) == (100.0, 70)  # history is not rewritten
    assert kept == 4
    listing = (await client.get(f"/portfolios/{pid}/scorecards", headers=admin)).json()
    assert [c["version"] for c in listing] == [2], "only the current version is listed"


# ── audit pipeline ──────────────────────────────────────────────────────────────────────────
async def test_quick_audit_scores_in_code_and_stores_the_result(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid, name="AGT-7_call.mp3")
    auditor = _FixedAuditor({"Q1": "YES", "Q2": "NO", "Q3": "PARTIAL", "Q4": "YES"})
    await _run(pid, call_id, auditor)

    # The CRM item is never even shown to the model.
    assert [i.ref for i in auditor.seen] == ["Q1", "Q2", "Q3"]

    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    # 20 (yes) + 0 (no) + 15 (partial) of 80 scorable; the 20-point CRM item is excluded.
    assert (detail["points_awarded"], detail["points_possible"]) == (35.0, 80.0)
    assert detail["score_pct"] == 43.8 and detail["passed"] is False
    assert (detail["hrd_failed"], detail["hrd_total"]) == (1, 1)
    assert [i["outcome"] for i in detail["items"]] == ["YES", "NO", "PARTIAL", "NON_AUDITABLE"]
    assert [i["text"] for i in detail["items"]] == [i["text"] for i in _ITEMS]
    assert detail["original_filename"] == "AGT-7_call.mp3"
    assert detail["objections"][0]["category"] == "cannot afford"
    assert detail["report_id"] is None, "QUICK_AUDIT produces no detailed report"

    async with session_scope() as s:
        assert await s.scalar(select(func.count()).select_from(Report)) == 0


async def test_an_item_the_ai_is_unsure_about_is_flagged_for_a_human(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    auditor = _FixedAuditor(
        {"Q1": "YES", "Q2": "YES", "Q3": "YES"},
        reviews={"Q2": "The disclosure is partly inaudible at 0:41."},
    )
    await _run(pid, call_id, auditor)

    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert detail["needs_review"] is True
    flags = [(i["needs_review"], i["review_reason"]) for i in detail["items"]]
    assert flags == [
        (False, None),
        (True, "The disclosure is partly inaudible at 0:41."),
        (False, None),
        (False, None),
    ]
    # The outcome still stands and still counts: the flag asks for a check, it scores nothing.
    assert detail["items"][1]["outcome"] == "YES" and detail["score_pct"] == 100.0
    rows = (await client.get(f"/portfolios/{pid}/audits", headers=admin)).json()
    assert rows[0]["needs_review"] is True

    # A re-run where the model is sure clears it.
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES"}))
    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert detail["needs_review"] is False
    assert not any(i["needs_review"] for i in detail["items"])


async def test_evidence_is_pinned_to_its_stretch_of_the_recording(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    transcript = Transcript(
        transcript_id="t-1", duration_sec=40.0, text="", utterances=[
            Utterance(speaker="A", start_sec=0.0, end_sec=4.0, text="Hello, recorded line."),
            Utterance(speaker="B", start_sec=4.5, end_sec=9.0, text="I cannot afford it."),
            Utterance(speaker="A", start_sec=9.5, end_sec=21.0, text="Okay, bye then."),
            Utterance(speaker="B", start_sec=21.5, end_sec=24.0, text="Bye."),
        ],
    )
    auditor = _FixedAuditor(
        {"Q1": "YES", "Q2": "NO", "Q3": "YES"},
        evidence={
            "Q1": ("Hello, recorded line.", [1, 1]),
            "Q2": ("Okay, bye then.", [1, 1]),  # cited one line off: corrected to line 3
            "Q3": ("I will call you back tomorrow", [4, 4]),  # not in the transcript
        },
        reviews={"Q3": "Mostly talked over."},
        objection_lines=[2, 3],
    )
    await _run(pid, call_id, auditor, transcript=transcript)

    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    clips = [
        (i["evidence_offset_sec"], i["evidence_end_sec"], i["quote_verified"])
        for i in detail["items"]
    ]
    assert clips == [
        (0.0, 4.0, True), (9.5, 21.0, True), (21.5, 24.0, False), (None, None, None)
    ]
    objection = detail["objections"][0]
    assert (objection["start_sec"], objection["end_sec"]) == (4.5, 21.0)


async def test_unknown_refs_and_outcomes_from_the_model_never_cost_marks(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    # Q2 missing entirely, an invented ref, and lower-case / padded refs.
    await _run(pid, call_id, _FixedAuditor({" q1 ": "YES", "Q99": "NO", "Q3": "YES"}))
    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert [i["outcome"] for i in detail["items"]] == [
        "YES", "NON_AUDITABLE", "YES", "NON_AUDITABLE"
    ]
    assert detail["score_pct"] == 100.0


async def test_the_coaching_note_is_kept_short_whatever_the_model_returns(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    auditor = _FixedAuditor(
        {"Q1": "YES"}, summary="word " * 400, did_well=[f"point {i}" for i in range(9)]
    )
    await _run(pid, call_id, auditor)
    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert len(detail["executive_summary"]) <= MAX_SUMMARY_CHARS
    assert len(detail["did_well"]) == MAX_BULLETS


async def test_quick_audit_without_a_scorecard_fails_clearly(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    call_id = await _seed_call(pid)
    with pytest.raises(FatalError, match="No QA scorecard is switched on"):
        await _run(pid, call_id, StubQuickAuditor())


async def test_a_quick_audit_upload_is_refused_up_front_without_a_scorecard(
    client: AsyncClient,
) -> None:
    """Refused before any bytes are stored, not after transcription has been paid for."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    aid = (
        await client.post(f"/portfolios/{pid}/agents", json={"name": "A"}, headers=admin)
    ).json()["id"]
    resp = await client.post(
        f"/portfolios/{pid}/agents/{aid}/recordings",
        files={"files": ("a.mp3", b"abc", "audio/mpeg")},
        data={"option": "QUICK_AUDIT"},
        headers=admin,
    )
    assert resp.status_code == 400 and "scorecard" in resp.json()["detail"].lower()


async def test_a_full_report_call_also_gets_the_audit_when_a_scorecard_is_in_use(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    async with session_scope() as s:
        await create_default_checklist(s, uuid.UUID(pid))
    call_id = await _seed_call(pid, option="FULL")
    await _run(pid, call_id, StubQuickAuditor(), full=True)

    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert detail["report_id"] is not None, "the detailed report is still produced"
    assert detail["score_pct"] is not None

    aid = detail["agent_id"]
    calls = (await client.get(f"/portfolios/{pid}/agents/{aid}/calls", headers=admin)).json()
    assert calls[0]["has_audit"] is True and calls[0]["audit_score"] == detail["score_pct"]


async def test_without_a_scorecard_nothing_changes_for_existing_reports(
    client: AsyncClient,
) -> None:
    """The feature is opt-in per process: no scorecard, no audit, same report as before."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    async with session_scope() as s:
        await create_default_checklist(s, uuid.UUID(pid))
    call_id = await _seed_call(pid, option="FULL")
    await _run(pid, call_id, StubQuickAuditor(), full=True)

    async with session_scope() as s:
        assert await s.scalar(select(func.count()).select_from(Report)) == 1
        assert await s.scalar(select(func.count()).select_from(CallAudit)) == 0
    resp = await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)
    assert resp.status_code == 404


async def test_re_running_a_call_replaces_its_audit(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    await _run(pid, call_id, _FixedAuditor({"Q1": "NO", "Q2": "NO", "Q3": "NO"}))
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES"}))
    async with session_scope() as s:
        audits = list(await s.scalars(select(CallAudit).where(CallAudit.call_id == call_id)))
    assert len(audits) == 1 and audits[0].score_pct == 100.0


# ── dashboard ───────────────────────────────────────────────────────────────────────────────
async def _dashboard_fixture(client: AsyncClient) -> tuple[str, dict[str, str]]:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    now = datetime.now(UTC)
    plan = [
        ("good.mp3", "Asha", {"Q1": "YES", "Q2": "YES", "Q3": "YES"}, now - timedelta(days=1)),
        ("hrd.mp3", "Asha", {"Q1": "YES", "Q2": "NO", "Q3": "YES"}, now - timedelta(days=3)),
        ("=weak.mp3", "Bilal", {"Q1": "NO", "Q2": "YES", "Q3": "PARTIAL"},
         now - timedelta(days=20)),
        ("dropped.mp3", "Bilal", {"Q1": "NA", "Q2": "NA", "Q3": "NA"}, now - timedelta(days=40)),
    ]
    for name, agent, outcomes, when in plan:
        call_id = await _seed_call(pid, name=name, agent=agent, created_at=when)
        await _run(pid, call_id, _FixedAuditor(outcomes))
    return pid, admin


async def test_dashboard_rows_kpis_filters_and_sorting(client: AsyncClient) -> None:
    pid, admin = await _dashboard_fixture(client)
    base = f"/portfolios/{pid}/audits"

    everything = await client.get(base, headers=admin)
    assert everything.headers["X-Total-Count"] == "4"
    assert [r["original_filename"] for r in everything.json()] == [
        "good.mp3", "hrd.mp3", "=weak.mp3", "dropped.mp3"  # newest first
    ]

    stats = (await client.get(f"{base}/stats", headers=admin)).json()
    assert (stats["calls"], stats["scored"], stats["passed"]) == (4, 3, 1)
    assert stats["avg_score"] == round((100 + 62.5 + 56.2) / 3, 1)
    assert stats["hrd_failed_calls"] == 1
    assert (stats["hrd_failed_items"], stats["hrd_total_items"]) == (1, 3)
    assert stats["hrd_fail_pct"] == 33.3
    assert {a["agent_name"]: a["calls"] for a in stats["agents"]} == {"Asha": 2, "Bilal": 2}

    week = (await client.get(base, params={"days": 7}, headers=admin)).json()
    assert {r["original_filename"] for r in week} == {"good.mp3", "hrd.mp3"}
    week_stats = (await client.get(f"{base}/stats", params={"days": 7}, headers=admin)).json()
    assert week_stats["calls"] == 2, "the KPI tiles follow the same filter as the table"

    async def fetch(**params: str) -> list[str]:
        rows = (await client.get(base, params=params, headers=admin)).json()
        return [r["original_filename"] for r in rows]

    assert await fetch(result="HRD_FAIL") == ["hrd.mp3"]
    assert await fetch(result="PASS") == ["good.mp3"]
    assert await fetch(result="NOT_SCORED") == ["dropped.mp3"]
    assert set(await fetch(result="FAIL")) == {"hrd.mp3", "=weak.mp3"}
    assert await fetch(q="WEAK") == ["=weak.mp3"]
    # Worst first; a call that was not scored sorts last, never as a zero.
    assert await fetch(sort="score", dir="asc") == [
        "=weak.mp3", "hrd.mp3", "good.mp3", "dropped.mp3"
    ]
    assert (await fetch(sort="hrd", dir="desc"))[0] == "hrd.mp3"
    assert (await client.get(base, params={"result": "BOGUS"}, headers=admin)).status_code == 400


async def test_custom_dates_are_inclusive_and_follow_the_viewers_timezone() -> None:
    pid = uuid.uuid4()
    f = audits_api.build_filter(pid, date_from="2026-11-01", date_to="2026-11-02", tz_offset=-330)
    # India (UTC+5:30): the local day starts at 18:30 UTC the evening before.
    assert f.date_from == datetime(2026, 10, 31, 18, 30, tzinfo=UTC)
    assert f.date_to == datetime(2026, 11, 2, 18, 30, tzinfo=UTC)


async def test_export_has_the_recording_name_and_neutralises_formulas(
    client: AsyncClient,
) -> None:
    pid, admin = await _dashboard_fixture(client)
    summary = await client.get(f"/portfolios/{pid}/audits/export.csv", headers=admin)
    assert summary.status_code == 200 and "text/csv" in summary.headers["content-type"]
    text = summary.text
    assert "Recording,Uploaded (UTC),Agent,Call type,Score %" in text
    assert "good.mp3" in text and "'=weak.mp3" in text  # leading "=" is made inert
    assert len(text.strip().splitlines()) == 5

    items = await client.get(
        f"/portfolios/{pid}/audits/export.csv", params={"detail": "items"}, headers=admin
    )
    assert len(items.text.strip().splitlines()) == 1 + 4 * 4  # header + calls x items
    assert "NON_AUDITABLE" in items.text


async def test_agents_can_open_an_audit_but_not_the_dashboard(client: AsyncClient) -> None:
    pid, admin = await _dashboard_fixture(client)
    agent = await _login(client, "agent@example.com", role="AGENT")
    rows = (await client.get(f"/portfolios/{pid}/audits", headers=admin)).json()
    call_id = rows[0]["call_id"]
    assert (
        await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=agent)
    ).status_code == 200
    assert (await client.get(f"/portfolios/{pid}/audits", headers=agent)).status_code == 403
    assert (await client.get(f"/portfolios/{pid}/insights", headers=agent)).status_code == 403


# ── insights ────────────────────────────────────────────────────────────────────────────────
async def test_insights_show_where_marks_are_lost(client: AsyncClient) -> None:
    pid, admin = await _dashboard_fixture(client)
    data = (await client.get(f"/portfolios/{pid}/insights", headers=admin)).json()
    assert data["calls_total"] == 4
    missed = {m["text"]: m for m in data["missed_items"]}
    assert set(missed) == {"Greeting", "Mini-Miranda", "Negotiation"}
    assert (missed["Mini-Miranda"]["no"], missed["Mini-Miranda"]["scored"]) == (1, 3)
    assert missed["Mini-Miranda"]["severity"] == "HRD"
    assert missed["Negotiation"]["partial"] == 1
    assert data["objections"][0] == {
        "category": "cannot afford", "count": 4, "well": 0, "partial": 0, "failed": 4,
        "example": "I cannot afford it", "rebuttal": "What can you manage?",
    }
    assert data["coaching"][0]["instead"] == "Read it in full."


async def test_ask_answers_from_the_calls_in_scope_only(client: AsyncClient) -> None:
    pid, admin = await _dashboard_fixture(client)
    resp = await client.post(
        f"/portfolios/{pid}/insights/ask",
        json={"question": "What are Asha's common mistakes?", "days": 7},
        headers=admin,
    )
    body = resp.json()
    assert resp.status_code == 200, resp.text
    assert (body["calls_considered"], body["calls_total"]) == (2, 2)
    assert body["scope"] == "last 7 days" and body["ai"] is False

    empty = await client.post(
        f"/portfolios/{pid}/insights/ask",
        json={"question": "Anything?", "date_from": "2001-01-01", "date_to": "2001-01-02"},
        headers=admin,
    )
    assert empty.json()["calls_considered"] == 0
    assert "no audited calls" in empty.json()["answer"]


async def test_ask_gives_the_model_exact_figures_instead_of_letting_it_count(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model counting call blocks gets totals wrong, and a wrong number in front of a
    manager destroys trust. The figures are computed in code and handed over as FACTS."""
    pid, admin = await _dashboard_fixture(client)
    seen: dict[str, str] = {}

    class _Capture:
        async def answer(
            self,
            *,
            question: str,
            digest: str,
            scope: str,
            history: list[dict[str, str]],
            system_prompt: str | None = None,
            model: str | None = None,
        ) -> str:
            seen["digest"] = digest
            seen["model"] = model or ""
            return "ok"

    monkeypatch.setattr(insights_api, "_answerer", _Capture())
    resp = await client.post(
        f"/portfolios/{pid}/insights/ask", json={"question": "Who needs coaching?"}, headers=admin
    )
    assert resp.status_code == 200 and resp.json()["ai"] is True
    digest = seen["digest"]
    facts, _, calls = digest.partition("CALLS (most recent first)")
    assert facts.startswith("FACTS (exact")
    assert "Overall: 4 calls audited; 3 scored; average score 72.9%; 1 met the pass mark" in facts
    assert (
        "- Asha: 2 calls; average 81.2%; 1 of 2 scored calls met the pass mark; 1 calls with"
        in facts
    )
    assert (
        "loses marks on: [HRD] Mini-Miranda (1 No, 0 Partial, out of 2 calls it applied to)"
        in facts
    )
    assert "- [HRD] Mini-Miranda: 1 No, 0 Partial, out of 3 calls it applied to (33.3%)" in facts
    assert "- cannot afford: raised 4 times; 0 handled well, 0 partly, 4 not handled" in facts
    assert calls.count("CALL | ") == 4 and "recording: good.mp3" in calls


def _capture_ask(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Stand in for the model and keep what the endpoint would have sent it."""
    seen: dict[str, str] = {}

    class _Capture:
        async def answer(
            self,
            *,
            question: str,
            digest: str,
            scope: str,
            history: list[dict[str, str]],
            system_prompt: str | None = None,
            model: str | None = None,
        ) -> str:
            seen["digest"] = digest
            seen["model"] = model or ""
            return "ok"

    monkeypatch.setattr(insights_api, "_answerer", _Capture())
    return seen


async def test_ask_facts_cover_what_the_model_got_wrong_without_them(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by putting real questions to the live model. Without these figures it gave the
    pass rate as the pass mark, could not say whether quality was improving, could not size
    a what-if, left out an agent, and borrowed a rebuttal from a different objection."""
    pid, admin = await _dashboard_fixture(client)
    seen = _capture_ask(monkeypatch)
    resp = await client.post(
        f"/portfolios/{pid}/insights/ask", json={"question": "Improving?"}, headers=admin
    )
    assert resp.status_code == 200, resp.text
    facts, _, calls = seen["digest"].partition("CALLS (most recent first)")

    # The pass mark is stated, and kept apart from the pass rate.
    assert "Pass mark: 70%." in facts
    assert "1 met the pass mark (pass rate 33.3% of scored calls)" in facts

    # The trend is computed, never left to the model to average from call blocks.
    assert (
        "- Last 14 days: 2 calls; average 81.2%; 1 met the pass mark; 1 calls with an HRD "
        "failure. The 14 days before: 1 calls; average 56.2%; 0 met the pass mark; 0 calls "
        "with an HRD failure. Change in average: +25 points."
    ) in facts
    assert "- Last 7 days: 2 calls; average 81.2%" in facts
    assert "The 7 days before: no audited calls." in facts
    assert facts.count("- Week of ") >= 3

    # What each missed item costs: hrd.mp3 lost 30 of 80 points on the Mini-Miranda, which
    # is 37.5 points on that call, 12.5 across the 3 scored calls, 18.8 across Asha's 2.
    assert (
        "- [HRD] Mini-Miranda: 1 No, 0 Partial, out of 3 calls it applied to (33.3%); worth "
        "30 points; meeting it on every call would lift the overall average score by about "
        "12.5 points"
    ) in facts
    assert (
        "loses marks on: [HRD] Mini-Miranda (1 No, 0 Partial, out of 2 calls it applied to); "
        "meeting it on every call would lift this agent's average by about 18.8 points"
    ) in facts

    # Who did not handle each objection, and the rebuttal recorded for it.
    assert (
        "- cannot afford: raised 4 times; 0 handled well, 0 partly, 4 not handled; not "
        'handled by: Asha 2, Bilal 2; a rebuttal that works: "What can you manage?"'
    ) in facts
    assert "| rebuttal that works: What can you manage?" in calls


async def test_ask_trend_never_compares_a_period_the_filter_cuts_short(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scoped to the last 14 days there is nothing "before" to compare 14 days with, so only
    the 7-against-7 comparison is offered."""
    pid, admin = await _dashboard_fixture(client)
    seen = _capture_ask(monkeypatch)
    resp = await client.post(
        f"/portfolios/{pid}/insights/ask",
        json={"question": "Improving?", "days": 14},
        headers=admin,
    )
    assert resp.status_code == 200, resp.text
    facts = seen["digest"].partition("CALLS (most recent first)")[0]
    assert "- Last 7 days: 2 calls" in facts
    assert "Last 14 days" not in facts and "Last 30 days" not in facts


def test_facts_say_so_when_the_pass_mark_changed_between_versions() -> None:
    stats = {
        "calls": 78, "scored": 78, "avg_score": 88.3, "passed": 68, "pass_rate": 87.2,
        "hrd_failed_calls": 22, "hrd_failed_items": 29, "hrd_total_items": 466,
        "hrd_fail_pct": 6.2, "agents": [],
    }
    facts = insights_mod.build_facts(stats, [], {}, [], pass_marks=[(70, 60), (80, 18)])
    assert "Pass mark: 70% for 60 calls, 80% for 18 calls" in facts
    monitor = {
        "text": "Empathy", "severity": "LRD", "monitor_only": True, "no": 2, "partial": 0,
        "scored": 4, "miss_rate": 50.0, "weight": 5.0, "score_gain": 0.0,
    }
    facts = insights_mod.build_facts(stats, [monitor], {}, [], pass_marks=[(70, 78)])
    assert "(50%); monitor only, it does not count in the score" in facts
    assert "would lift" not in facts


# ── retention ───────────────────────────────────────────────────────────────────────────────
async def test_retention_removes_the_media_and_keeps_the_results(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    old = await _seed_call(pid, name="old.mp3", created_at=datetime.now(UTC) - timedelta(days=45))
    new = await _seed_call(pid, name="new.mp3")
    for call_id in (old, new):
        await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES"}))

    storage = FakeStorage()
    async with session_scope() as s:
        old_key = (await s.get(Call, old)).r2_audio_uri  # type: ignore[union-attr]
        new_key = (await s.get(Call, new)).r2_audio_uri  # type: ignore[union-attr]
    storage.recordings[old_key] = b"old-audio"
    storage.recordings[new_key] = b"new-audio"
    storage.transcripts[transcript_key(old)] = _TRANSCRIPT
    monkeypatch.setattr(audits_api, "_storage", storage)

    async with session_scope() as s:
        assert await run_once(s, storage=storage, cutoff_days=30) == 1
    async with session_scope() as s:
        assert await run_once(s, storage=storage, cutoff_days=30) == 0, "purged exactly once"

    assert old_key not in storage.recordings and new_key in storage.recordings
    assert transcript_key(old) not in storage.transcripts

    # The audit, its score and its feedback are all still there.
    kept = await client.get(f"/portfolios/{pid}/calls/{old}/audit", headers=admin)
    assert kept.status_code == 200
    assert kept.json()["score_pct"] == 100.0 and kept.json()["media_purged"] is True
    assert kept.json()["did_well"] == ["Verified the consumer."]
    rows = (await client.get(f"/portfolios/{pid}/audits", headers=admin)).json()
    assert {r["original_filename"]: r["media_purged"] for r in rows} == {
        "old.mp3": True, "new.mp3": False
    }

    gone = await client.get(f"/portfolios/{pid}/calls/{old}/recording:download", headers=admin)
    assert gone.status_code == 410 and "retention" in gone.json()["detail"]
    still = await client.get(f"/portfolios/{pid}/calls/{new}/recording:download", headers=admin)
    assert still.status_code == 200 and new_key in still.json()["url"]


async def test_scorecard_service_in_use_lookup_ignores_deleted(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    await client.delete(f"/portfolios/{pid}/scorecards/{card['id']}", headers=admin)
    async with session_scope() as s:
        assert await service.get_in_use(s, uuid.UUID(pid)) is None
        assert await s.scalar(select(func.count()).select_from(Portfolio)) == 1


# ── deleting things that have audits ────────────────────────────────────────────────────────
async def test_a_portfolio_with_audits_can_be_deleted(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES"}))

    assert (await client.delete(f"/portfolios/{pid}", headers=admin)).status_code == 204
    async with session_scope() as s:
        for model in (Portfolio, Scorecard, Call, CallAudit, CallAuditItem):
            assert await s.scalar(select(func.count()).select_from(model)) == 0, model.__name__


async def test_the_audit_foreign_keys_are_deferred(client: AsyncClient) -> None:
    """Whether the delete above works with an IMMEDIATE check depends on the order Postgres
    runs the cascades in (trigger names, i.e. object ids), so it can pass in a fresh test
    database and fail in production. Pin the property that makes it reliable."""
    async with session_scope() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT conrelid::regclass::text, confrelid::regclass::text, "
                    "condeferrable, condeferred FROM pg_constraint WHERE contype = 'f' "
                    "AND conrelid::regclass::text IN ('call_audits', 'call_audit_items') "
                    "AND confrelid::regclass::text IN ('scorecards', 'scorecard_items')"
                )
            )
        ).all()
    assert sorted(tuple(r) for r in rows) == [
        ("call_audit_items", "scorecard_items", True, True),
        ("call_audits", "scorecards", True, True),
    ]


async def test_a_scorecard_that_scored_calls_cannot_be_hard_deleted(client: AsyncClient) -> None:
    """The deferred check still protects the scores: only a soft delete is possible."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES"}))
    with pytest.raises(IntegrityError):
        async with session_scope() as s:
            await s.execute(delete(Scorecard).where(Scorecard.id == uuid.UUID(str(card["id"]))))
    async with session_scope() as s:
        assert await s.scalar(select(func.count()).select_from(CallAudit)) == 1


async def test_deleting_a_call_removes_its_audit(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The delete endpoint builds its storage from settings. Pin it to a temp directory so
    # this test can never issue a delete against a real bucket configured in a local .env.
    monkeypatch.setattr(get_settings(), "r2_endpoint_url", "")
    monkeypatch.setattr(get_settings(), "dev_storage_dir", str(tmp_path))
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES"}))
    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    gone = await client.delete(
        f"/portfolios/{pid}/agents/{detail['agent_id']}/calls/{call_id}", headers=admin
    )
    assert gone.status_code == 204
    async with session_scope() as s:
        assert await s.scalar(select(func.count()).select_from(CallAudit)) == 0
        assert await s.scalar(select(func.count()).select_from(CallAuditItem)) == 0


def test_placeholder_evidence_is_dropped() -> None:
    from app.scorecards.audit import _quote

    assert _quote(":null") is None and _quote(" N/A ") is None and _quote("") is None
    assert _quote("I will call you back") == "I will call you back"


# ── monitor-only items ──────────────────────────────────────────────────────────────────────
def test_a_monitor_only_item_keeps_its_outcome_and_adds_nothing() -> None:
    """A supervisor can watch an item without it touching anyone's incentive."""
    scored = _spec(60)
    watched = _spec(40, severity="HRD", scored=False)
    result = scoring.score([scored, watched], {scored.id: "YES", watched.id: "NO"})
    assert result.score_pct == 100.0 and (result.points_awarded, result.points_possible) == (60, 60)
    assert (result.hrd_failed, result.hrd_total) == (0, 0), "not an HRD check either"
    assert [i.outcome for i in result.items] == ["YES", "NO"], "the outcome is still reported"


_WATCHED_ITEMS = [
    {"text": "Greeting", "weight": 20},
    {"text": "Mini-Miranda", "weight": 30, "severity": "HRD", "scored": False},
    {"text": "Negotiation", "weight": 30, "scoring": "SUBJECTIVE"},
]


async def test_a_monitor_only_item_shows_in_the_audit_and_in_insights(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = (
        await client.post(
            f"/portfolios/{pid}/scorecards",
            json={"name": "Card", "items": _WATCHED_ITEMS},
            headers=admin,
        )
    ).json()
    assert card["monitor_count"] == 1
    call_id = await _seed_call(pid)
    auditor = _FixedAuditor({"Q1": "YES", "Q2": "NO", "Q3": "YES"})
    await _run(pid, call_id, auditor)
    assert [i.ref for i in auditor.seen] == ["Q1", "Q2", "Q3"], "the AI still judges it"

    detail = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert detail["score_pct"] == 100.0 and (detail["hrd_failed"], detail["hrd_total"]) == (0, 0)
    watched = detail["items"][1]
    assert (watched["outcome"], watched["scored"], watched["possible"]) == ("NO", False, 0)

    insights = (await client.get(f"/portfolios/{pid}/insights", headers=admin)).json()
    missed = {m["text"]: m for m in insights["missed_items"]}
    assert missed["Mini-Miranda"]["monitor_only"] is True
    assert missed["Mini-Miranda"]["miss_rate"] == 100.0, "judged once, missed once"


# ── re-applying a changed scorecard to calls already processed ──────────────────────────────
async def _finished_job(call_id: uuid.UUID, pid: str, *, transcript: bool = True) -> None:
    """Make the seeded call look like one the pipeline finished (job DONE, transcript kept)."""
    async with session_scope() as s:
        call = await s.get(Call, call_id)
        assert call is not None
        call.r2_transcript_uri = "stored" if transcript else None
        s.add(Job(call_id=call_id, portfolio_id=uuid.UUID(pid), state=JobState.DONE.value))


async def _job_state(call_id: uuid.UUID) -> str | None:
    async with session_scope() as s:
        state: str | None = await s.scalar(select(Job.state).where(Job.call_id == call_id))
        return state


async def test_changing_points_or_monitor_only_recalculates_past_calls_without_the_ai(
    client: AsyncClient,
) -> None:
    """The answer to "do I upload the calls again?" is no: the AI already said what happened
    on each item. Changing what an item is worth is arithmetic on the stored outcomes."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    await _finished_job(call_id, pid)
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "NO", "Q3": "PARTIAL"}))
    before = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert before["score_pct"] == 43.8 and (before["hrd_failed"], before["hrd_total"]) == (1, 1)

    # Same wording and guidance. The Mini-Miranda becomes monitor-only, the points and the
    # pass mark move, and the order changes.
    changed = [
        {**_ITEMS[2], "weight": 40},
        {**_ITEMS[0], "weight": 10},
        {**_ITEMS[1], "scored": False},
        _ITEMS[3],
    ]
    v2 = (
        await client.put(
            f"/portfolios/{pid}/scorecards/{card['id']}",
            json={"name": "Card", "pass_threshold": 60, "items": changed},
            headers=admin,
        )
    ).json()
    assert v2["version"] == 2

    preview = (
        await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=admin)
    ).json()
    assert (preview["dry_run"], preview["rescored"], preview["queued"]) == (True, 1, 0)
    audit_url = f"/portfolios/{pid}/calls/{call_id}/audit"
    untouched = (await client.get(audit_url, headers=admin)).json()
    assert untouched["score_pct"] == 43.8, "a preview changes nothing"

    done = (
        await client.post(
            f"/portfolios/{pid}/audits/reapply", json={"dry_run": False}, headers=admin
        )
    ).json()
    assert (done["rescored"], done["queued"], done["unavailable"]) == (1, 0, 0)
    assert await _job_state(call_id) == JobState.DONE.value, "nothing was sent to the AI"

    after = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    # Negotiation PARTIAL = 20 of 40, Greeting YES = 10 of 10; the Mini-Miranda is watched.
    assert (after["points_awarded"], after["points_possible"]) == (30.0, 50.0)
    assert after["score_pct"] == 60.0 and after["passed"] is True and after["pass_threshold"] == 60
    assert (after["hrd_failed"], after["hrd_total"]) == (0, 0)
    assert after["scorecard_version"] == 2
    assert [i["text"] for i in after["items"]] == [
        "Negotiation", "Greeting", "Mini-Miranda", "CRM notes"
    ]
    assert [i["outcome"] for i in after["items"]] == ["PARTIAL", "YES", "NO", "NON_AUDITABLE"]
    assert after["items"][0]["reason"] == "because", "the AI's reason travels with the outcome"
    assert after["executive_summary"] == before["executive_summary"]

    again = (
        await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=admin)
    ).json()
    assert (again["current"], again["rescored"]) == (1, 0), "already on the current version"


async def test_a_new_or_reworded_item_goes_back_to_the_ai_without_a_reupload(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    kept = await _seed_call(pid, name="kept.mp3")
    purged = await _seed_call(pid, name="purged.mp3")
    never = await _seed_call(pid, name="never-audited.mp3", option="FULL")
    await _finished_job(kept, pid)
    await _finished_job(purged, pid, transcript=False)
    await _finished_job(never, pid)
    for call_id in (kept, purged):
        await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES"}))

    new_items = [*_ITEMS, {"text": "Offered a payment plan", "weight": 10}]
    await client.put(
        f"/portfolios/{pid}/scorecards/{card['id']}",
        json={"name": "Card", "pass_threshold": 70, "items": new_items},
        headers=admin,
    )
    done = (
        await client.post(
            f"/portfolios/{pid}/audits/reapply", json={"dry_run": False}, headers=admin
        )
    ).json()
    counts = (done["queued"], done["unaudited"], done["unavailable"], done["rescored"])
    assert counts == (1, 1, 1, 0)
    assert await _job_state(kept) == JobState.PENDING_AUDIT.value
    assert await _job_state(never) == JobState.PENDING_AUDIT.value
    assert await _job_state(purged) == JobState.DONE.value, "nothing to judge it from"

    # The worker picks the call up and runs ONLY the audit, on what is already stored.
    storage = FakeStorage()
    storage.transcripts[transcript_key(kept)] = _TRANSCRIPT
    auditor = _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES", "Q5": "NO"})
    async with session_scope() as session:
        await handle_audit(
            JobView(
                id=uuid.uuid4(), call_id=kept, portfolio_id=uuid.UUID(pid),
                transcript_id="t-1", audio_uri="x", transcript_uri="stored",
            ),
            session=session,
            limiters=build_limiters(get_settings().ratelimit),
            storage=storage,
            quick_auditor=auditor,  # type: ignore[arg-type]
        )
    assert auditor.calls == 1
    after = (await client.get(f"/portfolios/{pid}/calls/{kept}/audit", headers=admin)).json()
    assert after["scorecard_version"] == 2
    assert [i["outcome"] for i in after["items"]][-1] == "NO"
    assert after["score_pct"] == 88.9  # 80 of 90: the new 10-point item was missed

    old = (await client.get(f"/portfolios/{pid}/calls/{purged}/audit", headers=admin)).json()
    assert (old["scorecard_version"], old["score_pct"]) == (1, 100.0), "left exactly as it was"


class _SpendingAuditor(_FixedAuditor):
    """Makes one billed AI request (as the Gemini auditor records it), then answers or fails."""

    def __init__(self, *, fail: bool) -> None:
        super().__init__({"Q1": "YES", "Q2": "YES", "Q3": "YES"})
        self._fail = fail

    async def audit(self, **kw: object) -> QuickAuditOut:  # type: ignore[override]
        from types import SimpleNamespace

        from app.costs.usage import record_gemini

        record_gemini(
            SimpleNamespace(usage_metadata=SimpleNamespace(
                prompt_token_count=30_000, cached_content_token_count=20_000,
                candidates_token_count=900, thoughts_token_count=1_100,
                prompt_tokens_details=[],
            )),
            step="quick_audit", model="gemini-helium", thinking="MEDIUM",
        )
        if self._fail:
            raise FatalError("the model gave up")
        return await super().audit(**kw)  # type: ignore[arg-type]


@pytest.mark.parametrize("fail", [False, True])
async def test_the_worker_records_what_each_step_spent_even_when_it_fails(
    client: AsyncClient, fail: bool
) -> None:
    from app.models import AiUsage

    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    async with session_scope() as s:
        call = await s.get(Call, call_id)
        assert call is not None
        call.r2_transcript_uri = "stored"
        s.add(Job(call_id=call_id, portfolio_id=uuid.UUID(pid),
                  state=JobState.PENDING_AUDIT.value))
    storage = FakeStorage()
    storage.transcripts[transcript_key(call_id)] = _TRANSCRIPT
    settings = get_settings()
    deps = EngineDeps(
        settings=settings,
        limiters=build_limiters(settings.ratelimit),
        make_daily_cap=default_make_daily_cap(settings),
        stt=StubStt(),
        judge=StubJudge(),
        storage=storage,
        quick_auditor=_SpendingAuditor(fail=fail),  # type: ignore[arg-type]
    )
    async with session_scope() as s:
        claimed = await queue.claim(
            s, worker_id="w", batch=5, lease_seconds=60,
            claimable_states=[JobState.PENDING_AUDIT.value],
        )
        assert len(claimed) == 1
        await process_one(s, claimed[0], deps)
    async with session_scope() as s:
        rows = (await s.scalars(select(AiUsage).where(AiUsage.call_id == call_id))).all()
    assert [(r.step, r.cached_tokens, r.thinking_level) for r in rows] == [
        ("quick_audit", 20_000, "MEDIUM")
    ]
    assert rows[0].portfolio_id == uuid.UUID(pid) and float(rows[0].cost_usd) > 0
    # A re-audit that gives up leaves the finished call as it was; its spend is still kept.
    assert (await _job_state(call_id)) == JobState.DONE.value


def test_a_reworded_item_or_new_process_notes_need_the_ai_again() -> None:
    def card(brief: str | None = None) -> Scorecard:
        return Scorecard(name="c", process_brief=brief)

    def item(text_: str, guidance: str | None = None, **kw: object) -> object:
        from app.models import ScorecardItem

        return ScorecardItem(
            text=text_, guidance=guidance, weight=kw.get("weight", 5),
            severity=kw.get("severity", "LRD"), scoring=kw.get("scoring", "OBJECTIVE"),
            auditable=kw.get("auditable", True), scored=kw.get("scored", True),
        )

    old = [item("Greeting", "Within 3 seconds"), item("Close")]
    same = reapply_mod.can_recalculate
    assert same(card(), old, card(), [item("  greeting ", "within 3 seconds", weight=50)])  # type: ignore[list-item]
    assert same(card(), old, card(), [item("Close", severity="HRD", scored=False)])  # type: ignore[list-item]
    assert not same(card(), old, card(), [item("Greeting", "Within 5 seconds")])  # type: ignore[list-item]
    partial_allowed = item("Greeting", "Within 3 seconds", scoring="SUBJECTIVE")
    assert not same(card(), old, card(), [partial_allowed])  # type: ignore[list-item]
    assert not same(card(), old, card(), [item("A new item")])  # type: ignore[list-item]
    assert not same(card("old notes"), old, card("new notes"), old)  # type: ignore[arg-type]
    assert same(card(), old, card(), [item("CRM note", auditable=False)]), "nothing to judge"  # type: ignore[list-item]


async def test_a_reaudit_that_cannot_finish_leaves_the_call_done(client: AsyncClient) -> None:
    """A finished call must never become a failed one because a re-audit gave up."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid)
    await _finished_job(call_id, pid)
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES"}))
    async with session_scope() as s:
        assert await queue.request_audit(s, [call_id]) == 1
    settings = get_settings()
    deps = EngineDeps(
        settings=settings,
        limiters=build_limiters(settings.ratelimit),
        make_daily_cap=default_make_daily_cap(settings),
        stt=StubStt(),
        judge=StubJudge(),
        storage=FakeStorage(),
        quick_auditor=None,  # the audit agent is unavailable: a fatal error for this step
    )
    async with session_scope() as s:
        claimed = await queue.claim(
            s, worker_id="w", batch=5, lease_seconds=60,
            claimable_states=[JobState.PENDING_AUDIT.value],
        )
        assert len(claimed) == 1
        await process_one(s, claimed[0], deps)
    assert await _job_state(call_id) == JobState.DONE.value
    kept = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert kept["score_pct"] == 100.0, "the previous audit is intact"


async def test_only_supervisors_can_reapply_a_scorecard(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    nothing = await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=admin)
    assert nothing.status_code == 400, "no scorecard is switched on"
    await _create(client, pid, admin)
    await client.post(
        f"/portfolios/{pid}/members", json={"email": "agent@example.com", "role": "AGENT"},
        headers=admin,
    )
    agent = await _login(client, "agent@example.com")
    denied = await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=agent)
    assert denied.status_code == 403


# ── Agent Studio + process notes reach the audit agent ──────────────────────────────────────
async def test_process_notes_and_an_admin_prompt_reach_the_audit_agent(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await client.post(
        f"/portfolios/{pid}/scorecards",
        json={"name": "Sales", "items": _ITEMS, "process_brief": "  Solar sales calls.  "},
        headers=admin,
    )
    defaults = (await client.get("/admin/prompts/defaults", headers=admin)).json()
    assert "debt" not in defaults["qa_audit"].lower(), "the built-in prompt is process-neutral"
    assert {"qa_audit", "insights"} <= set(defaults)
    prompt = (
        await client.post(
            "/admin/prompts",
            json={"agent": "qa_audit", "name": "Solar", "content": "CUSTOM", "portfolio_id": pid},
            headers=admin,
        )
    ).json()
    await client.post(f"/admin/prompts/{prompt['id']}/activate", headers=admin)

    call_id = await _seed_call(pid)
    auditor = _FixedAuditor({"Q1": "YES"})
    await _run(pid, call_id, auditor)
    assert auditor.process_brief == "Solar sales calls."
    assert auditor.system_prompt == "CUSTOM"


# ── the scorecard workbook ──────────────────────────────────────────────────────────────────
async def test_the_workbook_has_one_row_per_recording_and_three_columns_per_item(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await client.post(
        f"/portfolios/{pid}/scorecards", json={"name": "Card", "items": _WATCHED_ITEMS},
        headers=admin,
    )
    first = await _seed_call(pid, name="=HYPERLINK(1).mp3", agent="Asha")
    second = await _seed_call(pid, name="b.mp3", agent="Ben")
    await _run(pid, first, _FixedAuditor({"Q1": "YES", "Q2": "NO", "Q3": "PARTIAL"}))
    await _run(pid, second, _FixedAuditor({"Q1": "NA", "Q2": "YES", "Q3": "NO"}))

    resp = await client.get(
        f"/portfolios/{pid}/audits/export.xlsx?sort=filename&dir=asc", headers=admin
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/vnd.openxmlformats")
    book = load_workbook(io.BytesIO(resp.content))
    assert book.sheetnames == ["Scorecard", "By agent", "Items", "About"]
    sheet = book["Scorecard"]
    assert [sheet.cell(row=1, column=c).value for c in range(1, 9)] == [
        "Recording", "Uploaded (UTC)", "Agent / folder", "Call type", "Duration", "Score %",
        "Result", "HRD failed (x/y)",
    ]
    assert sheet.cell(row=1, column=9).value == "Q1. Greeting"
    assert [sheet.cell(row=2, column=c).value for c in (9, 10, 11)] == [
        "Outcome", "Score (max 20)", "Severity"
    ]
    assert sheet.cell(row=1, column=12).value == "Q2. Mini-Miranda"

    row = {sheet.cell(row=r, column=1).value: r for r in (3, 4)}
    a = row["=HYPERLINK(1).mp3"]
    assert sheet.cell(row=a, column=1).data_type == "s", "a recording name is never a formula"
    assert sheet.cell(row=a, column=3).value == "Asha"
    assert sheet.cell(row=a, column=4).value == "Not classified"
    # Greeting YES 20/20 + Negotiation PARTIAL 15/30; the Mini-Miranda is monitor-only.
    assert sheet.cell(row=a, column=6).value == 70.0
    assert sheet.cell(row=a, column=8).value == "–", "no scored HRD item applied"
    assert [sheet.cell(row=a, column=c).value for c in (9, 10, 11)] == ["Yes", 20, "LRD"]
    assert [sheet.cell(row=a, column=c).value for c in (12, 13, 14)] == [
        "No", None, "HRD (monitor only)"
    ]
    assert [sheet.cell(row=a, column=c).value for c in (15, 16)] == ["Partial", 15]
    b = row["b.mp3"]
    assert [sheet.cell(row=b, column=c).value for c in (9, 10)] == ["N/A", None]
    assert sheet.cell(row=b, column=6).value == 0.0

    text_cells = [str(c.value) for r in book["Scorecard"].iter_rows() for c in r if c.value]
    assert not any("because" in v for v in text_cells), "no AI reasons or evidence in the export"
    items = book["Items"]
    assert [items.cell(row=3, column=c).value for c in (2, 6, 7, 8, 10)] == [
        "Mini-Miranda", "No (monitor only)", 2, 1, 1
    ]
    assert sorted(book["By agent"].cell(row=r, column=1).value for r in (2, 3)) == ["Asha", "Ben"]


async def test_the_objection_log_has_one_row_per_objection(client: AsyncClient) -> None:
    pid, admin = await _dashboard_fixture(client)
    resp = await client.get(f"/portfolios/{pid}/audits/objections.csv", headers=admin)
    assert resp.status_code == 200
    lines = resp.text.lstrip("\ufeff").strip().splitlines()
    assert lines[0].startswith("Recording,Uploaded (UTC),Agent / folder,Objection type,Objection")
    assert len(lines) == 5, "four audited calls, one objection each"
    assert "cannot afford,I cannot afford it,Not handled,Ended the call,No rebuttal" in lines[1]

    rows = (await client.get(f"/portfolios/{pid}/audits/objections", headers=admin)).json()
    assert len(rows) == 4
    assert {r["handling"] for r in rows} == {"FAILED"}
    assert rows[0]["rebuttal"] == "What can you manage?"
    assert all(r["original_filename"] and r["category"] == "cannot afford" for r in rows)


# ── transcript view ─────────────────────────────────────────────────────────────────────────
async def test_the_transcript_names_agent_and_customer_and_escapes_html(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    call_id = await _seed_call(pid, name="AGT-7 <call>.mp3")
    transcript = Transcript(
        transcript_id="t-9",
        duration_sec=75.0,
        text="",
        utterances=[
            Utterance(speaker="A", start_sec=0.0, end_sec=3.0, text="Hello, this is Sam."),
            Utterance(speaker="B", start_sec=64.0, end_sec=70.0, text="<script>alert(1)</script>"),
        ],
    )
    storage = FakeStorage()
    storage.transcripts[transcript_key(call_id)] = transcript
    monkeypatch.setattr(transcripts_api, "build_storage", lambda _settings: storage)

    missing = await client.get(f"/portfolios/{pid}/calls/{call_id}/transcript", headers=admin)
    assert missing.status_code == 404, "no transcript stored yet"
    async with session_scope() as s:
        call = await s.get(Call, call_id)
        assert call is not None
        call.r2_transcript_uri = "stored"

    url = f"/portfolios/{pid}/calls/{call_id}/transcript"
    plain = (await client.get(url, headers=admin)).json()
    assert plain["speakers_named"] is False
    assert [t["role"] for t in plain["turns"]] == ["Speaker A", "Speaker B"]

    # The QA audit records which diarization label is the agent.
    await _run(pid, call_id, _FixedAuditor({"Q1": "YES"}))
    named = (await client.get(url, headers=admin)).json()
    assert named["speakers_named"] is True and named["original_filename"] == "AGT-7 <call>.mp3"
    assert [(t["role"], t["is_agent"]) for t in named["turns"]] == [
        ("Agent", True), ("Customer", False)
    ]

    page = await client.get(f"/portfolios/{pid}/calls/{call_id}/transcript.html", headers=admin)
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
    assert "AGT-7 &lt;call&gt;.mp3" in page.text and "1:04" in page.text
    text_file = await client.get(f"/portfolios/{pid}/calls/{call_id}/transcript.txt", headers=admin)
    assert text_file.text.startswith("[Agent @ 0s] Hello, this is Sam.")

    listing = (await client.get(f"/portfolios/{pid}/transcripts", headers=admin)).json()
    assert listing[0]["original_filename"] == "AGT-7 <call>.mp3"

    async with session_scope() as s:
        call = await s.get(Call, call_id)
        assert call is not None
        call.media_purged_at = datetime.now(UTC)
    gone = await client.get(f"/portfolios/{pid}/calls/{call_id}/transcript", headers=admin)
    assert gone.status_code == 410


def test_speaker_names_cope_with_any_diarization_label() -> None:
    def spoken(*labels: str) -> Transcript:
        return Transcript(
            transcript_id="t", duration_sec=1.0, text="",
            utterances=[
                Utterance(speaker=x, start_sec=0.0, end_sec=1.0, text="hi") for x in labels
            ],
        )

    roles = transcripts_api.speaker_roles
    assert roles(spoken("A", "B", "A"), "a") == ({"A": "Agent", "B": "Customer"}, True)
    assert roles(spoken("A", "B"), "") == ({"A": "Speaker A", "B": "Speaker B"}, False)
    assert roles(spoken("A", "B"), "Z") == ({"A": "Speaker A", "B": "Speaker B"}, False)
    # Three voices: only the agent can be named for certain.
    assert roles(spoken("A", "B", "C"), "B")[0] == {
        "A": "Speaker A", "B": "Agent", "C": "Speaker C"
    }
    # Some transcription engines label by role already.
    assert roles(spoken("Agent", "Consumer"), "AGENT")[0] == {
        "Agent": "Agent", "Consumer": "Customer"
    }
    assert roles(spoken("Agent", "Consumer"), "")[0] == {"Agent": "Agent", "Consumer": "Consumer"}


# ── tracked metrics: recorded on every call, never scored ──────────────────────────────────
_METRICS = [
    {
        "text": "Right party reached",
        "guidance": "YES when the customer was reached and confirmed.",
        "reasons": ["Gatekeeper blocked", "Wrong number"],
    },
    {
        "text": "Promise to pay secured",
        "guidance": "Only when the right party was reached.",
        "reasons": ["Agent did not ask"],
    },
]


async def _create_with_metrics(
    client: AsyncClient, pid: str, headers: dict[str, str]
) -> dict[str, object]:
    resp = await client.post(
        f"/portfolios/{pid}/scorecards",
        json={"name": "Card", "pass_threshold": 70, "items": _ITEMS, "metrics": _METRICS},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


async def test_tracked_metrics_are_saved_apart_from_the_scored_items(client: AsyncClient) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    untidy = [
        {
            "text": "  Right party   reached ",
            "reasons": ["Gatekeeper blocked", "gatekeeper BLOCKED", "  ", "Other", "Wrong number"],
        }
    ]
    resp = await client.post(
        f"/portfolios/{pid}/scorecards",
        json={"name": "Card", "items": _ITEMS, "metrics": untidy},
        headers=admin,
    )
    assert resp.status_code == 201, resp.text
    card = resp.json()
    # The scorecard's own numbers do not see the metric.
    assert (card["item_count"], card["total_weight"], card["metric_count"]) == (4, 100, 1)
    assert [i["text"] for i in card["items"]] == [i["text"] for i in _ITEMS]
    metric = card["metrics"][0]
    assert metric["text"] == "Right party reached"
    assert metric["reasons"] == ["Gatekeeper blocked", "Wrong number"], (
        "blank, repeated and 'Other' are dropped: 'Other' is always on offer"
    )

    twice = await client.post(
        f"/portfolios/{pid}/scorecards",
        json={
            "name": "Twice",
            "items": _ITEMS,
            "metrics": [{"text": "Same"}, {"text": "same"}],
        },
        headers=admin,
    )
    assert twice.status_code == 422

    templates = (
        await client.get(f"/portfolios/{pid}/scorecard-templates", headers=admin)
    ).json()
    by_key = {t["key"]: t for t in templates}
    assert [m["text"] for m in by_key["key2_recovery"]["metrics"]] == [
        "Right party reached", "Promise to pay secured", "Negotiated for a better payment",
    ]
    assert all(m["guidance"] and m["reasons"] for m in by_key["key2_recovery"]["metrics"])


async def test_a_tracked_metric_is_recorded_with_its_reason_and_never_scored(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create_with_metrics(client, pid, admin)
    call_id = await _seed_call(pid, name="gatekeeper.mp3")
    auditor = _FixedAuditor(
        {"Q1": "YES", "Q2": "YES", "Q3": "YES", "M1": "NO", "M2": "NA"},
        categories={"M1": "gatekeeper BLOCKED", "M2": "Agent did not ask"},
    )
    await _run(pid, call_id, auditor)

    # The model saw the metrics as metrics, with the reasons to choose from.
    seen = {i.ref: i for i in auditor.seen}
    assert list(seen) == ["Q1", "Q2", "Q3", "M1", "M2"]
    assert seen["M1"].kind == "METRIC"
    assert seen["M1"].reasons == ("Gatekeeper blocked", "Wrong number")

    audit = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert (audit["score_pct"], audit["points_possible"]) == (100.0, 80.0), "metrics never count"
    assert (audit["hrd_failed"], audit["hrd_total"]) == (0, 1)
    assert len(audit["items"]) == 4 and "Right party reached" not in str(audit["items"])
    first, second = audit["metrics"]
    assert (first["text"], first["outcome"]) == ("Right party reached", "NO")
    assert first["reason_category"] == "Gatekeeper blocked", "pinned to the metric's own label"
    assert first["reason"] == "because"
    assert (second["outcome"], second["reason_category"]) == ("NA", None), (
        "a reason only belongs to a 'no'"
    )

    # Tracked silently: the agent sees their score and coaching, not the metrics.
    agent = await _login(client, "agent@example.com", role="AGENT")
    own = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=agent)).json()
    assert own["metrics"] == [] and len(own["items"]) == 4 and own["score_pct"] == 100.0


def test_a_reason_the_model_did_not_copy_exactly_is_counted_as_other() -> None:
    from app.models import ScorecardItem

    metric = ScorecardItem(text="m", kind="METRIC", reasons=["Wrong number", "No answer"])
    free = ScorecardItem(text="m", kind="METRIC", reasons=[])
    line = ScorecardItem(text="i", kind="ITEM", reasons=None)
    pin = audit_mod._reason_category
    assert pin(metric, "NO", " wrong   NUMBER ") == "Wrong number"
    assert pin(metric, "NO", "They hung up on him") == "Other"
    assert pin(metric, "NO", "") == "Other"
    assert pin(metric, "YES", "Wrong number") is None
    assert pin(free, "NO", "customer travelling") == "customer travelling"
    assert pin(line, "NO", "Wrong number") is None, "scorecard items have no reason category"


async def _metric_fixture(client: AsyncClient) -> tuple[str, dict[str, str]]:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create_with_metrics(client, pid, admin)
    now = datetime.now(UTC)
    plan = [
        ("a1.mp3", "Asha", {"M1": "YES", "M2": "YES"}, {}),
        ("a2.mp3", "Asha", {"M1": "NO", "M2": "NA"}, {"M1": "Gatekeeper blocked"}),
        ("b1.mp3", "Bilal", {"M1": "NO", "M2": "NA"}, {"M1": "Wrong number"}),
        ("b2.mp3", "Bilal", {"M1": "NO", "M2": "NA"}, {"M1": "Gatekeeper blocked"}),
        ("b3.mp3", "Bilal", {"M1": "YES", "M2": "NO"}, {"M2": "Agent did not ask"}),
    ]
    for position, (name, agent, metrics, categories) in enumerate(plan):
        call_id = await _seed_call(
            pid, name=name, agent=agent, created_at=now - timedelta(hours=len(plan) - position)
        )
        outcomes = {"Q1": "YES", "Q2": "YES", "Q3": "YES", **metrics}
        await _run(pid, call_id, _FixedAuditor(outcomes, categories=categories))
    return pid, admin


async def test_insights_show_each_metrics_rate_and_what_is_driving_it(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, admin = await _metric_fixture(client)
    data = (await client.get(f"/portfolios/{pid}/insights", headers=admin)).json()
    reached, promise = data["metrics"]

    assert reached["text"] == "Right party reached"
    assert (reached["applied"], reached["achieved"], reached["missed"]) == (5, 2, 3)
    assert (reached["rate"], reached["not_applicable"]) == (40.0, 0)
    assert [(r["reason"], r["count"]) for r in reached["reasons"]] == [
        ("Gatekeeper blocked", 2), ("Wrong number", 1),
    ]
    examples = reached["reasons"][0]["examples"]
    assert [e["original_filename"] for e in examples] == ["b2.mp3", "a2.mp3"], "newest first"
    assert examples[0]["agent_name"] == "Bilal" and examples[0]["detail"] == "because"
    by_agent = [
        (a["agent_name"], a["achieved"], a["applied"], a["rate"]) for a in reached["agents"]
    ]
    assert by_agent == [("Bilal", 1, 3, 33.3), ("Asha", 1, 2, 50.0)], "lowest rate first"
    assert reached["agents"][0]["reasons"] == [
        {"reason": "Gatekeeper blocked", "count": 1}, {"reason": "Wrong number", "count": 1},
    ]

    # The second metric only applied where the right party was reached.
    assert (promise["applied"], promise["achieved"], promise["not_applicable"]) == (2, 1, 3)
    assert promise["rate"] == 50.0
    assert data["missed_items"] == [], "a missed metric is not a lost mark"

    # One agent: the same figures, narrowed.
    agents = (await client.get(f"/portfolios/{pid}/agents", headers=admin)).json()
    listed = agents["items"] if isinstance(agents, dict) else agents
    bilal = next(a["id"] for a in listed if a["name"] == "Bilal")
    narrowed = (
        await client.get(f"/portfolios/{pid}/insights", params={"agent_id": bilal}, headers=admin)
    ).json()
    assert (narrowed["metrics"][0]["applied"], narrowed["metrics"][0]["rate"]) == (3, 33.3)

    # Ask AI is handed the same figures, so "why is it low" is a lookup, not a count.
    seen = _capture_ask(monkeypatch)
    await client.post(f"/portfolios/{pid}/insights/ask", json={"question": "Why?"}, headers=admin)
    facts, _, calls = seen["digest"].partition("CALLS (most recent first)")
    assert (
        "- Right party reached: achieved on 2 of 5 calls it applied to (40%); it did not apply "
        "to 0 calls. Reasons it was not achieved: Gatekeeper blocked 2, Wrong number 1."
    ) in facts
    assert (
        "    Bilal: 1 of 3 (33.3%); missed mainly because: Gatekeeper blocked 1, Wrong number 1"
    ) in facts
    assert (
        "tracked metrics: Right party reached = NO (Gatekeeper blocked: because); "
        "Promise to pay secured = did not apply"
    ) in calls

    # The workbook gains a sheet; the scorecard sheet does not gain columns.
    resp = await client.get(f"/portfolios/{pid}/audits/export.xlsx", headers=admin)
    book = load_workbook(io.BytesIO(resp.content))
    assert "Tracked metrics" in book.sheetnames
    sheet = book["Tracked metrics"]
    header = [c.value for c in sheet[1]]
    assert header[:5] == [
        "Recording", "Uploaded (UTC)", "Agent / folder", "Right party reached",
        "Right party reached: reason if No",
    ]
    rows = {r[0]: r for r in sheet.iter_rows(min_row=2, values_only=True)}
    assert rows["b1.mp3"][3:5] == ("No", "Wrong number")
    assert rows["a1.mp3"][3:7] == ("Yes", None, "Yes", None)
    assert rows["a2.mp3"][5] == "N/A"
    scorecard_head = [c.value for c in book["Scorecard"][1] if c.value]
    assert not any("Right party" in str(h) for h in scorecard_head)


async def test_adding_a_metric_later_asks_the_ai_only_about_the_metric(
    client: AsyncClient,
) -> None:
    """A metric is tracked silently. Adding one to calls that are already scored must not
    re-roll those scores: every stored answer and the coaching note are kept, and the AI is
    asked about the new metric alone."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    call_id = await _seed_call(pid, name="scored.mp3")
    await _finished_job(call_id, pid)
    await _run(
        pid, call_id,
        _FixedAuditor({"Q1": "YES", "Q2": "NO", "Q3": "PARTIAL"}, summary="The first summary."),
    )
    before = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert before["score_pct"] == 43.8 and before["metrics"] == []

    saved = await client.put(
        f"/portfolios/{pid}/scorecards/{card['id']}",
        json={"name": "Card", "pass_threshold": 70, "items": _ITEMS, "metrics": _METRICS[:1]},
        headers=admin,
    )
    assert saved.status_code == 200 and saved.json()["version"] == 2
    preview = (
        await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=admin)
    ).json()
    assert (preview["queued"], preview["queued_partial"], preview["rescored"]) == (1, 1, 0)
    await client.post(f"/portfolios/{pid}/audits/reapply", json={"dry_run": False}, headers=admin)
    assert await _job_state(call_id) == JobState.PENDING_AUDIT.value

    # A model that would now answer every item differently, to prove it is not asked.
    storage = FakeStorage()
    storage.transcripts[transcript_key(call_id)] = _TRANSCRIPT
    auditor = _FixedAuditor(
        {"Q1": "NO", "Q2": "YES", "Q3": "YES", "M1": "NO"},
        categories={"M1": "Wrong number"}, summary="A different summary.",
    )
    async with session_scope() as session:
        await handle_audit(
            JobView(
                id=uuid.uuid4(), call_id=call_id, portfolio_id=uuid.UUID(pid),
                transcript_id="t-1", audio_uri="x", transcript_uri="stored",
            ),
            session=session,
            limiters=build_limiters(get_settings().ratelimit),
            storage=storage,
            quick_auditor=auditor,  # type: ignore[arg-type]
        )
    assert [i.ref for i in auditor.seen] == ["M1"], "only the new metric went to the AI"

    after = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert after["scorecard_version"] == 2
    assert after["score_pct"] == before["score_pct"] == 43.8
    assert [i["outcome"] for i in after["items"]] == ["YES", "NO", "PARTIAL", "NON_AUDITABLE"]
    assert after["executive_summary"] == "The first summary.", "the coaching note is kept"
    assert after["objections"] == before["objections"]
    metric = after["metrics"][0]
    assert (metric["outcome"], metric["reason_category"]) == ("NO", "Wrong number")

    # New process notes put every answer in question: nothing can be carried over.
    async with session_scope() as s:  # the engine, not the handler, marks the job done
        await s.execute(
            update(Job).where(Job.call_id == call_id).values(state=JobState.DONE.value)
        )
    await client.put(
        f"/portfolios/{pid}/scorecards/{saved.json()['id']}",
        json={
            "name": "Card", "pass_threshold": 70, "items": _ITEMS, "metrics": _METRICS[:1],
            "process_brief": "Inbound customer service line.",
        },
        headers=admin,
    )
    again = (
        await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=admin)
    ).json()
    assert (again["queued"], again["queued_partial"]) == (1, 0)


async def test_removing_a_metric_or_changing_its_reasons(client: AsyncClient) -> None:
    """Removing a metric is arithmetic (no AI). Changing the reasons the AI chooses from
    means that one metric has to be judged again."""
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create_with_metrics(client, pid, admin)
    call_id = await _seed_call(pid, name="call.mp3")
    await _finished_job(call_id, pid)
    await _run(
        pid, call_id,
        _FixedAuditor({"Q1": "YES", "Q2": "YES", "Q3": "YES", "M1": "NO", "M2": "NA"},
                      categories={"M1": "Wrong number"}),
    )

    reworded = [{**_METRICS[0], "reasons": ["Gatekeeper blocked", "Number disconnected"]}]
    v2 = await client.put(
        f"/portfolios/{pid}/scorecards/{card['id']}",
        json={"name": "Card", "pass_threshold": 70, "items": _ITEMS, "metrics": reworded},
        headers=admin,
    )
    preview = (
        await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=admin)
    ).json()
    assert (preview["queued"], preview["queued_partial"], preview["rescored"]) == (1, 1, 0)

    await client.put(
        f"/portfolios/{pid}/scorecards/{v2.json()['id']}",
        json={"name": "Card", "pass_threshold": 70, "items": _ITEMS, "metrics": []},
        headers=admin,
    )
    done = (
        await client.post(
            f"/portfolios/{pid}/audits/reapply", json={"dry_run": False}, headers=admin
        )
    ).json()
    assert (done["rescored"], done["queued"]) == (1, 0), "nothing new to judge"
    after = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert after["metrics"] == [] and after["score_pct"] == 100.0


# ── call types: how each call is categorised (right party, third party, wrong number) ──────
_DEFAULT_TYPES = ["Right party", "Third party", "Wrong number"]


async def test_every_process_starts_with_the_default_call_types_and_can_change_them(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    plain = await _create(client, pid, admin)
    assert [c["name"] for c in plain["call_types"]] == _DEFAULT_TYPES
    assert all(c["description"] for c in plain["call_types"]), "each one guides the AI"
    assert "verified" in plain["call_types"][0]["description"]

    own = [
        {"name": " Right   party ", "description": "Verified with DOB and postcode."},
        {"name": "Voicemail", "description": "An answering machine or voicemail picked up."},
    ]
    resp = await client.post(
        f"/portfolios/{pid}/scorecards",
        json={"name": "Own", "items": _ITEMS, "call_types": own},
        headers=admin,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["call_types"] == [
        {"name": "Right party", "description": "Verified with DOB and postcode."},
        {"name": "Voicemail", "description": "An answering machine or voicemail picked up."},
    ]
    none = await client.post(
        f"/portfolios/{pid}/scorecards",
        json={"name": "None", "items": _ITEMS, "call_types": []},
        headers=admin,
    )
    assert none.json()["call_types"] == [], "a process may choose not to classify calls"

    # An edit that does not send call types keeps the ones the scorecard has.
    kept = await client.put(
        f"/portfolios/{pid}/scorecards/{resp.json()['id']}",
        json={"name": "Own", "items": _ITEMS},
        headers=admin,
    )
    assert [c["name"] for c in kept.json()["call_types"]] == ["Right party", "Voicemail"]

    for bad in (
        [{"name": "Third party"}, {"name": "third PARTY"}],
        [{"name": "Not classified"}],
        [{"name": "  "}],
    ):
        refused = await client.post(
            f"/portfolios/{pid}/scorecards",
            json={"name": "Bad", "items": _ITEMS, "call_types": bad},
            headers=admin,
        )
        assert refused.status_code == 422, bad

    templates = (
        await client.get(f"/portfolios/{pid}/scorecard-templates", headers=admin)
    ).json()
    assert all([c["name"] for c in t["call_types"]] == _DEFAULT_TYPES for t in templates)


async def _call_type_fixture(client: AsyncClient) -> tuple[str, dict[str, str], _FixedAuditor]:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    await _create(client, pid, admin)
    now = datetime.now(UTC)
    plan = [
        ("rp1.mp3", "Asha", "Right party", {"Q1": "YES", "Q2": "YES", "Q3": "YES"}),
        ("rp2.mp3", "Bilal", "right PARTY", {"Q1": "YES", "Q2": "NO", "Q3": "YES"}),
        ("tp.mp3", "Asha", "Third party", {"Q1": "YES", "Q2": "NA", "Q3": "NA"}),
        ("vm.mp3", "Bilal", "Voicemail", {"Q1": "NA", "Q2": "NA", "Q3": "NA"}),
    ]
    auditor = _FixedAuditor({})
    for position, (name, agent, call_type, outcomes) in enumerate(plan):
        call_id = await _seed_call(
            pid, name=name, agent=agent, created_at=now - timedelta(hours=10 - position)
        )
        auditor = _FixedAuditor(
            outcomes, call_type=call_type, call_type_reason=f"Decided on {name}."
        )
        await _run(pid, call_id, auditor)
    return pid, admin, auditor


async def test_each_call_gets_a_call_type_the_dashboard_counts_and_filters_by(
    client: AsyncClient,
) -> None:
    pid, admin, auditor = await _call_type_fixture(client)
    # The AI was given the process's call types with their descriptions.
    assert [name for name, _ in auditor.call_types or []] == _DEFAULT_TYPES
    assert all(desc for _, desc in auditor.call_types or [])

    rows = (await client.get(f"/portfolios/{pid}/audits", headers=admin)).json()
    by_name = {r["original_filename"]: r["call_type"] for r in rows}
    assert by_name == {
        "rp1.mp3": "Right party",
        "rp2.mp3": "Right party",  # pinned to the process's own spelling
        "tp.mp3": "Third party",
        "vm.mp3": None,  # not one of the process's types: not classified
    }

    def names(params: dict[str, str]) -> set[str]:
        got = client.get(f"/portfolios/{pid}/audits", params=params, headers=admin)
        return got  # type: ignore[return-value]

    third = (await names({"call_type": "Third party"})).json()
    assert [r["original_filename"] for r in third] == ["tp.mp3"]
    unclassified = (await names({"call_type": "__none__"})).json()
    assert [r["original_filename"] for r in unclassified] == ["vm.mp3"]

    stats = (
        await client.get(
            f"/portfolios/{pid}/audits/stats", params={"call_type": "Third party"}, headers=admin
        )
    ).json()
    assert stats["calls"] == 1, "the tiles follow the call-type filter"
    assert [(c["name"], c["count"], c["configured"]) for c in stats["call_types"]] == [
        ("Right party", 2, True),
        ("Third party", 1, True),
        ("Wrong number", 0, True),  # always shown, even at zero
        (None, 1, False),  # the calls that fitted none
    ], "the split ignores its own filter, so it always shows the whole"

    detail = (
        await client.get(f"/portfolios/{pid}/calls/{third[0]['call_id']}/audit", headers=admin)
    ).json()
    assert (detail["call_type"], detail["call_type_reason"]) == (
        "Third party", "Decided on tp.mp3."
    )

    summary = await client.get(f"/portfolios/{pid}/audits/export.csv", headers=admin)
    header, *lines = summary.text.lstrip("﻿").strip().splitlines()
    assert header.startswith("Recording,Uploaded (UTC),Agent,Call type,Score %")
    assert any(",Not classified," in line for line in lines)
    narrowed = await client.get(
        f"/portfolios/{pid}/audits/export.xlsx", params={"call_type": "Third party"},
        headers=admin,
    )
    book = load_workbook(io.BytesIO(narrowed.content))
    assert book["Scorecard"].cell(row=3, column=4).value == "Third party"
    assert book["Scorecard"].max_row == 3, "the export follows the call-type filter"


async def test_ask_ai_knows_the_call_type_split(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, admin, _auditor = await _call_type_fixture(client)
    seen = _capture_ask(monkeypatch)
    await client.post(f"/portfolios/{pid}/insights/ask", json={"question": "Mix?"}, headers=admin)
    facts, _, calls = seen["digest"].partition("CALLS (most recent first)")
    assert (
        "Calls by call type: Right party 2, Third party 1, Wrong number 0, Not classified 1."
    ) in facts
    assert "    call types: Right party 1, Third party 1" in facts  # Asha
    assert "| call type: Third party |" in calls
    assert "| call type: Not classified |" in calls


async def test_changing_the_call_types_reclassifies_calls_without_touching_scores(
    client: AsyncClient,
) -> None:
    admin = await _login(client, "admin@example.com", as_admin=True)
    pid = await _portfolio(client, admin)
    card = await _create(client, pid, admin)
    call_id = await _seed_call(pid, name="call.mp3")
    await _finished_job(call_id, pid)
    await _run(
        pid, call_id,
        _FixedAuditor({"Q1": "YES", "Q2": "NO", "Q3": "PARTIAL"}, call_type="Third party"),
    )
    before = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert (before["call_type"], before["score_pct"]) == ("Third party", 43.8)

    async def rejudge(auditor: _FixedAuditor) -> None:
        storage = FakeStorage()
        storage.transcripts[transcript_key(call_id)] = _TRANSCRIPT
        async with session_scope() as session:
            await handle_audit(
                JobView(
                    id=uuid.uuid4(), call_id=call_id, portfolio_id=uuid.UUID(pid),
                    transcript_id="t-1", audio_uri="x", transcript_uri="stored",
                ),
                session=session,
                limiters=build_limiters(get_settings().ratelimit),
                storage=storage,
                quick_auditor=auditor,  # type: ignore[arg-type]
            )
        async with session_scope() as s:  # the engine, not the handler, marks the job done
            await s.execute(
                update(Job).where(Job.call_id == call_id).values(state=JobState.DONE.value)
            )

    # 1. A call type is added: only the call type goes back to the AI.
    types_v2 = [*before_types(card), {"name": "Voicemail", "description": "A machine answered."}]
    v2 = await client.put(
        f"/portfolios/{pid}/scorecards/{card['id']}",
        json={"name": "Card", "pass_threshold": 70, "items": _ITEMS, "call_types": types_v2},
        headers=admin,
    )
    preview = (
        await client.post(f"/portfolios/{pid}/audits/reapply", json={}, headers=admin)
    ).json()
    assert (preview["queued"], preview["queued_partial"], preview["rescored"]) == (1, 1, 0)
    await client.post(f"/portfolios/{pid}/audits/reapply", json={"dry_run": False}, headers=admin)
    asked = _FixedAuditor({"Q1": "NO", "Q2": "YES", "Q3": "YES"}, call_type="Voicemail")
    await rejudge(asked)
    assert asked.seen == [], "no scorecard item was judged again"
    assert [name for name, _ in asked.call_types or []][-1] == "Voicemail"
    after = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert after["call_type"] == "Voicemail"
    assert after["score_pct"] == 43.8
    assert [i["outcome"] for i in after["items"]] == [i["outcome"] for i in before["items"]]
    assert after["executive_summary"] == before["executive_summary"]

    # 2. Only an item is added: the stored call type is kept, whatever the AI now says.
    await client.put(
        f"/portfolios/{pid}/scorecards/{v2.json()['id']}",
        json={
            "name": "Card", "pass_threshold": 70, "call_types": types_v2,
            "items": [*_ITEMS, {"text": "Offered a payment plan", "weight": 10}],
        },
        headers=admin,
    )
    await client.post(f"/portfolios/{pid}/audits/reapply", json={"dry_run": False}, headers=admin)
    second = _FixedAuditor({"Q5": "YES"}, call_type="Wrong number")
    await rejudge(second)
    assert [i.ref for i in second.seen] == ["Q5"] and second.call_types is None
    last = (await client.get(f"/portfolios/{pid}/calls/{call_id}/audit", headers=admin)).json()
    assert last["call_type"] == "Voicemail"


def before_types(card: dict[str, object]) -> list[dict[str, str]]:
    return [dict(c) for c in card["call_types"]]  # type: ignore[attr-defined]


def test_a_call_type_the_model_did_not_copy_exactly_is_not_classified() -> None:
    types = (("Right party", "r"), ("Third party", "t"))
    assert audit_mod.pin_call_type(types, "  third   PARTY ") == "Third party"
    assert audit_mod.pin_call_type(types, "Third-party") is None
    assert audit_mod.pin_call_type(types, "") is None
    assert audit_mod.pin_call_type((), "Right party") is None
