"""Contract test for the read-only agent prompt listing endpoint."""

from __future__ import annotations

import httpx
import pytest

from vouch.api import server


async def fetch_prompts() -> list[dict]:  # ty: ignore[missing-type-argument]
    """Run fetch prompts."""
    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/v1/dev/agents/prompts")
        assert response.status_code == 200
        return response.json()  # noqa: SCT103


@pytest.mark.asyncio
async def test_lists_every_agent_prompt() -> None:
    """Run test lists every agent prompt."""
    prompts = await fetch_prompts()
    roles = {prompt["role"] for prompt in prompts}

    assert {"orchestrator", "verifier", "synthesis", "web_agent", "apk_agent"} <= roles
    assert len(prompts) == len(roles)


@pytest.mark.asyncio
async def test_prompt_entries_carry_role_name_version_and_content() -> None:
    """Run test prompt entries carry role name version and content."""
    prompts = await fetch_prompts()

    assert prompts, "expected at least one prompt"

    for prompt in prompts:
        assert set(prompt) == {"role", "display_name", "version", "content"}
        assert prompt["display_name"]
        assert prompt["version"]
        assert isinstance(prompt["content"], str)
        assert prompt["content"].strip()


@pytest.mark.asyncio
async def test_display_names_read_as_titles() -> None:
    """Run test display names read as titles."""
    prompts = {prompt["role"]: prompt["display_name"] for prompt in await fetch_prompts()}

    assert prompts["orchestrator"] == "Orchestrator"
    assert prompts["web_agent"] == "Web agent"
    assert prompts["apk_agent"] == "APK agent"
