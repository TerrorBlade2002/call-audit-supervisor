"""AI cost tracking, cache-friendly request order, and the Vertex AI switch.

Costs are estimates from list prices, so what matters here: the arithmetic per request is
right (cached input at the cached price, thinking at the output price), a transcription is
billed once per call, a failed step still records what it spent, recording never breaks
processing, and every request puts what is the same for each call of a process before the
call's own recording and transcript, so Gemini's implicit cache can reuse it.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types
from httpx import AsyncClient
from sqlalchemy import func, select

from app.config import RateLimitSettings, Settings
from app.costs.prices import gemini_price
from app.costs.usage import (
    collect_usage,
    record_gemini,
    record_transcription,
    store_usage,
)
from app.db import session_scope
from app.judge import gemini as gemini_mod
from app.judge.gemini import AudioRef, KbFile, KnowledgeBase
from app.judge.quick_audit import AuditItem, GeminiQuickAuditor, QuickAuditOut
from app.kb import ai_check
from app.models import Agent, AiUsage, Call
from app.stt import Transcript, Utterance

_FAST = RateLimitSettings(RETRY_BASE_SECONDS=0.0, RETRY_CAP_SECONDS=0.0, RETRY_MAX_ATTEMPTS=2)


def _usage(prompt: int, cached: int, output: int, thoughts: int, audio: int = 0) -> Any:
    details = [SimpleNamespace(modality=types.MediaModality.TEXT, token_count=prompt - audio)]
    if audio:
        details.append(SimpleNamespace(modality=types.MediaModality.AUDIO, token_count=audio))
    return SimpleNamespace(
        prompt_token_count=prompt,
        cached_content_token_count=cached,
        candidates_token_count=output,
        thoughts_token_count=thoughts,
        prompt_tokens_details=details,
    )


# ── cost arithmetic ─────────────────────────────────────────────────────────────────────────
def test_a_gemini_request_is_costed_with_cached_input_at_the_cached_price() -> None:
    resp = SimpleNamespace(usage_metadata=_usage(100_000, 60_000, 2_000, 3_000, audio=1_500))
    with collect_usage() as events:
        e = record_gemini(resp, step="quick_audit", model="gemini-helium", thinking="MEDIUM",
                          backend="developer", regional=False)
    assert e is not None and events == [e]
    # Helium: $1.50 in, $0.075 cached, $7.50 out (thinking billed as output), per 1M tokens.
    assert e.cost_usd == pytest.approx((40_000 * 1.50 + 60_000 * 0.075 + 5_000 * 7.50) / 1e6)
    assert e.saved_usd == pytest.approx(60_000 * (1.50 - 0.075) / 1e6)
    assert (e.input_tokens, e.cached_tokens, e.output_tokens, e.thinking_tokens) == (
        100_000, 60_000, 2_000, 3_000
    )
    assert e.audio_tokens == 1_500 and e.audio_seconds == pytest.approx(50.0)  # 30 tokens/s
    assert e.prices["exact"] is True


def test_a_regional_vertex_endpoint_costs_ten_percent_more() -> None:
    resp = SimpleNamespace(usage_metadata=_usage(10_000, 0, 1_000, 0))
    base = record_gemini(resp, step="x", model="gemini-helium", backend="vertex", regional=False)
    regional = record_gemini(resp, step="x", model="gemini-helium", backend="vertex",
                             regional=True)
    assert base and regional
    assert regional.cost_usd == pytest.approx(base.cost_usd * 1.10)


def test_an_unknown_model_is_priced_like_helium_and_marked_inexact() -> None:
    price, exact = gemini_price("gemini-something-new", datetime.now(UTC).date())
    assert exact is False
    assert price == gemini_price("gemini-helium", datetime.now(UTC).date())[0]


def test_3_8_flash_price_doubles_in_2027() -> None:
    from datetime import date

    dec, _ = gemini_price("gemini-3.8-flash", date(2026, 12, 31))
    jan, _ = gemini_price("gemini-3.8-flash", date(2027, 1, 1))
    assert (dec.input, dec.output) == (0.75, 3.75)
    assert (jan.input, jan.cached_input, jan.output) == (1.50, 0.15, 7.50)


def test_a_response_without_usage_is_not_costed_and_nothing_breaks() -> None:
    with collect_usage() as events:
        assert record_gemini(SimpleNamespace(), step="x", model="gemini-helium") is None
    assert events == []
    # Outside a collecting scope a request is only logged.
    assert record_gemini(
        SimpleNamespace(usage_metadata=_usage(10, 0, 1, 0)), step="x", model="gemini-helium"
    )


def test_a_transcription_is_costed_per_audio_hour_with_its_add_ons() -> None:
    plain = record_transcription(duration_sec=3600, model="assemblyai-stt-3-7",
                                 pii_text=False, pii_audio=False)
    assert plain and plain.cost_usd == pytest.approx(0.21 + 0.02)  # model + speaker labels
    pii = record_transcription(duration_sec=1800, model="universal-2",
                               pii_text=True, pii_audio=True)
    assert pii and pii.cost_usd == pytest.approx((0.15 + 0.02 + 0.08 + 0.05) / 2)
    assert record_transcription(duration_sec=None, model=None, pii_text=False,
                                pii_audio=False) is None


# ── storing ─────────────────────────────────────────────────────────────────────────────────
async def _call(client: AsyncClient) -> tuple[uuid.UUID, uuid.UUID, dict[str, str]]:
    token = (
        await client.post("/auth/dev-login", json={"email": "admin@example.com", "as_admin": True})
    ).json()["access_token"]
    admin = {"Authorization": f"Bearer {token}"}
    pid = uuid.UUID((await client.post("/portfolios", json={"name": "Costs"}, headers=admin))
                    .json()["id"])
    async with session_scope() as s:
        agent = Agent(portfolio_id=pid, name="A")
        s.add(agent)
        await s.flush()
        call = Call(agent_id=agent.id, portfolio_id=pid, r2_audio_uri="x",
                    original_filename="c.mp3", option="QUICK_AUDIT")
        s.add(call)
        await s.flush()
        return pid, call.id, admin


async def test_a_calls_transcription_is_stored_once_and_ai_requests_every_time(
    client: AsyncClient,
) -> None:
    pid, call_id, _ = await _call(client)
    for _ in range(2):  # the step ran twice (a retry that fetched the transcript again)
        with collect_usage() as events:
            record_transcription(duration_sec=600, model="assemblyai-stt-3-7",
                                 pii_text=False, pii_audio=False)
            record_gemini(SimpleNamespace(usage_metadata=_usage(9_000, 5_000, 800, 1_200)),
                          step="quick_audit", model="gemini-helium")
        async with session_scope() as s:
            await store_usage(s, events, portfolio_id=pid, call_id=call_id)
    async with session_scope() as s:
        rows = (await s.scalars(select(AiUsage).where(AiUsage.call_id == call_id))).all()
    assert sorted(r.step for r in rows) == ["quick_audit", "quick_audit", "transcription"]
    stt = next(r for r in rows if r.step == "transcription")
    assert stt.cost_usd == Decimal("0.038333")  # 10 min at $0.23/h
    assert all(r.portfolio_id == pid for r in rows)


async def test_a_cost_that_cannot_be_saved_never_undoes_the_step(client: AsyncClient) -> None:
    pid, call_id, _ = await _call(client)
    with collect_usage() as events:
        record_gemini(SimpleNamespace(usage_metadata=_usage(10, 0, 1, 0)), step="x",
                      model="gemini-helium")
    async with session_scope() as s:
        s.add(Agent(portfolio_id=pid, name="Kept"))  # the step's own change
        await store_usage(s, events, portfolio_id=pid, call_id=uuid.uuid4())  # no such call
    async with session_scope() as s:
        assert await s.scalar(select(func.count()).select_from(Agent).where(
            Agent.portfolio_id == pid, Agent.name == "Kept")) == 1
        assert await s.scalar(select(func.count()).select_from(AiUsage).where(
            AiUsage.portfolio_id == pid)) == 0


# ── the dashboard ───────────────────────────────────────────────────────────────────────────
async def test_the_cost_dashboard_reports_per_call_per_minute_and_caching(
    client: AsyncClient,
) -> None:
    pid, call_id, admin = await _call(client)
    async with session_scope() as s:
        other = Call(agent_id=(await s.scalar(select(Call.agent_id).where(Call.id == call_id))),
                     portfolio_id=pid, r2_audio_uri="y", original_filename="d.mp3",
                     option="QUICK_AUDIT")
        s.add(other)
        await s.flush()
        rows = [
            # call 1: 6 minutes, $0.02 STT + $0.10 AI with 30k of 50k input cached
            (call_id, "assemblyai", "transcription", 360.0, "0.02", "0", 0, 0),
            # (the AI's audio-token estimate, 7.2 min, gives way to the transcription's 6)
            (call_id, "gemini", "quick_audit", 432.0, "0.10", "0.04", 50_000, 30_000),
            # call 2: 4 minutes, $0.01 STT + $0.07 AI, nothing cached
            (other.id, "assemblyai", "transcription", 240.0, "0.01", "0", 0, 0),
            (other.id, "gemini", "quick_audit", None, "0.07", "0", 50_000, 0),
            # Ask AI: no call
            (None, "gemini", "ask_ai", None, "0.005", "0", 2_000, 0),
        ]
        for cid, provider, step, secs, cost, saved, inp, cached in rows:
            s.add(AiUsage(portfolio_id=pid, call_id=cid, provider=provider, step=step,
                          model="m", audio_seconds=secs, cost_usd=Decimal(cost),
                          saved_usd=Decimal(saved), input_tokens=inp, cached_tokens=cached))

    resp = await client.get("/admin/ai-costs?days=30", headers=admin)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    t = data["totals"]
    assert t["calls"] == 2
    assert t["cost"] == pytest.approx(0.205)
    assert t["call_cost"] == pytest.approx(0.20)
    assert t["other_cost"] == pytest.approx(0.005)
    assert t["cost_per_call"] == pytest.approx(0.10)
    assert t["transcription_per_call"] == pytest.approx(0.015)
    assert t["ai_per_call"] == pytest.approx(0.085)
    assert t["audio_minutes"] == pytest.approx(10.0)
    assert t["cost_per_minute"] == pytest.approx(0.02)
    assert t["cache_hit_pct"] == pytest.approx(100 * 30_000 / 102_000)
    assert t["saved"] == pytest.approx(0.04)
    proc = next(p for p in data["by_process"] if p["portfolio_id"] == str(pid))
    assert (proc["name"], proc["calls"]) == ("Costs", 2)
    assert {r["call_id"] for r in data["recent_calls"]} == {str(call_id), str(other.id)}

    token = (await client.post("/auth/dev-login", json={"email": "sup@example.com"})).json()[
        "access_token"
    ]
    denied = await client.get("/admin/ai-costs", headers={"Authorization": f"Bearer {token}"})
    assert denied.status_code == 403


# ── request order (implicit caching) ────────────────────────────────────────────────────────
class _Resp:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = _usage(20_000, 12_000, 600, 900)


class _Models:
    def __init__(self, payload: str) -> None:
        self.payload = payload
        self.requests: list[dict[str, Any]] = []

    async def generate_content(self, *, model: str, contents: Any, config: Any) -> _Resp:
        self.requests.append({"model": model, "contents": contents, "config": config})
        return _Resp(self.payload)


class _Client:
    def __init__(self, payload: str) -> None:
        self.aio = SimpleNamespace(models=_Models(payload))


def _transcript(text: str) -> Transcript:
    return Transcript(transcript_id=text, duration_sec=60.0, text=text,
                      utterances=[Utterance(speaker="A", start_sec=0.0, end_sec=2.0, text=text)])


async def test_every_call_of_a_process_shares_the_same_request_prefix() -> None:
    items = [
        AuditItem(ref="Q1", text="Greeting", weight=10, severity="LRD", scoring="OBJECTIVE",
                  guidance="Within 3 seconds"),
        AuditItem(ref="Q2", text="Disclosure", weight=20, severity="HRD", scoring="OBJECTIVE",
                  guidance=""),
    ]
    payload = QuickAuditOut(items=[]).model_dump_json()
    client = _Client(payload)
    auditor = GeminiQuickAuditor(client=client, model="gemini-helium", retry=_FAST)
    kb = KnowledgeBase(files=(
        KbFile(name="Policy.pdf", mime_type="application/pdf", file_uri="https://f/1"),
        KbFile(name="Rates.xlsx", mime_type="application/vnd.ms-excel", data=b"xls"),
    ))
    with collect_usage() as events:
        for i in (1, 2):
            await auditor.audit(
                transcript=_transcript(f"call {i} words"), items=items, kb=kb,
                audio=AudioRef(data=f"audio-{i}".encode(), mime_type="audio/mp3"),
                process_brief="Collections, UK", system_prompt="Audit carefully.",
                thinking="MEDIUM",
            )
    first, second = (r["contents"][0].parts for r in client.aio.models.requests)
    audio_at = next(i for i, p in enumerate(first) if p.inline_data and p.inline_data.mime_type
                    == "audio/mp3")
    # Documents first (label + file each), then the process's scorecard text, then the call.
    assert first[0].text.startswith("KNOWLEDGE BASE DOCUMENT 1")
    assert first[1].file_data.file_uri == "https://f/1"
    assert first[3].inline_data.data == b"xls"
    assert "SCORECARD ITEMS" in first[audio_at - 1].text
    assert "Collections, UK" in first[audio_at - 1].text
    assert audio_at == len(first) - 2, "the recording and the transcript come last"
    assert "call 1 words" in first[-1].text
    assert all("call 1" not in (p.text or "") for p in first[:audio_at])
    # Everything before the recording is byte-for-byte the same for both calls.
    assert [p.model_dump() for p in first[:audio_at]] == [
        p.model_dump() for p in second[:audio_at]
    ]
    c1, c2 = (r["config"] for r in client.aio.models.requests)
    assert c1.system_instruction == c2.system_instruction
    # Each request's usage was recorded for the job.
    assert [e.step for e in events] == ["quick_audit", "quick_audit"]
    assert events[0].cached_tokens == 12_000 and events[0].thinking_level == "MEDIUM"


# ── Vertex AI ───────────────────────────────────────────────────────────────────────────────
def _settings(**env: str) -> Settings:
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


def test_vertex_is_configured_by_project_not_api_key() -> None:
    dev = _settings(GEMINI_API_KEY="")
    assert not dev.uses_vertex and not dev.gemini_configured
    vertex = _settings(GEMINI_BACKEND="vertex", GOOGLE_CLOUD_PROJECT="my-proj")
    assert vertex.uses_vertex and vertex.gemini_configured and not vertex.vertex_regional
    assert _settings(GEMINI_BACKEND="Vertex", GOOGLE_CLOUD_PROJECT="p",
                     GOOGLE_CLOUD_LOCATION="europe-west4").vertex_regional
    assert not _settings(GEMINI_BACKEND="vertex").gemini_configured, "needs a project"


def test_the_client_targets_the_configured_service(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[dict[str, Any]] = []
    monkeypatch.setattr(gemini_mod.genai, "Client", lambda **kw: made.append(kw) or kw)
    seen: list[dict[str, Any]] = []

    from google.oauth2 import service_account

    monkeypatch.setattr(
        service_account.Credentials, "from_service_account_info",
        classmethod(lambda cls, info, scopes: seen.append(info) or "creds"),
    )
    gemini_mod.build_gemini_client(_settings(GEMINI_API_KEY="k"))
    assert made[-1] == {"api_key": "k", "vertexai": False}

    key = {"type": "service_account", "project_id": "p", "client_email": "x@p.iam"}
    gemini_mod.build_gemini_client(_settings(
        GEMINI_BACKEND="vertex", GOOGLE_CLOUD_PROJECT="p",
        GOOGLE_SERVICE_ACCOUNT_JSON=base64.b64encode(json.dumps(key).encode()).decode(),
    ))
    assert made[-1] == {"vertexai": True, "project": "p", "location": "global",
                        "credentials": "creds"}
    assert seen[-1] == key
    gemini_mod.build_gemini_client(_settings(
        GEMINI_BACKEND="vertex", GOOGLE_CLOUD_PROJECT="p", GOOGLE_CLOUD_LOCATION="us-central1",
        GOOGLE_SERVICE_ACCOUNT_JSON=json.dumps(key),
    ))
    assert made[-1]["location"] == "us-central1" and seen[-1] == key
    gemini_mod.build_gemini_client(_settings(GEMINI_BACKEND="vertex", GOOGLE_CLOUD_PROJECT="p"))
    assert made[-1]["credentials"] is None, "no key: Application Default Credentials"


def test_on_vertex_recordings_go_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.worker import main as worker_main

    # Decided by the client in use (the AI provider an admin chose), not the environment.
    monkeypatch.setattr(worker_main, "settings", _settings(
        GEMINI_API_KEY="k", GEMINI_USE_FILES_API="true"))
    vertex = SimpleNamespace(_api_client=SimpleNamespace(vertexai=True))
    assert worker_main._build_audio_uploader(vertex) is None
    assert worker_main._build_audio_uploader(object()) is not None


async def test_the_kb_read_check_sends_the_document_inline_on_vertex() -> None:
    class _Files:
        async def upload(self, **_: Any) -> Any:
            raise AssertionError("Vertex AI has no Files API")

    models = _Models(json.dumps({"readable": True, "problem": ""}))
    client = SimpleNamespace(aio=SimpleNamespace(models=models, files=_Files()),
                             _api_client=SimpleNamespace(vertexai=True))
    with collect_usage() as events:
        problem = await ai_check.ai_read_check(client=client, model="gemini-helium",
                                               data=b"%PDF-1.4", mime_type="application/pdf")
    assert problem is None
    doc = models.requests[0]["contents"][0].parts[0]
    assert doc.inline_data.data == b"%PDF-1.4"
    assert [e.step for e in events] == ["kb_check"]


def test_usage_records_which_service_ran_it(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.config

    resp = SimpleNamespace(usage_metadata=_usage(1_000, 0, 100, 0))
    monkeypatch.setattr(app.config, "get_settings", lambda: _settings(
        GEMINI_BACKEND="vertex", GOOGLE_CLOUD_PROJECT="p", GOOGLE_CLOUD_LOCATION="europe-west4"))
    e = record_gemini(resp, step="x", model="gemini-helium")
    assert e and e.backend == "vertex" and e.prices["regional"] is True
    monkeypatch.setattr(app.config, "get_settings", lambda: _settings(GEMINI_API_KEY="k"))
    e = record_gemini(resp, step="x", model="gemini-helium")
    assert e and e.backend == "developer" and e.prices["regional"] is False
