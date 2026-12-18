"""Per-process transcription model, AI model and intelligence (admin settings), and the
no-transcript path.

Each process chooses AssemblyAI STT-3.7 (default), Universal-2, or no transcription; the
Gemini model for every AI step (Gemini Helium default); and the model's intelligence (its
thinking level, Medium default) for the audit and report steps. With no transcription the call
skips the speech-to-text step and every agent audits the recording itself. Each call records
what actually processed it.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.config import get_settings, settings
from app.db import session_scope
from app.judge.client import StubJudge
from app.judge.merged import StubMerged
from app.judge.narrative import StubNarrative
from app.judge.subjective import StubSubjective
from app.models import Agent, Call, Document, Portfolio
from app.orchestration import queue
from app.orchestration.engine import EngineDeps, default_make_daily_cap
from app.orchestration.stubs import StubStt
from app.processing import (
    MODEL_THINKING_LEVELS,
    NO_TRANSCRIPT_DETAIL,
    THINKING_CHOICES,
    speech_models_for,
    thinking_for,
)
from app.ratelimit import build_limiters
from app.storage import FakeStorage
from app.stt import Transcript


async def _admin(client: AsyncClient) -> dict[str, str]:
    resp = await client.post(
        "/auth/dev-login", json={"email": "admin@example.com", "as_admin": True}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _portfolio(client: AsyncClient, headers: dict[str, str]) -> str:
    return str((await client.post("/portfolios", json={"name": "P"}, headers=headers)).json()["id"])


# --- the admin API --------------------------------------------------------------------------
async def test_the_choices_offered(client: AsyncClient) -> None:
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    resp = await client.get(f"/portfolios/{pid}/settings", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()["choices"]
    assert [c["value"] for c in body["transcription"]] == [
        "assemblyai-stt-3-7", "universal-2", "none",
    ]
    assert [c["value"] for c in body["ai_models"]] == [
        "gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash",
    ]
    assert [c["value"] for c in body["transcription"] if c["default"]] == ["assemblyai-stt-3-7"]
    assert [c["value"] for c in body["ai_models"] if c["default"]] == ["gemini-helium"]
    assert [c["value"] for c in body["thinking_levels"]] == [
        "MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH",
    ]
    assert [c["value"] for c in body["thinking_levels"] if c["default"]] == ["MEDIUM"]
    levels = {c["value"]: c["thinking_levels"] for c in body["ai_models"]}
    assert levels == {
        "gemini-helium": ["MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"],
        "gemini-4-hydrogen": ["LOW", "MEDIUM", "HIGH", "XHIGH"],
        "gemini-3.8-flash": ["LOW", "MEDIUM", "HIGH"],
    }


async def test_new_processes_use_the_defaults(client: AsyncClient) -> None:
    headers = await _admin(client)
    created = (await client.post("/portfolios", json={"name": "P"}, headers=headers)).json()
    assert created["transcribes"] is True
    settings_ = (await client.get(f"/portfolios/{created['id']}/settings", headers=headers)).json()
    assert settings_["transcription_model"] == "assemblyai-stt-3-7"
    assert settings_["ai_model"] == "gemini-helium"
    assert settings_["thinking_level"] == "MEDIUM"


async def test_admin_changes_the_models(client: AsyncClient) -> None:
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    resp = await client.patch(
        f"/portfolios/{pid}/settings",
        json={"transcription_model": "universal-2", "ai_model": "gemini-3.8-flash"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["transcription_model"] == "universal-2"
    assert resp.json()["ai_model"] == "gemini-3.8-flash"
    assert resp.json()["pii_mode"] == "OFF", "an omitted field keeps its value"

    listing = (await client.get("/portfolios", headers=headers)).json()
    mine = [p for p in listing if p["id"] == pid][0]
    assert mine["transcribes"] is True
    assert "transcription_model" not in mine and "ai_model" not in mine
    async with session_scope() as s:
        actions = set(
            await s.scalars(
                text("SELECT action FROM audit_log WHERE entity_id = :pid"), {"pid": pid}
            )
        )
    assert {"portfolio.transcription_model", "portfolio.ai_model"} <= actions


async def test_admin_changes_the_intelligence(client: AsyncClient) -> None:
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    resp = await client.patch(
        f"/portfolios/{pid}/settings", json={"thinking_level": "MINIMAL"}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert (resp.json()["ai_model"], resp.json()["thinking_level"]) == ("gemini-helium", "MINIMAL")
    async with session_scope() as s:
        actions = set(
            await s.scalars(
                text("SELECT action FROM audit_log WHERE entity_id = :pid"), {"pid": pid}
            )
        )
    assert "portfolio.thinking_level" in actions


async def test_a_level_the_model_does_not_offer_is_refused(client: AsyncClient) -> None:
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    resp = await client.patch(
        f"/portfolios/{pid}/settings",
        json={"ai_model": "gemini-3.8-flash", "thinking_level": "XHIGH"},
        headers=headers,
    )
    assert resp.status_code == 422
    assert resp.json()["detail"] == (
        "Gemini 3.8 Flash doesn't offer Extra high intelligence. Choose another level."
    )
    unchanged = (await client.get(f"/portfolios/{pid}/settings", headers=headers)).json()
    assert (unchanged["ai_model"], unchanged["thinking_level"]) == ("gemini-helium", "MEDIUM")


async def test_changing_the_model_alone_keeps_a_level_it_offers(client: AsyncClient) -> None:
    """A stored level the new model doesn't offer moves to the nearest one it does."""
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    await client.patch(
        f"/portfolios/{pid}/settings", json={"thinking_level": "MINIMAL"}, headers=headers
    )
    resp = await client.patch(
        f"/portfolios/{pid}/settings", json={"ai_model": "gemini-4-hydrogen"}, headers=headers
    )
    assert (resp.json()["ai_model"], resp.json()["thinking_level"]) == (
        "gemini-4-hydrogen", "LOW",
    )


@pytest.mark.parametrize(
    ("model", "level", "expected"),
    [
        ("gemini-helium", "MINIMAL", "MINIMAL"),
        ("gemini-4-hydrogen", "MINIMAL", "LOW"),
        ("gemini-4-hydrogen", "XHIGH", "XHIGH"),
        ("gemini-3.8-flash", "XHIGH", "HIGH"),
        ("gemini-3.8-flash", "MINIMAL", "LOW"),
        ("gemini-helium", None, "MEDIUM"),
        ("gemini-helium", "NONSENSE", "MEDIUM"),
    ],
)
def test_thinking_for_picks_a_level_the_model_accepts(
    model: str, level: str | None, expected: str
) -> None:
    assert thinking_for(model, level) == expected


def test_every_model_offers_the_default_level() -> None:
    for model, levels in MODEL_THINKING_LEVELS.items():
        assert "MEDIUM" in levels, model
        assert set(levels) <= set(THINKING_CHOICES), model


async def test_pii_redaction_needs_a_transcription_model(client: AsyncClient) -> None:
    """Redaction is done by the transcription service, so the two cannot both be chosen."""
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    both = await client.patch(
        f"/portfolios/{pid}/settings",
        json={"transcription_model": "none", "pii_mode": "TRANSCRIPT"},
        headers=headers,
    )
    assert both.status_code == 409 and "PII redaction" in both.json()["detail"]

    ok = await client.patch(
        f"/portfolios/{pid}/settings", json={"transcription_model": "none"}, headers=headers
    )
    assert ok.status_code == 200
    via_old_route = await client.patch(
        f"/portfolios/{pid}/pii-mode", json={"pii_mode": "TRANSCRIPT"}, headers=headers
    )
    assert via_old_route.status_code == 409

    await client.patch(
        f"/portfolios/{pid}/settings",
        json={"transcription_model": "assemblyai-stt-3-7", "pii_mode": "TRANSCRIPT"},
        headers=headers,
    )
    back_to_none = await client.patch(
        f"/portfolios/{pid}/settings", json={"transcription_model": "none"}, headers=headers
    )
    assert back_to_none.status_code == 409


@pytest.mark.parametrize(
    "body", [{"transcription_model": "universal-3-pro"}, {"ai_model": "gemini-2.5-pro"}]
)
async def test_unknown_models_are_rejected(client: AsyncClient, body: dict[str, str]) -> None:
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    resp = await client.patch(f"/portfolios/{pid}/settings", json=body, headers=headers)
    assert resp.status_code == 422


async def test_model_names_stay_admin_only(client: AsyncClient) -> None:
    """Model and vendor names appear only on the admin Settings page, never in the process
    list (which every member reads), and a supervisor cannot open the settings."""
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    await client.patch(
        f"/portfolios/{pid}/settings", json={"transcription_model": "none"}, headers=headers
    )
    listing = await client.get("/portfolios", headers=headers)
    for name in ("gemini", "assemblyai", "universal", "hydrogen", "flash"):
        assert name not in listing.text.lower()
    assert [p["transcribes"] for p in listing.json() if p["id"] == pid] == [False]

    sup = await client.post("/auth/dev-login", json={"email": "sup@example.com"})
    resp = await client.get(
        f"/portfolios/{pid}/settings",
        headers={"Authorization": f"Bearer {sup.json()['access_token']}"},
    )
    assert resp.status_code in (401, 403)
    assert (await client.get("/processing-choices", headers=headers)).status_code == 404


def test_calls_do_not_carry_model_names() -> None:
    from app.schemas import CallOut

    assert "transcription_model" not in CallOut.model_fields
    assert "ai_model" not in CallOut.model_fields


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (
            "max attempts (5) exhausted: 404 NOT_FOUND. models/gemini-4-hydrogen is not found",
            "404 NOT_FOUND. the AI model is not found",
        ),
        ("fatal: Gemini 3.8 Flash refused the request", "the AI refused the request"),
        ("AssemblyAI returned error", "the transcription service returned error"),
        ("model universal-2 unavailable", "model the transcription model unavailable"),
        ("The recording could not be read.", "The recording could not be read."),
    ],
)
def test_errors_shown_to_users_name_no_models(raw: str, shown: str) -> None:
    from app.api.calls import _clean_error

    assert _clean_error(raw) == shown


async def test_only_a_super_admin_changes_the_models(client: AsyncClient) -> None:
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    sup = await client.post("/auth/dev-login", json={"email": "sup@example.com"})
    resp = await client.patch(
        f"/portfolios/{pid}/settings",
        json={"ai_model": "gemini-3.8-flash"},
        headers={"Authorization": f"Bearer {sup.json()['access_token']}"},
    )
    assert resp.status_code in (401, 403)


async def test_raw_transcript_upload_is_refused_without_transcription(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings, "r2_endpoint_url", "")
    monkeypatch.setattr(settings, "dev_storage_dir", str(tmp_path))
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    await client.patch(
        f"/portfolios/{pid}/settings", json={"transcription_model": "none"}, headers=headers
    )
    aid = (
        await client.post(f"/portfolios/{pid}/agents", json={"name": "Asha"}, headers=headers)
    ).json()["id"]
    resp = await client.post(
        f"/portfolios/{pid}/agents/{aid}/recordings",
        files=[("files", ("a.mp3", b"audio", "audio/mpeg"))],
        data={"option": "RAW_ONLY"},
        headers=headers,
    )
    assert resp.status_code == 400 and "no transcript" in resp.json()["detail"]
    assert not list(os.walk(tmp_path))[0][1], "nothing is stored for a refused upload"


def test_speech_models_per_choice() -> None:
    assert speech_models_for("assemblyai-stt-3-7") == ["assemblyai-stt-3-7", "universal-2"]
    assert speech_models_for("universal-2") == ["universal-2"]


# --- the pipeline ---------------------------------------------------------------------------
class _NoSttAllowed(StubStt):
    async def submit(self, **kwargs: object) -> str:  # type: ignore[override]
        raise AssertionError("a process with no transcription must never call the STT service")


class _SpyStt(StubStt):
    def __init__(self) -> None:
        super().__init__()
        self.speech_models: list[str] | None = None

    async def submit(self, **kwargs: object) -> str:  # type: ignore[override]
        self.speech_models = kwargs.get("speech_models")  # type: ignore[assignment]
        return await super().submit(**kwargs)  # type: ignore[arg-type]

    async def fetch_transcript(self, **kwargs: object) -> Transcript:  # type: ignore[override]
        t = await super().fetch_transcript(**kwargs)  # type: ignore[arg-type]
        return replace(t, speech_model="universal-2")  # what the provider reports it used


class _SpyMerged(StubMerged):
    def __init__(self) -> None:
        self.seen: dict[str, object] = {}

    async def evaluate(self, **kwargs):  # type: ignore[no-untyped-def,override]
        self.seen = kwargs
        return await super().evaluate(**kwargs)


async def _seed(
    transcription: str, ai_model: str, *, option: str = "FULL", thinking: str = "MEDIUM"
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    from app.checklists.service import create_default_checklist

    async with session_scope() as s:
        p = Portfolio(
            name="P", transcription_model=transcription, ai_model=ai_model,
            thinking_level=thinking,
        )
        s.add(p)
        await s.flush()
        await create_default_checklist(s, p.id)
        s.add(Document(
            portfolio_id=p.id, r2_uri="seed://process.md", filename="Process.md",
            sha256="b" * 64, text="Always verify the consumer.",
        ))
        a = Agent(portfolio_id=p.id, name="A")
        s.add(a)
        await s.flush()
        c = Call(agent_id=a.id, portfolio_id=p.id, r2_audio_uri=f"{p.id}/{a.id}/rec.mp3",
                 option=option)
        s.add(c)
        await s.flush()
        job_id = await queue.enqueue(s, call_id=c.id, portfolio_id=p.id, max_attempts=3)
    return p.id, c.id, job_id


def _deps(stt: StubStt, merged: StubMerged, storage: FakeStorage) -> EngineDeps:
    cfg = get_settings()
    return EngineDeps(
        settings=cfg,
        limiters=build_limiters(cfg.ratelimit),
        make_daily_cap=default_make_daily_cap(cfg),
        stt=stt,
        judge=StubJudge(),
        storage=storage,
        merged=merged,
        subjective=StubSubjective(),
        rewriter=StubNarrative(),
    )


async def _tick(deps: EngineDeps) -> None:
    from app.worker.loop import tick

    await tick(deps, "w1")


async def _row(sql: str, **params: object) -> tuple:  # type: ignore[type-arg]
    async with session_scope() as s:
        return tuple((await s.execute(text(sql), params)).one())


@pytest.mark.usefixtures("db_ready")
async def test_no_transcription_audits_the_recording_directly() -> None:
    pid, call_id, job_id = await _seed("none", "gemini-3.8-flash", thinking="HIGH")
    storage = FakeStorage()
    storage.recordings[f"{pid}/x"] = b""  # unrelated object; the call's own audio below
    async with session_scope() as s:
        audio_key = (await s.get(Call, call_id)).r2_audio_uri  # type: ignore[union-attr]
    storage.recordings[audio_key] = b"the-recording"
    merged = _SpyMerged()
    deps = _deps(_NoSttAllowed(), merged, storage)

    await _tick(deps)  # PENDING_TRANSCRIPTION skips straight to PENDING_JUDGE (no STT, no park)
    assert (await _row("SELECT state FROM jobs WHERE id = :j", j=job_id))[0] == "PENDING_JUDGE"
    await _tick(deps)
    assert (await _row("SELECT state FROM jobs WHERE id = :j", j=job_id))[0] == "DONE"

    seen = merged.seen
    assert seen["transcript"] is None
    assert seen["audio"].data == b"the-recording"  # type: ignore[union-attr]
    assert seen["model"] == "gemini-3.8-flash"
    assert seen["thinking"] == "HIGH"
    assert seen["kb"].names == ["Process.md"]  # type: ignore[union-attr]
    tx_uri, tx_model, ai_model, thinking = await _row(
        "SELECT r2_transcript_uri, transcription_model, ai_model, thinking_level FROM calls "
        "WHERE id = :c",
        c=call_id,
    )
    assert (tx_uri, tx_model, ai_model, thinking) == (None, "none", "gemini-3.8-flash", "HIGH")
    assert storage.transcripts == {}
    report = await _row("SELECT count(*) FROM reports WHERE call_id = :c", c=call_id)
    assert report[0] == 1


@pytest.mark.usefixtures("db_ready")
async def test_the_chosen_speech_model_is_requested_and_recorded() -> None:
    pid, call_id, job_id = await _seed("universal-2", "gemini-4-hydrogen")
    stt = _SpyStt()
    merged = _SpyMerged()
    deps = _deps(stt, merged, FakeStorage())
    await _tick(deps)  # submitted, parked awaiting the transcript
    assert stt.speech_models == ["universal-2"]
    async with session_scope() as s:
        await queue.advance_to_judge_by_transcript(s, f"stub-transcript-{call_id}")
    await _tick(deps)
    assert (await _row("SELECT state FROM jobs WHERE id = :j", j=job_id))[0] == "DONE"
    assert merged.seen["transcript"] is not None
    assert merged.seen["model"] == "gemini-4-hydrogen"
    assert merged.seen["thinking"] == "MEDIUM"
    _uri, tx_model, ai_model = await _row(
        "SELECT r2_transcript_uri, transcription_model, ai_model FROM calls WHERE id = :c",
        c=call_id,
    )
    assert (tx_model, ai_model) == ("universal-2", "gemini-4-hydrogen")


@pytest.mark.usefixtures("db_ready")
async def test_a_raw_transcript_call_fails_plainly_without_transcription() -> None:
    _pid, _call_id, job_id = await _seed("none", "gemini-4-hydrogen", option="RAW_ONLY")
    deps = _deps(_NoSttAllowed(), _SpyMerged(), FakeStorage())
    await _tick(deps)
    state, error = await _row("SELECT state, last_error FROM jobs WHERE id = :j", j=job_id)
    assert state == "FAILED" and "set to make no transcript" in error


async def test_an_audio_only_call_explains_the_missing_transcript(client: AsyncClient) -> None:
    headers = await _admin(client)
    pid = await _portfolio(client, headers)
    async with session_scope() as s:
        a = Agent(portfolio_id=uuid.UUID(pid), name="A")
        s.add(a)
        await s.flush()
        c = Call(agent_id=a.id, portfolio_id=uuid.UUID(pid), r2_audio_uri="k",
                 transcription_model="none")
        s.add(c)
        await s.flush()
        call_id = c.id
    resp = await client.get(f"/portfolios/{pid}/calls/{call_id}/transcript", headers=headers)
    assert resp.status_code == 404 and resp.json()["detail"] == NO_TRANSCRIPT_DETAIL


@pytest.mark.usefixtures("db_ready")
async def test_local_disk_recordings_are_handed_to_the_stt_service(tmp_path: Path) -> None:
    """Development storage has no public URL; the recording bytes are uploaded instead."""
    from app.orchestration.handlers import JobView, handle_transcription
    from app.ratelimit.caps import DailyCap, InMemoryDailyUsageStore
    from app.storage import LocalDiskStorage

    pid, call_id, _job_id = await _seed("assemblyai-stt-3-7", "gemini-4-hydrogen")
    storage = LocalDiskStorage(str(tmp_path))
    async with session_scope() as s:
        key = (await s.get(Call, call_id)).r2_audio_uri  # type: ignore[union-attr]
    await storage.put_recording(key, b"the-recording", "audio/mpeg")

    class _Uploading(StubStt):
        def __init__(self) -> None:
            super().__init__()
            self.uploaded: bytes | None = None
            self.url: str | None = None

        async def upload_audio(self, data: bytes) -> str:
            self.uploaded = data
            return "https://provider/upload/1"

        async def submit(self, **kwargs: object) -> str:  # type: ignore[override]
            self.url = str(kwargs["audio_url"])
            return "t-1"

    stt = _Uploading()
    job = JobView(
        id=uuid.uuid4(), call_id=call_id, portfolio_id=pid, transcript_id=None,
        audio_uri=key, transcript_uri=None,
    )
    async with session_scope() as s:
        await handle_transcription(
            job, session=s, limiters=build_limiters(get_settings().ratelimit),
            daily_cap=DailyCap(InMemoryDailyUsageStore(), cap=1000), stt=stt, storage=storage,
        )
    assert stt.uploaded == b"the-recording"
    assert stt.url == "https://provider/upload/1"


@pytest.mark.usefixtures("db_ready")
async def test_a_stored_level_the_model_refuses_is_never_sent() -> None:
    pid, _call_id, job_id = await _seed(
        "none", "gemini-3.8-flash", thinking="XHIGH"  # e.g. written before a model change
    )
    storage = FakeStorage()
    async with session_scope() as s:
        key = (await s.get(Call, _call_id)).r2_audio_uri  # type: ignore[union-attr]
    storage.recordings[key] = b"the-recording"
    merged = _SpyMerged()
    deps = _deps(_NoSttAllowed(), merged, storage)
    await _tick(deps)
    await _tick(deps)
    assert (await _row("SELECT state FROM jobs WHERE id = :j", j=job_id))[0] == "DONE"
    assert merged.seen["thinking"] == "HIGH"
