"""New uploads may only choose Quick QA audit or Raw transcript.

The detailed-report options ("All reports", "Feedback + ideal", "Checklist only") make two or
three AI requests per call. They left the upload screen, but a browser tab opened before that
keeps offering them until it is reloaded, so the API refuses them, before storing anything.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.config import settings


async def _admin(client: AsyncClient) -> dict[str, str]:
    resp = await client.post(
        "/auth/dev-login", json={"email": "admin@example.com", "as_admin": True}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _portfolio_and_agent(client: AsyncClient, headers: dict[str, str]) -> tuple[str, str]:
    pid = (await client.post("/portfolios", json={"name": "P"}, headers=headers)).json()["id"]
    aid = (
        await client.post(f"/portfolios/{pid}/agents", json={"name": "Asha"}, headers=headers)
    ).json()["id"]
    return pid, aid


@pytest.mark.parametrize(
    ("option", "label"),
    [
        ("FULL", "All reports"),
        ("FEEDBACK_IDEAL", "Feedback + ideal"),
        ("CHECKLIST_ONLY", "Checklist only"),
    ],
)
async def test_a_retired_option_is_refused_and_nothing_is_stored(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    option: str,
    label: str,
) -> None:
    monkeypatch.setattr(settings, "r2_endpoint_url", "")
    monkeypatch.setattr(settings, "dev_storage_dir", str(tmp_path))
    headers = await _admin(client)
    pid, aid = await _portfolio_and_agent(client, headers)

    resp = await client.post(
        f"/portfolios/{pid}/agents/{aid}/recordings",
        files=[("files", ("a.mp3", b"audio", "audio/mpeg"))],
        data={"option": option},
        headers=headers,
    )

    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert f"'{label}' is no longer offered" in detail and "Reload this page" in detail
    assert not list(os.walk(tmp_path))[0][1], "nothing is stored for a refused upload"
    calls = await client.get(f"/portfolios/{pid}/agents/{aid}/calls", headers=headers)
    assert calls.json() == []


async def test_registering_stored_recordings_refuses_a_retired_option(
    client: AsyncClient,
) -> None:
    headers = await _admin(client)
    pid, aid = await _portfolio_and_agent(client, headers)

    resp = await client.post(
        f"/portfolios/{pid}/agents/{aid}/calls",
        json={"items": [{"key": f"{pid}/{aid}/a.mp3"}], "option": "FULL"},
        headers=headers,
    )

    assert resp.status_code == 400 and "no longer offered" in resp.json()["detail"]


async def test_no_option_means_quick_qa_audit_never_all_reports(client: AsyncClient) -> None:
    # Before, a registration without an option ran "All reports". Now it is a Quick QA audit,
    # which needs a scorecard switched on, so this process (none switched on) is refused.
    headers = await _admin(client)
    pid, aid = await _portfolio_and_agent(client, headers)

    resp = await client.post(
        f"/portfolios/{pid}/agents/{aid}/calls",
        json={"items": [{"key": f"{pid}/{aid}/a.mp3"}]},
        headers=headers,
    )

    assert resp.status_code == 400 and "No QA scorecard" in resp.json()["detail"]


async def test_an_unknown_option_is_rejected(client: AsyncClient) -> None:
    headers = await _admin(client)
    pid, aid = await _portfolio_and_agent(client, headers)

    resp = await client.post(
        f"/portfolios/{pid}/agents/{aid}/calls",
        json={"items": [{"key": f"{pid}/{aid}/a.mp3"}], "option": "EVERYTHING"},
        headers=headers,
    )

    assert resp.status_code == 422
