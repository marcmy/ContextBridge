"""Offline worker started with the separately installed Antigravity SDK Python."""
from __future__ import annotations

import asyncio
import importlib.metadata
import sys
from pathlib import Path


async def seed(stage: Path, session_id: str, workspace: str, payload: bytes) -> None:
    if importlib.metadata.version("google-antigravity") != "0.1.24":
        raise RuntimeError("Native import requires Antigravity SDK 0.1.24.")
    from google.antigravity import Agent, LocalAgentConfig
    from google.antigravity.connections.local.local_connection import LocalConnectionStrategy

    build_config = LocalConnectionStrategy._build_harness_config

    def with_seed(self):
        config = build_config(self)
        config.cascade_id = session_id
        config.initial_trajectory = payload
        return config

    # This override lives only inside the worker process.
    LocalConnectionStrategy._build_harness_config = with_seed
    config = LocalAgentConfig(
        api_key="offline-contextbridge-placeholder",
        env={"GOOGLE_GEMINI_BASE_URL": "http://127.0.0.1:1"},
        save_dir=str(stage / "store"),
        app_data_dir=str(stage / "data"),
        workspaces=[workspace] if workspace else None,
    )
    async with Agent(config):
        pass


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(seed(Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.stdin.buffer.read()), 25))
