"""PoC verification against the real ProjectTaskService.

Two Project members (standing in for two OpenClaw User API Keys) share one
Task through the only public writable timeline: comments. Custom stages such
as research_complete are encoded in comment JSON because work_status is a
closed enum with no PATCH API.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.tabtinspace.models import (
    Organization,
    OrganizationMember,
    Project,
    ProjectMembership,
    ProjectTask,
    ProjectTaskDeliverable,
    ProjectTaskEvent,
)
from apps.tabtinspace.services.base import ServiceError
from apps.tabtinspace.services.project_task_service import ProjectTaskService

def _poc_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "poc" / "openclaw-shared-task-state"
        if (candidate / "protocol.py").is_file():
            return candidate
    raise RuntimeError("poc/openclaw-shared-task-state not found")


sys.path.insert(0, str(_poc_root()))

from protocol import (  # noqa: E402
    AGENT_KNOWLEDGE,
    AGENT_TASK,
    PROTOCOL_ID,
    STAGE_COMPLETED,
    STAGE_PROCESSING,
    STAGE_RESEARCH_COMPLETE,
    encode_event,
    find_artifact,
    latest_stage,
)

User = get_user_model()


@override_settings(TABTIN_ENABLE_PROJECTS=True)
class OpenClawSharedTaskStatePocTests(TestCase):
    def setUp(self):
        self.knowledge_user = User.objects.create_user(
            username="openclaw-knowledge",
            email="knowledge-agent@example.com",
            password="pass",
        )
        self.task_user = User.objects.create_user(
            username="openclaw-task",
            email="task-agent@example.com",
            password="pass",
        )
        self.organization = Organization.objects.create(
            name="OpenClaw Collaboration Test Org",
            owner=self.knowledge_user,
            is_default=False,
        )
        for user, role in (
            (self.knowledge_user, "owner"),
            (self.task_user, "editor"),
        ):
            OrganizationMember.objects.create(
                organization=self.organization,
                user=user,
                role=role,
            )
        self.project = Project.objects.create(
            organization=self.organization,
            name="OpenClaw Collaboration Test",
        )
        for user, role in (
            (self.knowledge_user, "owner"),
            (self.task_user, "editor"),
        ):
            ProjectMembership.objects.create(
                project=self.project,
                user=user,
                role=role,
                status=ProjectMembership.Status.ACTIVE,
                is_active=True,
            )

    def test_two_users_collaborate_on_one_task_via_comments_and_polling(self):
        knowledge = ProjectTaskService(user=self.knowledge_user)
        created = knowledge.create_task(
            project_id=self.project.id,
            title='研究“项目恢复能力”',
            description="由 knowledge-agent 从模拟群聊沉淀。",
            responsible_user_id=self.knowledge_user.id,
        )
        self.assertEqual(created["work_status"], ProjectTask.WorkStatus.TODO)

        knowledge.add_comment(
            project_id=self.project.id,
            task_id=created["id"],
            content=encode_event(
                agent_id=AGENT_KNOWLEDGE,
                stage=STAGE_RESEARCH_COMPLETE,
                summary="群聊已沉淀为可执行知识。",
                artifact={
                    "title": "项目恢复能力",
                    "kind": "knowledge_note",
                    "body": "恢复演练必须带一条真实任务单。",
                },
            ),
        )

        followup = ProjectTaskService(user=self.task_user)
        polled = followup.get_task(project_id=self.project.id, task_id=created["id"])
        self.assertEqual(
            latest_stage(polled["events"], agent_id=AGENT_KNOWLEDGE),
            STAGE_RESEARCH_COMPLETE,
        )
        artifact = find_artifact(polled["events"])
        self.assertIsNotNone(artifact)
        self.assertEqual(artifact["artifact"]["title"], "项目恢复能力")
        self.assertEqual(artifact["actor"]["id"], str(self.knowledge_user.id))

        followup.add_comment(
            project_id=self.project.id,
            task_id=created["id"],
            content=encode_event(
                agent_id=AGENT_TASK,
                stage=STAGE_PROCESSING,
                summary="已读取 knowledge-agent 的 Artifact。",
            ),
        )
        done = followup.add_comment(
            project_id=self.project.id,
            task_id=created["id"],
            content=encode_event(
                agent_id=AGENT_TASK,
                stage=STAGE_COMPLETED,
                summary="后续动作已记录。",
            ),
        )

        self.assertEqual(done["work_status"], ProjectTask.WorkStatus.TODO)
        self.assertEqual(latest_stage(done["events"], agent_id=AGENT_TASK), STAGE_COMPLETED)
        self.assertFalse(
            ProjectTaskDeliverable.objects.filter(task_id=created["id"]).exists()
        )

        comment_events = list(
            ProjectTaskEvent.objects.filter(
                task_id=created["id"],
                event_type="comment",
            ).order_by("created_at")
        )
        self.assertEqual(len(comment_events), 3)
        self.assertEqual(comment_events[0].actor_id, self.knowledge_user.id)
        self.assertEqual(comment_events[1].actor_id, self.task_user.id)
        first_payload = json.loads(comment_events[0].payload["content"])
        self.assertEqual(first_payload["protocol"], PROTOCOL_ID)
        self.assertEqual(comment_events[0].payload["source"], "human")

    def test_cannot_accept_result_without_tabtin_run(self):
        knowledge = ProjectTaskService(user=self.knowledge_user)
        created = knowledge.create_task(
            project_id=self.project.id,
            title='研究“项目恢复能力”',
            responsible_user_id=self.knowledge_user.id,
        )
        with self.assertRaises(ServiceError) as ctx:
            knowledge.accept_result(
                project_id=self.project.id,
                task_id=created["id"],
                result_summary="external openclaw result",
            )
        self.assertEqual(ctx.exception.code, "TASK_NOT_IN_REVIEW")
