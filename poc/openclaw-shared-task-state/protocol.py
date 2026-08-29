"""Comment-envelope protocol for OpenClaw ↔ TabTin shared task state.

TabTin has no public API to write arbitrary ProjectTaskEvent types or custom
work_status values. The only member-writable timeline entry is a comment
(POST /api/context/projects/{id}/tasks/{tid}/comments), whose payload.source
is hard-coded to ``human``. Collaboration stages therefore live in the comment
body as JSON.
"""

from __future__ import annotations

import json
from typing import Any

PROTOCOL_ID = "tabtin.openclaw.shared-task.v1"

STAGE_RESEARCH_COMPLETE = "research_complete"
STAGE_PROCESSING = "processing"
STAGE_COMPLETED = "completed"

AGENT_KNOWLEDGE = "knowledge-agent"
AGENT_TASK = "task-agent"


def encode_event(
    *,
    agent_id: str,
    stage: str,
    summary: str,
    artifact: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "protocol": PROTOCOL_ID,
        "agent_id": agent_id,
        "stage": stage,
        "summary": summary,
    }
    if artifact:
        payload["artifact"] = artifact
    if extra:
        payload["extra"] = extra
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def decode_event(content: str) -> dict[str, Any] | None:
    text = (content or "").strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("protocol") != PROTOCOL_ID:
        return None
    if not data.get("agent_id") or not data.get("stage"):
        return None
    return data


def latest_stage(events: list[dict[str, Any]], *, agent_id: str | None = None) -> str | None:
    """Return the latest protocol stage, optionally filtered by agent_id."""
    found: str | None = None
    for event in events:
        if event.get("event_type") != "comment":
            continue
        payload = event.get("payload") or {}
        decoded = decode_event(str(payload.get("content") or ""))
        if decoded is None:
            continue
        if agent_id and decoded.get("agent_id") != agent_id:
            continue
        found = str(decoded["stage"])
    return found


def find_artifact(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    for event in reversed(events):
        if event.get("event_type") != "comment":
            continue
        payload = event.get("payload") or {}
        decoded = decode_event(str(payload.get("content") or ""))
        if decoded and decoded.get("artifact"):
            return {
                "event_id": event.get("id"),
                "actor": event.get("actor"),
                "created_at": event.get("created_at"),
                **decoded,
            }
    return None
