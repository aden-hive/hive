"""A queen resumed onto an existing conversation WITH a prompt acts on it.

``task_create(new_session=true)`` forks a session whose folder already holds
the handoff brief, then starts it with a kickoff prompt. The loop restores
that brief from disk, so the prompt has to reach the restored conversation:
otherwise the cold-resume guard parks the queen as "interrupted" (#7589).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any
from unittest.mock import MagicMock

import pytest

from framework.agents.queen import queen_memory_v2
from framework.host.event_bus import EventBus, EventType
from framework.llm.mock import MockLLMProvider
from framework.loader.tool_registry import ToolRegistry
from framework.server.queen_orchestrator import create_queen
from framework.server.routes_execution import _write_seed_message
from framework.server.session_manager import Session
from framework.storage.conversation_store import FileConversationStore

pytestmark = pytest.mark.asyncio

HANDOFF = "[Session handoff]\nWrite the release note."
KICKOFF = "<hive-internal>\nBegin immediately and work the plan."


class _RecordingLLM(MockLLMProvider):
    """Keeps the messages of every streamed turn."""

    def __init__(self) -> None:
        super().__init__()
        self.turns: list[list[dict[str, Any]]] = []

    async def stream(self, messages: list[dict[str, Any]], *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        self.turns.append([dict(m) for m in messages])
        async for event in super().stream(messages, *args, **kwargs):
            yield event


async def _run_until_parked(monkeypatch, tmp_path, *, initial_prompt: str | None) -> tuple[_RecordingLLM, str | None, list[str]]:
    """Resume a queen on ``tmp_path/queen`` until she waits for input.

    Returns the LLM, the reason she parked for, and the stored messages.
    """
    monkeypatch.setattr(queen_memory_v2, "MEMORIES_DIR", tmp_path / "memories")
    queen_dir = tmp_path / "queen"
    llm = _RecordingLLM()
    session = Session(id="session_forked", event_bus=EventBus(), llm=llm, loaded_at=0.0, queen_name="queen_growth")
    session.queen_resume_from = session.id

    parked = asyncio.Event()
    reasons: list[str | None] = []

    async def _on_state(event: Any) -> None:
        if event.data.get("activity") == "awaiting_user":
            reasons.append(event.data.get("park_reason"))
            parked.set()

    session.event_bus.subscribe([EventType.LOOP_STATE_CHANGED], _on_state)

    task = await create_queen(
        session=session,
        session_manager=MagicMock(),
        worker_identity=None,
        queen_dir=queen_dir,
        queen_profile={"name": "Gina", "title": "Head of Growth", "core_traits": "Direct."},
        initial_prompt=initial_prompt,
        initial_phase="independent",
        tool_registry=ToolRegistry(),
    )
    try:
        await asyncio.wait_for(parked.wait(), timeout=20)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    parts = await FileConversationStore(queen_dir / "conversations").read_parts()
    return llm, reasons[0], [str(p.get("content")) for p in parts]


async def test_forked_session_acts_on_its_kickoff_prompt(monkeypatch, tmp_path) -> None:
    await _write_seed_message(tmp_path / "queen", HANDOFF)

    llm, reason, stored = await _run_until_parked(monkeypatch, tmp_path, initial_prompt=KICKOFF)

    assert reason != "cold_interrupted"
    assert llm.turns, "the forked queen never called the LLM"
    seen = "\n".join(str(m.get("content")) for m in llm.turns[0])
    assert seen.index(HANDOFF) < seen.index(KICKOFF)
    assert sum(KICKOFF in c for c in stored) == 1
    assert not any("session was interrupted" in c for c in stored)


async def test_fork_without_a_handoff_gets_the_kickoff_once(monkeypatch, tmp_path) -> None:
    """No brief means nothing to restore; the prompt opens the conversation."""
    llm, reason, stored = await _run_until_parked(monkeypatch, tmp_path, initial_prompt=KICKOFF)

    assert reason != "cold_interrupted"
    assert llm.turns
    assert sum(KICKOFF in c for c in stored) == 1


async def test_prompt_answers_a_restored_wait(monkeypatch, tmp_path) -> None:
    """A session that was parked for input takes the prompt as that input."""
    await _write_seed_message(tmp_path / "queen", HANDOFF)
    store = FileConversationStore(tmp_path / "queen" / "conversations")
    await store.write_cursor({"next_seq": 1, "iteration": 3, "pending_input": {"reason": "turn_done"}})

    llm, _reason, stored = await _run_until_parked(monkeypatch, tmp_path, initial_prompt=KICKOFF)

    assert llm.turns
    assert sum(KICKOFF in c for c in stored) == 1


async def test_resume_without_a_prompt_still_parks(monkeypatch, tmp_path) -> None:
    """A real cold resume must not carry on by itself."""
    await _write_seed_message(tmp_path / "queen", HANDOFF)

    llm, reason, stored = await _run_until_parked(monkeypatch, tmp_path, initial_prompt=None)

    assert reason == "cold_interrupted"
    assert not llm.turns
    assert any("session was interrupted" in c for c in stored)
