"""Worker entrypoint.

Phase 2 fills in the durable loop (claim with FOR UPDATE SKIP LOCKED, dispatch by
state, retry/backoff/dead-letter) and the reconciler sweep. For now this is a runnable
skeleton that wires config + limiters so the container boots and the shape is fixed.
"""

from __future__ import annotations

import asyncio
import signal
import socket

import httpx
import structlog

from app.config import settings
from app.judge import provider
from app.judge.client import GeminiJudge, JudgeClient, StubJudge
from app.judge.gemini import AudioUploader, GeminiFileUploader, is_vertex_client
from app.judge.merged import GeminiMerged, MergedGenerator, StubMerged
from app.judge.narrative import GeminiNarrative, NarrativeGenerator, StubNarrative
from app.judge.quick_audit import GeminiQuickAuditor, QuickAuditor, StubQuickAuditor
from app.judge.subjective import GeminiSubjective, StubSubjective, SubjectiveGenerator
from app.notifier import PgNotifier, StatusNotifier
from app.orchestration.engine import EngineDeps, default_make_daily_cap
from app.orchestration.stubs import StubStt
from app.ratelimit import build_limiters
from app.storage import StorageService, build_storage
from app.stt import WEBHOOK_AUTH_HEADER
from app.stt.assemblyai import AssemblyAIClient
from app.worker.loop import run_loop, run_reconciler, run_retention

log = structlog.get_logger("worker")


def _build_stt(http: httpx.AsyncClient) -> object:
    """Real AssemblyAI client when an API key is set, else the stub (local dev)."""
    if not settings.assemblyai_api_key:
        log.warning("worker.stt_stub", reason="ASSEMBLYAI_API_KEY unset")
        return StubStt()
    webhook_url: str | None = None
    if settings.public_base_url and settings.assemblyai_webhook_secret:
        webhook_url = f"{settings.public_base_url.rstrip('/')}/webhooks/assemblyai"
        log.info("worker.stt_webhook_enabled", webhook_url=webhook_url)
    else:
        missing = [
            name
            for name, value in (
                ("PUBLIC_BASE_URL", settings.public_base_url),
                ("ASSEMBLYAI_WEBHOOK_SECRET", settings.assemblyai_webhook_secret),
            )
            if not value
        ]
        log.warning(
            "worker.stt_webhook_disabled",
            missing=",".join(missing),
            fallback="reconciler polling",
        )
    policies = settings.pii_policies()
    # Whether redaction actually runs is now decided PER CALL from the portfolio's pii_mode;
    # these are the parameters used when it does. The env flag below is only the fallback
    # default for callers that do not pass a per-call value.
    log.info(
        "worker.stt_pii_redaction_config",
        decided_by="portfolio.pii_mode",
        policies=len(policies),
        substitution=settings.assemblyai_redact_pii_sub,
        speech_models=",".join(settings.speech_models()),
    )
    return AssemblyAIClient(
        api_key=settings.assemblyai_api_key,
        base_url=settings.assemblyai_base_url,
        retry=settings.ratelimit,
        client=http,
        webhook_url=webhook_url,
        webhook_auth_header=WEBHOOK_AUTH_HEADER,
        webhook_secret=settings.assemblyai_webhook_secret,
        speech_models=settings.speech_models(),
        redact_pii=settings.assemblyai_redact_pii,
        redact_pii_policies=policies,
        redact_pii_sub=settings.assemblyai_redact_pii_sub,
    )


def _build_judge(gclient: object) -> JudgeClient:
    if gclient is None:
        log.warning("worker.judge_stub", reason="Gemini is not configured")
        return StubJudge()
    # Multimodal SDK judge (audio + transcript + thinking).
    return GeminiJudge(
        client=gclient, model=settings.gemini_model_primary, retry=settings.ratelimit
    )


def _build_subjective(gclient: object) -> SubjectiveGenerator:
    if gclient is None:
        return StubSubjective()
    return GeminiSubjective(
        client=gclient, model=settings.gemini_model_primary, retry=settings.ratelimit
    )


def _build_rewriter(gclient: object) -> NarrativeGenerator:
    if gclient is None:
        return StubNarrative()
    return GeminiNarrative(
        client=gclient, model=settings.gemini_model_primary, retry=settings.ratelimit
    )


def _build_merged(gclient: object) -> MergedGenerator:
    if gclient is None:
        return StubMerged()
    return GeminiMerged(
        client=gclient, model=settings.gemini_model_primary, retry=settings.ratelimit
    )


def _build_quick_auditor(gclient: object) -> QuickAuditor:
    if gclient is None:
        return StubQuickAuditor()
    return GeminiQuickAuditor(
        client=gclient, model=settings.gemini_model_primary, retry=settings.ratelimit
    )


def _build_audio_uploader(gclient: object) -> AudioUploader | None:
    """Files API uploader when Gemini is real and the flag is on; None → inline bytes."""
    if gclient is None or not settings.gemini_use_files_api or is_vertex_client(gclient):
        return None  # Vertex AI has no Files API: recordings and documents go inline
    return GeminiFileUploader(
        client=gclient,
        retry=settings.ratelimit,
        poll_seconds=settings.gemini_file_poll_seconds,
        timeout_seconds=settings.gemini_file_timeout_seconds,
    )


def build_deps(
    http: httpx.AsyncClient, gclient: object | None = None, base: EngineDeps | None = None
) -> EngineDeps:
    """Assemble engine dependencies around one Gemini client (None → the AI stubs). With
    ``base``, its storage, rate limits, transcription and notifier are shared, so every AI
    provider draws on the same ones."""
    if base is None:
        storage: StorageService = build_storage(settings)
        limiters = build_limiters(settings.ratelimit)
        stt = _build_stt(http)
        notifier: StatusNotifier = PgNotifier()
    else:
        storage, limiters, stt, notifier = base.storage, base.limiters, base.stt, base.notifier
    return EngineDeps(
        settings=settings,
        limiters=limiters,
        make_daily_cap=default_make_daily_cap(settings),
        stt=stt,  # type: ignore[arg-type]
        judge=_build_judge(gclient),
        storage=storage,
        notifier=notifier,
        merged=_build_merged(gclient),
        subjective=_build_subjective(gclient),
        rewriter=_build_rewriter(gclient),
        audio_uploader=_build_audio_uploader(gclient),
        quick_auditor=_build_quick_auditor(gclient),
    )


class ProviderDeps:
    """The engine dependencies for the AI provider in effect (Admin → AI provider): built
    once per provider and reused, so a switch takes effect on the next claimed batch."""

    def __init__(self, http: httpx.AsyncClient, base: EngineDeps) -> None:
        self._http = http
        self._base = base
        self._source = provider.ProviderSource(settings)
        self._by_provider: dict[provider.Provider, EngineDeps] = {}

    async def current(self) -> EngineDeps:
        chosen = await self._source.current()
        if chosen is None:
            return self._base  # no Gemini service configured: the stubs
        deps = self._by_provider.get(chosen)
        if deps is None:
            gclient = provider.client_for(settings, chosen)
            deps = self._by_provider[chosen] = build_deps(self._http, gclient, self._base)
            log.info(
                "worker.ai_provider_ready",
                backend=chosen.backend,
                location=chosen.location,
                gemini_files_api=deps.audio_uploader is not None,
            )
        return deps


async def run() -> None:
    worker_id = f"{socket.gethostname()}:{id(object())}"
    http = httpx.AsyncClient(timeout=30.0)
    # The base holds what every AI provider shares (and runs the reconciler and retention);
    # the AI steps use the provider in effect, picked per claimed batch.
    deps = build_deps(http)
    providers = ProviderDeps(http, deps)
    log.info(
        "worker.start",
        env=settings.env,
        worker_id=worker_id,
        gemini_rpm=settings.ratelimit.gemini_rpm,
        gemini_services=",".join(k for k, ok in provider.available(settings).items() if ok),
        aai_inflight=settings.ratelimit.aai_max_inflight,
        daily_cap=settings.ratelimit.daily_cap_per_portfolio,
    )

    stop = asyncio.Event()

    def _handle(*_: object) -> None:
        log.info("worker.shutdown_signal")
        stop.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle)
        except NotImplementedError:  # Windows dev
            pass

    _try_apply_lifecycle()

    try:
        await asyncio.gather(
            run_loop(deps, worker_id, stop, providers.current),
            run_reconciler(deps, stop),
            run_retention(deps, stop),
        )
    finally:
        await http.aclose()


def _try_apply_lifecycle() -> None:
    """Best-effort: set native R2 lifecycle (recordings/transcripts/reports expire after the
    retention window; KB exempt). Needs a bucket-admin token; with an object-scoped token
    this is denied and the app-level retention sweep is the enforcement path instead."""
    if not settings.r2_endpoint_url:
        return
    from app.storage import build_s3_client, ensure_lifecycle

    s3 = build_s3_client(settings)
    days = settings.worker.retention_days
    for bucket in (
        settings.r2_bucket_recordings,
        settings.r2_bucket_transcripts,
        settings.r2_bucket_reports,
    ):
        try:
            ensure_lifecycle(s3, bucket, days=days)
            log.info("lifecycle.applied", bucket=bucket, days=days)
        except Exception as exc:  # noqa: BLE001 — best-effort; ANY failure (perms, network,
            # DNS, R2 unreachable at boot) must not crash the worker. The app-level retention
            # sweep enforces FR4 regardless.
            log.warning(
                "lifecycle.skipped", bucket=bucket,
                reason="R2 lifecycle not applied (perms/network); app-level retention enforces FR4",
                error=str(exc)[:120],
            )


def main() -> None:
    from app.logconfig import force_utf8_stdio

    force_utf8_stdio()  # Windows cp1252 stdout would crash on non-ASCII log content.
    asyncio.run(run())


if __name__ == "__main__":
    main()
