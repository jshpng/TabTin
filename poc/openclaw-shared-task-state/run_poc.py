#!/usr/bin/env python3
"""Run two mock OpenClaw agents against a local fake TabTin, or a live instance."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fake_tabtin_server import start_fake_tabtin
from mock_agent_a import run_agent_a
from mock_agent_b import run_agent_b
from protocol import AGENT_KNOWLEDGE, AGENT_TASK, STAGE_COMPLETED, STAGE_RESEARCH_COMPLETE, latest_stage
from tabtin_client import TabTinClient

USER_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
KEY_A = "ttn_pocA_knowledge-agent-key"
KEY_B = "ttn_pocB_task-agent-key"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"


def run_inprocess() -> dict:
    server, base_url = start_fake_tabtin(
        users=[
            (USER_A, "knowledge-agent-user", KEY_A),
            (USER_B, "task-agent-user", KEY_B),
        ],
        project_id=PROJECT_ID,
    )
    try:
        a = run_agent_a(
            base_url=base_url,
            api_key=KEY_A,
            project_id=PROJECT_ID,
            responsible_user_id=USER_A,
        )
        b = run_agent_b(
            base_url=base_url,
            api_key=KEY_B,
            project_id=PROJECT_ID,
            task_id=a["task_id"],
        )
        snapshot = TabTinClient(base_url=base_url, api_key=KEY_B).get_task(
            PROJECT_ID, a["task_id"]
        )
        return {"agent_a": a, "agent_b": b, "snapshot": snapshot}
    finally:
        server.shutdown()
        server.server_close()


def run_two_processes(base_url: str) -> dict:
    """Prove the agents still work as separate OS processes."""
    server = None
    env_base = base_url
    if not base_url:
        server, env_base = start_fake_tabtin(
            users=[
                (USER_A, "knowledge-agent-user", KEY_A),
                (USER_B, "task-agent-user", KEY_B),
            ],
            project_id=PROJECT_ID,
        )
    try:
        with tempfile.TemporaryDirectory() as tmp:
            task_file = Path(tmp) / "task_id.txt"
            a_cmd = [
                sys.executable,
                str(HERE / "mock_agent_a.py"),
                "--base-url",
                env_base,
                "--api-key",
                KEY_A,
                "--project-id",
                PROJECT_ID,
                "--responsible-user-id",
                USER_A,
            ]
            a_proc = subprocess.run(a_cmd, check=True, capture_output=True, text=True)
            # Agent A prints the task id; recover it via GET list is not implemented
            # on the fake server, so parse stdout.
            line = a_proc.stdout.strip().splitlines()[-1]
            task_id = line.rsplit("task=", 1)[-1].strip()
            task_file.write_text(task_id)
            b_cmd = [
                sys.executable,
                str(HERE / "mock_agent_b.py"),
                "--base-url",
                env_base,
                "--api-key",
                KEY_B,
                "--project-id",
                PROJECT_ID,
                "--task-id",
                task_id,
            ]
            b_proc = subprocess.run(b_cmd, check=True, capture_output=True, text=True)
            snapshot = TabTinClient(base_url=env_base, api_key=KEY_B).get_task(
                PROJECT_ID, task_id
            )
            return {
                "task_id": task_id,
                "stdout_a": a_proc.stdout,
                "stdout_b": b_proc.stdout,
                "snapshot": snapshot,
            }
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


def run_live() -> dict:
    base_url = os.environ["TABTIN_API_BASE"]
    key_a = os.environ["TABTIN_API_KEY_A"]
    key_b = os.environ["TABTIN_API_KEY_B"]
    project_id = os.environ["TABTIN_PROJECT_ID"]
    responsible = os.environ["TABTIN_RESPONSIBLE_USER_ID"]
    a = run_agent_a(
        base_url=base_url,
        api_key=key_a,
        project_id=project_id,
        responsible_user_id=responsible,
    )
    b = run_agent_b(
        base_url=base_url,
        api_key=key_b,
        project_id=project_id,
        task_id=a["task_id"],
        interval=1.0,
        timeout=60.0,
    )
    return {"agent_a": a, "agent_b": b}


def _assert_collaboration(snapshot: dict) -> None:
    events = snapshot.get("events") or []
    assert snapshot.get("work_status") == "todo", snapshot.get("work_status")
    assert latest_stage(events, agent_id=AGENT_KNOWLEDGE) == STAGE_RESEARCH_COMPLETE
    assert latest_stage(events, agent_id=AGENT_TASK) == STAGE_COMPLETED
    actors = {((e.get("actor") or {}).get("id")) for e in events if e.get("event_type") == "comment"}
    assert len(actors) >= 2, f"expected two comment actors, got {actors}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="call a real TabTin API")
    parser.add_argument("--two-processes", action="store_true", help="spawn mock agents as subprocesses")
    args = parser.parse_args()
    if args.live:
        result = run_live()
        _assert_collaboration(result["agent_b"]["task"])
        print(f"live PoC ok task={result['agent_a']['task_id']}")
        return
    if args.two_processes:
        result = run_two_processes("")
        _assert_collaboration(result["snapshot"])
        print(f"two-process PoC ok task={result['task_id']}")
        return
    result = run_inprocess()
    _assert_collaboration(result["snapshot"])
    print(f"in-process PoC ok task={result['agent_a']['task_id']}")


if __name__ == "__main__":
    main()
