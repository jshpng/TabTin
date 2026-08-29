"""Mock OpenClaw task-follow-up agent (Server B).

Polls the shared TabTin Task until knowledge-agent publishes
research_complete, then writes processing → completed comment events.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from protocol import (
    AGENT_KNOWLEDGE,
    AGENT_TASK,
    STAGE_COMPLETED,
    STAGE_PROCESSING,
    STAGE_RESEARCH_COMPLETE,
    encode_event,
    find_artifact,
    latest_stage,
)
from tabtin_client import TabTinClient


def wait_for_research(
    client: TabTinClient,
    project_id: str,
    task_id: str,
    *,
    interval: float,
    timeout: float,
) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        task = client.get_task(project_id, task_id)
        last = task
        if latest_stage(task.get("events") or [], agent_id=AGENT_KNOWLEDGE) == STAGE_RESEARCH_COMPLETE:
            return task
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {STAGE_RESEARCH_COMPLETE}; last={last}")


def run_agent_b(
    *,
    base_url: str,
    api_key: str,
    project_id: str,
    task_id: str,
    interval: float = 0.2,
    timeout: float = 15.0,
) -> dict:
    client = TabTinClient(base_url=base_url, api_key=api_key)
    task = wait_for_research(client, project_id, task_id, interval=interval, timeout=timeout)
    artifact_event = find_artifact(task.get("events") or [])
    if artifact_event is None:
        raise RuntimeError("research_complete event had no artifact")

    processing = encode_event(
        agent_id=AGENT_TASK,
        stage=STAGE_PROCESSING,
        summary="已读取 knowledge-agent 的沉淀，开始催办/后续处理。",
        extra={
            "source_event_id": artifact_event.get("event_id"),
            "knowledge_title": (artifact_event.get("artifact") or {}).get("title"),
        },
    )
    client.add_comment(project_id, task_id, processing)

    completed = encode_event(
        agent_id=AGENT_TASK,
        stage=STAGE_COMPLETED,
        summary="后续动作已记录。原生 work_status 仍为 todo，因为外部 Agent 不能走 TabTin accept_result。",
        extra={"native_work_status_unchanged": True},
    )
    task = client.add_comment(project_id, task_id, completed)
    return {
        "task_id": task_id,
        "work_status": task.get("work_status"),
        "stage": latest_stage(task.get("events") or [], agent_id=AGENT_TASK),
        "artifact": artifact_event.get("artifact"),
        "task": task,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock OpenClaw task-agent")
    parser.add_argument("--base-url", default=os.environ.get("TABTIN_API_BASE", ""))
    parser.add_argument("--api-key", default=os.environ.get("TABTIN_API_KEY_B", ""))
    parser.add_argument("--project-id", default=os.environ.get("TABTIN_PROJECT_ID", ""))
    parser.add_argument("--task-id", default=os.environ.get("TABTIN_TASK_ID", ""))
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()
    if not all([args.base_url, args.api_key, args.project_id, args.task_id]):
        raise SystemExit("missing --base-url / --api-key / --project-id / --task-id")
    result = run_agent_b(
        base_url=args.base_url,
        api_key=args.api_key,
        project_id=args.project_id,
        task_id=args.task_id,
        interval=args.interval,
        timeout=args.timeout,
    )
    print(f"mock-agent-b wrote stage={result['stage']} task={result['task_id']}")


if __name__ == "__main__":
    main()
