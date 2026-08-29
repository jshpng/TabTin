"""In-process HTTP stub that mirrors TabTin Project Task endpoints used by the PoC.

This is not TabTin. It exists so two mock OpenClaw processes can prove the
HTTP collaboration contract without booting Django. Response envelopes and
paths match routers/project.py.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _envelope(data: Any, *, message: str = "ok", status: int = 200) -> tuple[int, dict[str, Any]]:
    return status, {"success": True, "code": "SUCCESS", "message": message, "data": data}


def _error(code: str, message: str, status: int) -> tuple[int, dict[str, Any]]:
    return status, {"success": False, "code": code, "message": message, "data": None}


class FakeTabTinState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.users: dict[str, dict[str, str]] = {}
        self.keys: dict[str, str] = {}
        self.projects: dict[str, dict[str, Any]] = {}
        self.memberships: dict[str, set[str]] = {}
        self.tasks: dict[str, dict[str, Any]] = {}

    def add_user(self, user_id: str, name: str, api_key: str) -> None:
        self.users[user_id] = {"id": user_id, "name": name}
        self.keys[api_key] = user_id

    def add_project(self, project_id: str, name: str, member_ids: list[str]) -> None:
        self.projects[project_id] = {"id": project_id, "name": name}
        self.memberships[project_id] = set(member_ids)

    def authenticate(self, header: str) -> dict[str, str] | None:
        if not header.startswith("Bearer "):
            return None
        token = header[7:].strip()
        user_id = self.keys.get(token)
        if not user_id:
            return None
        return self.users[user_id]


class FakeTabTinHandler(BaseHTTPRequestHandler):
    server: "FakeTabTinServer"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        return

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def _write(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _dispatch(self, method: str) -> None:
        state = self.server.state
        user = state.authenticate(self.headers.get("Authorization") or "")
        if user is None:
            self._write(*_error("UNAUTHENTICATED", "invalid api key", 401))
            return
        path = urlparse(self.path).path
        parts = [p for p in path.split("/") if p]
        # /api is optional; client uses base_url ending with /api
        if parts[:1] == ["api"]:
            parts = parts[1:]
        try:
            status, body = self._handle(method, parts, user, state)
        except KeyError as exc:
            status, body = _error("NOT_FOUND", f"missing {exc}", 404)
        self._write(status, body)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def _handle(
        self,
        method: str,
        parts: list[str],
        user: dict[str, str],
        state: FakeTabTinState,
    ) -> tuple[int, dict[str, Any]]:
        # context/projects/{pid}/tasks
        # context/projects/{pid}/tasks/{tid}
        # context/projects/{pid}/tasks/{tid}/comments
        # context/projects/{pid}/context-items
        if parts[:1] != ["context"] or len(parts) < 4 or parts[1] != "projects":
            return _error("NOT_FOUND", "unknown path", 404)
        project_id = parts[2]
        with state.lock:
            if project_id not in state.projects:
                return _error("PROJECT_NOT_FOUND", "Project 不存在", 404)
            if user["id"] not in state.memberships[project_id]:
                return _error("PERMISSION_DENIED", "只有 Project 成员可以查看任务", 403)

            if parts[3] == "context-items" and method == "POST":
                payload = self._read_json()
                item = {
                    "id": str(uuid.uuid4()),
                    "title": payload.get("title") or "",
                    "preview": payload.get("preview") or "",
                    "item_type": payload.get("item_type") or "team_asset",
                    "metadata": payload.get("metadata") or {},
                    "created_by": user,
                }
                return _envelope(item, message="created", status=201)

            if parts[3] != "tasks":
                return _error("NOT_FOUND", "unknown path", 404)

            if method == "POST" and len(parts) == 4:
                payload = self._read_json()
                title = str(payload.get("title") or "").strip()
                if not title:
                    return _error("TASK_TITLE_REQUIRED", "任务标题不能为空", 400)
                responsible = state.users.get(str(payload.get("responsible_user_id") or ""))
                if responsible is None:
                    return _error("MEMBER_NOT_FOUND", "责任人必须是 Project 成员", 400)
                if responsible["id"] not in state.memberships[project_id]:
                    return _error("MEMBER_NOT_FOUND", "责任人必须是 Project 成员", 400)
                task_id = str(uuid.uuid4())
                task = {
                    "id": task_id,
                    "project_id": project_id,
                    "title": title,
                    "description": str(payload.get("description") or ""),
                    "priority": payload.get("priority") or "medium",
                    "created_by": dict(user),
                    "responsible_user": dict(responsible),
                    "assignment_status": "accepted" if responsible["id"] == user["id"] else "pending",
                    "work_status": "todo",
                    "selected_agent": None,
                    "version": 1,
                    "created_at": _now(),
                    "updated_at": _now(),
                    "deliverables": [],
                    "events": [
                        {
                            "id": str(uuid.uuid4()),
                            "event_type": "created",
                            "actor": dict(user),
                            "payload": {"title": title},
                            "created_at": _now(),
                        }
                    ],
                }
                state.tasks[task_id] = task
                return _envelope({"task": _public_task(task)}, status=201)

            if len(parts) < 5:
                return _error("NOT_FOUND", "unknown path", 404)
            task_id = parts[4]
            task = state.tasks.get(task_id)
            if task is None or task["project_id"] != project_id:
                return _error("TASK_NOT_FOUND", "任务不存在", 404)

            if method == "GET" and len(parts) == 5:
                return _envelope({"task": _public_task(task)})

            if method == "POST" and parts[-1] == "comments":
                payload = self._read_json()
                content = str(payload.get("content") or "").strip()
                if not content:
                    return _error("TASK_COMMENT_REQUIRED", "评论不能为空", 400)
                if len(content) > 4000:
                    return _error("TASK_COMMENT_TOO_LONG", "评论最多 4000 个字符", 400)
                event = {
                    "id": str(uuid.uuid4()),
                    "event_type": "comment",
                    "actor": dict(user),
                    "payload": {
                        "content": content,
                        "content_format": "plain_text",
                        "visibility": "project",
                        "source": "human",
                    },
                    "created_at": _now(),
                }
                task["events"].append(event)
                task["version"] += 1
                task["updated_at"] = _now()
                return _envelope({"task": _public_task(task)}, message="评论已发布")

        return _error("NOT_FOUND", "unknown path", 404)


def _public_task(task: dict[str, Any]) -> dict[str, Any]:
    return dict(task)


class FakeTabTinServer(ThreadingHTTPServer):
    def __init__(self, host: str, port: int, state: FakeTabTinState):
        super().__init__((host, port), FakeTabTinHandler)
        self.state = state


def start_fake_tabtin(
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    users: list[tuple[str, str, str]] | None = None,
    project_id: str = "11111111-1111-1111-1111-111111111111",
    project_name: str = "OpenClaw Collaboration Test",
) -> tuple[FakeTabTinServer, str]:
    state = FakeTabTinState()
    member_ids: list[str] = []
    for user_id, name, api_key in users or []:
        state.add_user(user_id, name, api_key)
        member_ids.append(user_id)
    state.add_project(project_id, project_name, member_ids)
    server = FakeTabTinServer(host, port, state)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    bound_host, bound_port = server.server_address[:2]
    base_url = f"http://{bound_host}:{bound_port}/api"
    return server, base_url
