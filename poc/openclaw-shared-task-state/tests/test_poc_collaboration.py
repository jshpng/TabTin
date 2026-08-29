"""Standalone tests for the OpenClaw shared-task PoC (no Django required)."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from fake_tabtin_server import start_fake_tabtin
from mock_agent_a import run_agent_a
from mock_agent_b import run_agent_b
from protocol import (
    AGENT_KNOWLEDGE,
    AGENT_TASK,
    STAGE_COMPLETED,
    STAGE_RESEARCH_COMPLETE,
    decode_event,
    encode_event,
    latest_stage,
)
from tabtin_client import TabTinApiError, TabTinClient

USER_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
OUTSIDER = "cccccccc-cccc-cccc-cccc-cccccccccccc"
KEY_A = "ttn_pocA_knowledge-agent-key"
KEY_B = "ttn_pocB_task-agent-key"
KEY_OUTSIDER = "ttn_pocC_outsider-key"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"


class ProtocolTests(unittest.TestCase):
    def test_roundtrip(self):
        raw = encode_event(
            agent_id=AGENT_KNOWLEDGE,
            stage=STAGE_RESEARCH_COMPLETE,
            summary="done",
            artifact={"title": "t", "kind": "knowledge_note", "body": "b"},
        )
        decoded = decode_event(raw)
        self.assertEqual(decoded["agent_id"], AGENT_KNOWLEDGE)
        self.assertEqual(decoded["stage"], STAGE_RESEARCH_COMPLETE)
        self.assertEqual(decoded["artifact"]["title"], "t")

    def test_ignores_plain_comments(self):
        self.assertIsNone(decode_event("hello"))
        self.assertIsNone(decode_event('{"protocol":"other","agent_id":"x","stage":"y"}'))


class TwoAgentCollaborationTests(unittest.TestCase):
    def setUp(self):
        self.server, self.base_url = start_fake_tabtin(
            users=[
                (USER_A, "knowledge-agent-user", KEY_A),
                (USER_B, "task-agent-user", KEY_B),
                (OUTSIDER, "outsider", KEY_OUTSIDER),
            ],
            project_id=PROJECT_ID,
        )
        # outsider is registered as a user/key but not a project member
        self.server.state.memberships[PROJECT_ID].discard(OUTSIDER)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_two_keys_share_one_task_via_polling(self):
        a = run_agent_a(
            base_url=self.base_url,
            api_key=KEY_A,
            project_id=PROJECT_ID,
            responsible_user_id=USER_A,
        )
        b = run_agent_b(
            base_url=self.base_url,
            api_key=KEY_B,
            project_id=PROJECT_ID,
            task_id=a["task_id"],
        )
        snapshot = TabTinClient(base_url=self.base_url, api_key=KEY_B).get_task(
            PROJECT_ID, a["task_id"]
        )
        self.assertEqual(snapshot["work_status"], "todo")
        self.assertEqual(
            latest_stage(snapshot["events"], agent_id=AGENT_KNOWLEDGE),
            STAGE_RESEARCH_COMPLETE,
        )
        self.assertEqual(
            latest_stage(snapshot["events"], agent_id=AGENT_TASK),
            STAGE_COMPLETED,
        )
        comment_actors = {
            event["actor"]["id"]
            for event in snapshot["events"]
            if event["event_type"] == "comment"
        }
        self.assertEqual(comment_actors, {USER_A, USER_B})
        self.assertEqual(b["artifact"]["title"], "项目恢复能力")

    def test_outsider_cannot_read_task(self):
        a = run_agent_a(
            base_url=self.base_url,
            api_key=KEY_A,
            project_id=PROJECT_ID,
            responsible_user_id=USER_A,
            publish_context_item=False,
        )
        outsider = TabTinClient(base_url=self.base_url, api_key=KEY_OUTSIDER)
        with self.assertRaises(TabTinApiError) as ctx:
            outsider.get_task(PROJECT_ID, a["task_id"])
        self.assertEqual(ctx.exception.status, 403)

    def test_subprocess_agents(self):
        proc = subprocess.run(
            [sys.executable, str(HERE / "run_poc.py"), "--two-processes"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("two-process PoC ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
