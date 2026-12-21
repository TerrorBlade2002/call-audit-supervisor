"""The AI provider an admin chooses (Gemini API or Vertex AI), and the cache-write rule."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient

from app.config import Settings, settings
from app.costs.usage import record_gemini
from app.judge import provider
from app.judge.gemini import cache_policy, is_vertex_client
from app.judge.provider import DEVELOPER, VERTEX, Provider


def _settings(**env: str) -> Settings:
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


def _key(project: str = "proj-from-key") -> str:
    info = {"type": "service_account", "project_id": project, "client_email": "w@x.iam"}
    return base64.b64encode(json.dumps(info).encode()).decode()


def _fake_client(*, vertex: bool, location: str = "global") -> Any:
    return SimpleNamespace(_api_client=SimpleNamespace(vertexai=vertex, location=location))


# ── settings and choice ─────────────────────────────────────────────────────────────────
def test_the_service_account_key_alone_sets_up_vertex() -> None:
    s = _settings(GEMINI_API_KEY="", GOOGLE_SERVICE_ACCOUNT_JSON=_key())
    assert s.vertex_project == "proj-from-key" and s.vertex_configured and s.gemini_configured
    assert _settings(GOOGLE_SERVICE_ACCOUNT_JSON=_key(), GOOGLE_CLOUD_PROJECT="other"
                     ).vertex_project == "other"
    assert not _settings(GEMINI_API_KEY="", GOOGLE_SERVICE_ACCOUNT_JSON="not a key"
                         ).vertex_configured


def test_a_stored_choice_is_used_only_when_its_service_has_a_key() -> None:
    both = _settings(GEMINI_API_KEY="k", GOOGLE_SERVICE_ACCOUNT_JSON=_key())
    vertex_us = Provider(VERTEX, "us")
    assert provider.effective(both, vertex_us) == vertex_us
    # The key was removed from the server: the work goes on through the Gemini API.
    dev_only = _settings(GEMINI_API_KEY="k", GOOGLE_SERVICE_ACCOUNT_JSON="")
    assert provider.effective(dev_only, vertex_us) == Provider(DEVELOPER)
    vertex_only = _settings(GEMINI_API_KEY="", GOOGLE_SERVICE_ACCOUNT_JSON=_key())
    assert provider.effective(vertex_only, Provider(DEVELOPER)) == Provider(VERTEX, "global")
    assert provider.effective(_settings(GEMINI_API_KEY=""), vertex_us) is None


def test_only_known_choices_are_read_back() -> None:
    assert provider.parse({"backend": "vertex", "location": "US"}) == Provider(VERTEX, "us")
    assert provider.parse({"backend": "developer", "location": "us"}) == Provider(DEVELOPER)
    assert provider.parse({"backend": "vertex", "location": "eu"}) is None, "no Helium there"
    assert provider.parse({"backend": "openai"}) is None and provider.parse(None) is None
    assert provider.env_default(_settings(GEMINI_BACKEND="vertex",
                                          GOOGLE_CLOUD_LOCATION="us")) == Provider(VERTEX, "us")


# ── the cache-write rule and cost labels ────────────────────────────────────────────────
def test_requests_never_write_to_the_cache() -> None:
    # From 12 Jan 2027 a write costs 1.25x the input price and, for QA audits, is only read
    # back when the very same call is audited again (see cache_policy).
    for client in (_fake_client(vertex=False), _fake_client(vertex=True), object()):
        off = cache_policy(client)["http_options"].extra_body
        assert off == {"cacheControl": {"mode": "OFF"}}
    assert is_vertex_client(_fake_client(vertex=True)) and not is_vertex_client(object())


def test_each_request_is_costed_for_the_service_that_answered_it() -> None:
    resp = SimpleNamespace(usage_metadata=SimpleNamespace(
        prompt_token_count=1000, cached_content_token_count=0, candidates_token_count=10,
        thoughts_token_count=0, prompt_tokens_details=[],
    ))
    us = record_gemini(resp, step="quick_audit", model="gemini-helium",
                       client=_fake_client(vertex=True, location="us"))
    world = record_gemini(resp, step="quick_audit", model="gemini-helium",
                          client=_fake_client(vertex=True))
    dev = record_gemini(resp, step="quick_audit", model="gemini-helium",
                        client=_fake_client(vertex=False))
    assert us is not None and world is not None and dev is not None
    assert (us.backend, world.backend, dev.backend) == ("vertex", "vertex", "developer")
    assert us.cost_usd > world.cost_usd == dev.cost_usd, "a region costs 10% more"


# ── the admin page's API ────────────────────────────────────────────────────────────────
async def _admin(client: AsyncClient, *, admin: bool = True) -> dict[str, str]:
    email = "admin@example.com" if admin else "member@example.com"
    resp = await client.post("/auth/dev-login", json={"email": email, "as_admin": admin})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


models_checked: list[str] = []


@pytest.fixture
def both_services(monkeypatch: pytest.MonkeyPatch) -> list[Provider]:
    """Both services 'have keys', and the check request is recorded instead of sent."""
    monkeypatch.setattr(settings, "gemini_api_key", "k")
    monkeypatch.setattr(settings, "google_service_account_json", _key("call-qa-test"))
    checked: list[Provider] = []
    monkeypatch.setattr(provider, "client_for", lambda s, p: p)

    async def _check(client: Any, model: str) -> None:
        if client not in checked:
            checked.append(client)
        models_checked.append(model)

    monkeypatch.setattr(provider, "check", _check)
    return checked


async def test_an_admin_switches_to_vertex_after_it_answers(
    client: AsyncClient, both_services: list[Provider]
) -> None:
    h = await _admin(client)
    state = (await client.get("/admin/ai-provider", headers=h)).json()
    assert state["backend"] == "developer" and not state["chosen_by_admin"]
    assert state["available"] == {"developer": True, "vertex": True}
    assert state["vertex_project"] == "call-qa-test" and state["locations"] == ["global", "us"]

    resp = await client.put("/admin/ai-provider", headers=h,
                            json={"backend": "vertex", "location": "us"})
    assert resp.status_code == 200, resp.text
    assert both_services == [Provider(VERTEX, "us")], "checked before saving"
    assert "gemini-helium" in models_checked, "with the models the processes use"
    state = resp.json()
    assert state["in_use"] == {"backend": "vertex", "location": "us"}
    assert state["chosen_by_admin"] and state["updated_by"] == "admin@example.com"
    # The API's own AI steps (Ask AI, knowledge-base checks) follow at once.
    assert await provider.current_client(settings) == Provider(VERTEX, "us")

    activity = (await client.get("/admin/activity", headers=h)).json()
    assert any("switched the AI provider to Vertex AI (United States)" in str(a)
               for a in activity)


async def test_nothing_is_switched_when_the_service_does_not_answer(
    client: AsyncClient, both_services: list[Provider], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _fails(client: Any, model: str) -> None:
        raise RuntimeError("403 Permission denied on resource project call-qa-test")

    monkeypatch.setattr(provider, "check", _fails)
    h = await _admin(client)
    resp = await client.put("/admin/ai-provider", headers=h, json={"backend": "vertex"})
    assert resp.status_code == 502 and "Permission denied" in resp.json()["detail"]
    assert resp.json()["detail"].startswith("Vertex AI didn't answer with gemini-helium")
    assert (await client.get("/admin/ai-provider", headers=h)).json()["backend"] == "developer"


async def test_vertex_cannot_be_chosen_without_its_key(client: AsyncClient) -> None:
    h = await _admin(client)
    resp = await client.put("/admin/ai-provider", headers=h, json={"backend": "vertex"})
    assert resp.status_code == 409
    assert "GOOGLE_SERVICE_ACCOUNT_JSON" in resp.json()["detail"]


async def test_only_tested_regions_and_only_admins(
    client: AsyncClient, both_services: list[Provider]
) -> None:
    h = await _admin(client)
    bad = await client.put("/admin/ai-provider", headers=h,
                           json={"backend": "vertex", "location": "eu"})
    assert bad.status_code == 422 and both_services == []
    member = await _admin(client, admin=False)
    assert (await client.get("/admin/ai-provider", headers=member)).status_code == 403
    assert (await client.put("/admin/ai-provider", headers=member,
                             json={"backend": "developer"})).status_code == 403


# ── the worker ──────────────────────────────────────────────────────────────────────────
async def test_the_worker_moves_to_the_new_provider_on_its_next_batch(
    client: AsyncClient, both_services: list[Provider], monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from app.worker import main as worker_main

    monkeypatch.setattr(provider, "client_for", lambda s, p: _fake_client(
        vertex=p.backend == VERTEX, location=p.location))
    async with httpx.AsyncClient() as http:
        base = worker_main.build_deps(http)
        deps = worker_main.ProviderDeps(http, base)
        deps._source = provider.ProviderSource(settings, refresh=0)
        first = await deps.current()
        assert first.audio_uploader is not None, "the Gemini API uploads recordings once"

        h = await _admin(client)
        await client.put("/admin/ai-provider", headers=h, json={"backend": "vertex"})
        on_vertex = await deps.current()
        assert on_vertex is not first and on_vertex.audio_uploader is None, "inline on Vertex"
        assert on_vertex.storage is base.storage and on_vertex.limiters is base.limiters
        assert await deps.current() is on_vertex, "built once per provider"
