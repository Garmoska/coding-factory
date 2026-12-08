"""Run the Phase 4 LLM capability probe against the configured endpoint.

This sends fixed probe prompts and no repository/user data. The API key is read
from the configured environment/``.env`` and is never printed. Run from
``backend``:

    uv run python scripts/llm_capability_probe.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

import httpx

from code_factory.core.config import load_settings
from code_factory.integrations.llm.capability import LlmCapabilityChecker
from code_factory.integrations.llm.openai_compatible import OpenAICompatibleProvider
from code_factory.tools.probes import probe_tools
from code_factory.tools.registry import ToolRegistry


async def main() -> int:
    settings = load_settings()
    registry = ToolRegistry(workspace_root=Path(tempfile.mkdtemp(prefix="cf-probe-")))
    for probe in probe_tools():
        registry.register(probe, probe=True)

    async with httpx.AsyncClient(
        timeout=settings.llm_timeout_seconds,
        verify=settings.llm_tls_verify,
    ) as client:
        provider = OpenAICompatibleProvider(settings, http_client=client)
        report = await LlmCapabilityChecker(settings, registry).check(provider)

    evidence = {
        "endpoint": settings.llm_chat_url,
        "model": settings.llm_model,
        "capability": report.to_dict(),
    }
    print(json.dumps(evidence, indent=2, sort_keys=True))
    return 0 if report.status == "ok" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
