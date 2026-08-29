"""Mock OpenClaw knowledge agent (Server A).

Reads simulated group-chat text, then writes a comment event + optional
project ContextItem onto a shared TabTin ProjectTask.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from protocol import AGENT_KNOWLEDGE, STAGE_RESEARCH_COMPLETE, encode_event
from tabtin_client import TabTinClient

SAMPLE_CHAT = """
Alice: 我们这次要验证项目恢复能力，不能只看备份文件在不在。
Bob: 对，得区分“数据能还原”和“业务能继续跑”。上次恢复后任务状态全丢了。
Alice: 经验是：恢复演练必须带一条真实任务单，看催办链路还通不通。
""".strip()


def extract_knowledge(chat: str) -> dict[str, str]:
    if "项目恢复能力" not in chat:
        raise SystemExit("no knowledge found in simulated chat")
    return {
        "title": "项目恢复能力",
        "kind": "knowledge_note",
        "body": (
            "恢复能力不能只验证备份存在，还要验证任务状态与催办链路在恢复后仍可继续。"
            "建议用一条真实任务单做演练。"
        ),
        "source": "simulated-group-chat",
    }


def run_agent_a(
    *,
    base_url: str,
    api_key: str,
    project_id: str,
    responsible_user_id: str,
    title: str = '研究“项目恢复能力”',
    create_task: bool = True,
    task_id: str | None = None,
    publish_context_item: bool = True,
    chat: str = SAMPLE_CHAT,
) -> dict:
    client = TabTinClient(base_url=base_url, api_key=api_key)
    knowledge = extract_knowledge(chat)

    if create_task or not task_id:
        task = client.create_task(
            project_id,
            title=title,
            description="由 knowledge-agent 从模拟群聊沉淀的研究任务。",
            responsible_user_id=responsible_user_id,
        )
        task_id = task["id"]
    else:
        task = client.get_task(project_id, task_id)

    context_item = None
    if publish_context_item:
        try:
            context_item = client.create_context_item(
                project_id,
                title=knowledge["title"],
                preview=knowledge["body"][:2000],
                metadata={
                    "asset_kind": "openclaw_knowledge",
                    "source": "mock-agent-a",
                    "task_id": task_id,
                },
            )
        except Exception as exc:  # noqa: BLE001 — live TabTin may deny editor
            context_item = {"skipped": True, "reason": str(exc)}

    artifact = dict(knowledge)
    if isinstance(context_item, dict) and context_item.get("id"):
        artifact["context_item_id"] = context_item["id"]

    content = encode_event(
        agent_id=AGENT_KNOWLEDGE,
        stage=STAGE_RESEARCH_COMPLETE,
        summary="群聊已沉淀为可执行知识，等待催办 Agent 继续处理。",
        artifact=artifact,
    )
    task = client.add_comment(project_id, task_id, content)
    return {
        "task_id": task_id,
        "work_status": task.get("work_status"),
        "stage": STAGE_RESEARCH_COMPLETE,
        "context_item": context_item,
        "task": task,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock OpenClaw knowledge-agent")
    parser.add_argument("--base-url", default=os.environ.get("TABTIN_API_BASE", ""))
    parser.add_argument("--api-key", default=os.environ.get("TABTIN_API_KEY_A", ""))
    parser.add_argument("--project-id", default=os.environ.get("TABTIN_PROJECT_ID", ""))
    parser.add_argument(
        "--responsible-user-id",
        default=os.environ.get("TABTIN_RESPONSIBLE_USER_ID", ""),
    )
    parser.add_argument("--task-id", default=os.environ.get("TABTIN_TASK_ID", ""))
    args = parser.parse_args()
    if not all([args.base_url, args.api_key, args.project_id, args.responsible_user_id]):
        raise SystemExit("missing --base-url / --api-key / --project-id / --responsible-user-id")
    result = run_agent_a(
        base_url=args.base_url,
        api_key=args.api_key,
        project_id=args.project_id,
        responsible_user_id=args.responsible_user_id,
        task_id=args.task_id or None,
        create_task=not args.task_id,
    )
    print(f"mock-agent-a wrote stage={result['stage']} task={result['task_id']}")


if __name__ == "__main__":
    main()
