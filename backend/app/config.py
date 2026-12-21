"""Central configuration.

Every operational number — rate limits, caps, backoff, routing thresholds — lives
here as a default and is override-able by environment variable (NFR3: "flexible so
numbers and limits could be changed/modified later on"). Nothing is hardcoded at a
call site; code reads ``settings`` instead.

The defaults below are *derived* from the PRD reference volume (§5):
    2 portfolios x 10 agents x 30 recordings/day x 22 days = 13,200 calls/mo
    -> ~600 calls/day total, ~300/portfolio/day, ~1,100 audio-hours/mo.
See docs/RATE_LIMITS_AND_COST.md for the full derivation.
"""

from __future__ import annotations

import base64
import json
from functools import lru_cache
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.stt.redaction import (
    DEFAULT_PII_POLICIES,
    DEFAULT_PII_SUB,
    DEFAULT_SPEECH_MODELS,
    parse_csv_setting,
)


class RateLimitSettings(BaseSettings):
    """Provider quotas + our self-imposed caps. All env-override-able.

    These are deliberately conservative — they sit *under* provider limits so we
    never trip a vendor 429 in the common case, and degrade gracefully when we do.
    """

    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    # --- Gemini (Developer API) guardrails -----------------------------------
    # PILOT defaults: sized for one worker process with modest async concurrency, well
    # under a paid Tier-1 Gemini Pro quota. Sustained judge throughput ≈ concurrency × 60 /
    # judge_latency_s; at concurrency=4 and ~45s/judge that's ~5 calls/min — a burst of 10
    # drains in ~2 min, 20 in ~4 min. For production raise GEMINI_MAX_CONCURRENCY (and RPM/
    # TPM to match your tier) via env — a config change, not code (§19).
    gemini_rpm: int = Field(default=60, alias="GEMINI_RPM")
    gemini_tpm: int = Field(default=1_000_000, alias="GEMINI_TPM")
    gemini_rpd: int = Field(default=4_000, alias="GEMINI_RPD")
    gemini_max_concurrency: int = Field(default=4, alias="GEMINI_MAX_CONCURRENCY")

    # --- AssemblyAI guardrails ----------------------------------------------
    # Async submit-and-webhook: "concurrency" = in-flight transcripts, not threads.
    # Transcription is the cheap/fast leg; 8 in-flight is plenty for the pilot.
    aai_max_inflight: int = Field(default=8, alias="AAI_MAX_INFLIGHT")
    aai_rpm: int = Field(default=60, alias="AAI_RPM")

    # --- Per-portfolio daily cap (calls submitted to transcription / day) ----
    # PILOT default = 100/portfolio/day (~10 agents × ~10 recordings) — caps worst-case spend
    # while allowing real testing. Full volume is ~300; raise via env when you go live.
    daily_cap_per_portfolio: int = Field(default=100, alias="DAILY_CAP_PER_PORTFOLIO")

    # --- Retry / backoff (exponential + jitter, capped) ----------------------
    retry_max_attempts: int = Field(default=5, alias="RETRY_MAX_ATTEMPTS")
    retry_base_seconds: float = Field(default=2.0, alias="RETRY_BASE_SECONDS")
    retry_cap_seconds: float = Field(default=300.0, alias="RETRY_CAP_SECONDS")
    retry_jitter_ratio: float = Field(default=0.25, alias="RETRY_JITTER_RATIO")


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    claim_batch: int = Field(default=8, alias="WORKER_CLAIM_BATCH")
    lease_seconds: int = Field(default=300, alias="WORKER_LEASE_SECONDS")
    poll_interval_seconds: float = Field(default=2.0, alias="WORKER_POLL_INTERVAL_SECONDS")
    reconciler_interval_seconds: int = Field(default=30, alias="RECONCILER_INTERVAL_SECONDS")
    transcript_overdue_seconds: int = Field(
        default=60, alias="RECONCILER_TRANSCRIPT_OVERDUE_SECONDS"
    )
    # Retention (FR4): recordings + transcripts + reports are purged after this many days;
    # the KB is exempt (kept forever). Enforced app-side because R2 lifecycle needs a
    # bucket-admin token; set RETENTION_ENABLED=false to disable the sweep.
    retention_enabled: bool = Field(default=True, alias="RETENTION_ENABLED")
    retention_days: int = Field(default=30, alias="RETENTION_DAYS")
    retention_interval_seconds: int = Field(default=86400, alias="RETENTION_INTERVAL_SECONDS")


class RouterSettings(BaseSettings):
    """Judge escalation thresholds (§7.3) — tuned without redeploy."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    confidence_threshold: float = Field(default=0.75, alias="ROUTER_CONFIDENCE_THRESHOLD")
    min_evidence_chars: int = Field(default=24, alias="ROUTER_MIN_EVIDENCE_CHARS")
    max_escalation_fraction: float = Field(default=0.6, alias="ROUTER_MAX_ESCALATION_FRACTION")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    env: str = Field(default="local", alias="ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    # Public base URL of the api service (for the AssemblyAI webhook callback). When unset
    # (local dev), STT runs reconciler-poll-only — no webhook.
    public_base_url: str = Field(default="", alias="PUBLIC_BASE_URL")

    database_url: str = Field(
        default="postgresql+asyncpg://everest:everest@localhost:5432/everest",
        alias="DATABASE_URL",
    )

    # R2 / object storage
    r2_endpoint_url: str = Field(default="", alias="R2_ENDPOINT_URL")
    r2_access_key_id: str = Field(default="", alias="R2_ACCESS_KEY_ID")
    r2_secret_access_key: str = Field(default="", alias="R2_SECRET_ACCESS_KEY")
    r2_bucket_recordings: str = Field(default="everest-recordings", alias="R2_BUCKET_RECORDINGS")
    r2_bucket_transcripts: str = Field(default="everest-transcripts", alias="R2_BUCKET_TRANSCRIPTS")
    r2_bucket_kb: str = Field(default="everest-kb", alias="R2_BUCKET_KB")
    r2_bucket_reports: str = Field(default="everest-reports", alias="R2_BUCKET_REPORTS")
    r2_presign_ttl_seconds: int = Field(default=900, alias="R2_PRESIGN_TTL_SECONDS")
    # Local-dev fallback when R2 is not configured: shared transcript dir for api+worker.
    dev_storage_dir: str = Field(default=".devdata", alias="DEV_STORAGE_DIR")

    # External AI
    assemblyai_api_key: str = Field(default="", alias="ASSEMBLYAI_API_KEY")
    assemblyai_webhook_secret: str = Field(default="", alias="ASSEMBLYAI_WEBHOOK_SECRET")
    assemblyai_base_url: str = Field(
        default="https://api.assemblyai.com", alias="ASSEMBLYAI_BASE_URL"
    )
    # Speech models in priority order. Pinned, not defaulted: PII redaction is only supported
    # on the Universal models, and the provider documents its own default as varying by tier.
    assemblyai_speech_models: str = Field(
        default=",".join(DEFAULT_SPEECH_MODELS), alias="ASSEMBLYAI_SPEECH_MODELS"
    )
    # PII redaction (NFR6). ON by default and intended to stay on — turning it off means
    # unredacted transcripts get written to object storage. The worker logs loudly at startup
    # when it is off so that it can never be an unnoticed configuration drift.
    assemblyai_redact_pii: bool = Field(default=True, alias="ASSEMBLYAI_REDACT_PII")
    # Comma-separated override of app.stt.redaction.DEFAULT_PII_POLICIES. Empty = the default
    # set. The provider redacts NOTHING when this list is empty, so it is never sent empty.
    assemblyai_redact_pii_policies: str = Field(
        default="", alias="ASSEMBLYAI_REDACT_PII_POLICIES"
    )
    # "entity_name" -> [PERSON_NAME] (keeps audit signal), "hash" -> ####.
    assemblyai_redact_pii_sub: str = Field(
        default=DEFAULT_PII_SUB, alias="ASSEMBLYAI_REDACT_PII_SUB"
    )

    @property
    def uses_vertex(self) -> bool:
        return self.gemini_backend.strip().lower() == "vertex"

    @property
    def developer_configured(self) -> bool:
        """Whether the Gemini API (Google AI Studio) can be used: it has a key."""
        return bool(self.gemini_api_key)

    def service_account_info(self) -> dict[str, Any] | None:
        """The service-account key in GOOGLE_SERVICE_ACCOUNT_JSON (its JSON or base64 of it);
        None when it is empty or unreadable."""
        raw = self.google_service_account_json.strip()
        if not raw:
            return None
        try:
            info = json.loads(raw if raw.startswith("{") else base64.b64decode(raw).decode())
        except ValueError:  # bad base64, bad UTF-8 and bad JSON are all ValueErrors
            return None
        return info if isinstance(info, dict) else None

    @property
    def vertex_project(self) -> str:
        """The Google Cloud project for Vertex AI: GOOGLE_CLOUD_PROJECT, else the project the
        service-account key belongs to (so the key alone is enough)."""
        if self.google_cloud_project.strip():
            return self.google_cloud_project.strip()
        info = self.service_account_info()
        return str(info.get("project_id") or "") if info else ""

    @property
    def vertex_configured(self) -> bool:
        """Whether Vertex AI can be used: there is a project (from the key or set directly)."""
        return bool(self.vertex_project)

    @property
    def gemini_configured(self) -> bool:
        """Whether real Gemini calls can be made through either service (else the stubs)."""
        return self.developer_configured or self.vertex_configured

    @property
    def vertex_regional(self) -> bool:
        return self.uses_vertex and self.google_cloud_location.strip().lower() != "global"

    def speech_models(self) -> list[str]:
        return parse_csv_setting(self.assemblyai_speech_models, DEFAULT_SPEECH_MODELS)

    def pii_policies(self) -> list[str]:
        return parse_csv_setting(self.assemblyai_redact_pii_policies, DEFAULT_PII_POLICIES)
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    # Which Gemini service is called until an admin chooses one in the app (Admin -> AI
    # provider, see app.judge.provider): "developer" (Google AI Studio, GEMINI_API_KEY) or
    # "vertex" (Google Cloud Vertex AI, a service account). Same models and prompts, and the
    # same prices on the global endpoint. Vertex has no Files API, so recordings and
    # knowledge-base documents are sent inline with each request.
    gemini_backend: str = Field(default="developer", alias="GEMINI_BACKEND")
    # Optional: by default the project is the one the service-account key belongs to.
    google_cloud_project: str = Field(default="", alias="GOOGLE_CLOUD_PROJECT")
    # "global" is the cheapest endpoint; a region (e.g. "europe-west4") keeps processing in
    # that region at 10% more.
    google_cloud_location: str = Field(default="global", alias="GOOGLE_CLOUD_LOCATION")
    # The service account key, as its JSON text or base64 of it. Empty = the machine's
    # Application Default Credentials (gcloud auth application-default login, locally).
    google_service_account_json: str = Field(default="", alias="GOOGLE_SERVICE_ACCOUNT_JSON")
    # Drives all four judge agents (checklist, merged, feedback, ideal rewriter). Flash is the
    # §14.3 cost lever: it keeps the multimodal audio input, structured outputs and thinking
    # the agents rely on, at a fraction of Pro's per-token price. It is also STABLE, where
    # gemini-3.1-pro-preview was a preview model with no deprecation guarantee.
    # Fallback model only: every call and Ask AI question uses its PORTFOLIO's model (an admin
    # setting, see app.processing). This is used where no portfolio applies.
    gemini_model_primary: str = Field(
        default="gemini-helium", alias="GEMINI_MODEL_PRIMARY"
    )
    # Gemini Files API for judge audio: upload the recording once per job and reference it
    # in every agent call, instead of re-sending inline bytes (which also hit the Developer
    # API's ~20 MB request ceiling on long calls). Falls back to inline bytes per job if an
    # upload fails, so turning this off (or an outage) reverts to the old behavior exactly.
    gemini_use_files_api: bool = Field(default=True, alias="GEMINI_USE_FILES_API")
    # Before a knowledge-base document is saved, show it once to the portfolio's AI model and
    # refuse it if the model cannot read it. Off = file checks only (type, size, damage).
    kb_ai_read_check: bool = Field(default=True, alias="KB_AI_READ_CHECK")
    gemini_file_poll_seconds: float = Field(default=2.0, alias="GEMINI_FILE_POLL_SECONDS")
    gemini_file_timeout_seconds: float = Field(
        default=120.0, alias="GEMINI_FILE_TIMEOUT_SECONDS"
    )

    # Auth
    oidc_issuer: str = Field(default="", alias="OIDC_ISSUER")
    oidc_client_id: str = Field(default="", alias="OIDC_CLIENT_ID")
    oidc_client_secret: str = Field(default="", alias="OIDC_CLIENT_SECRET")
    jwt_secret: str = Field(default="change-me-in-prod", alias="JWT_SECRET")

    # Eval gate (§16.2)
    eval_agreement_threshold: float = Field(default=0.9, alias="EVAL_AGREEMENT_THRESHOLD")
    eval_gold_set_path: str = Field(
        default="backend/eval/gold_set.json", alias="EVAL_GOLD_SET_PATH"
    )

    # Nested config groups
    ratelimit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    worker: WorkerSettings = Field(default_factory=WorkerSettings)
    router: RouterSettings = Field(default_factory=RouterSettings)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
