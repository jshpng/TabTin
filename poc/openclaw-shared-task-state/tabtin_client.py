"""HTTP client that matches TabTin's real Project Task REST contract.

Paths and envelopes follow:
  apps/tabtin_django/apps/tabtinspace/routers/project.py
  apps/tabtin_django/apps/i18n/response.py
  packages/tabtin-config/src/endpoints.ts
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


class TabTinApiError(RuntimeError):
    def __init__(self, status: int, body: Any, message: str):
        super().__init__(message)
        self.status = status
        self.body = body


class TabTinClient:
    def __init__(self, *, base_url: str, api_key: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = None
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8") if exc.fp else ""
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                body = {"raw": raw}
            message = body.get("message") if isinstance(body, dict) else raw
            raise TabTinApiError(exc.code, body, str(message or exc.reason)) from exc
        body = json.loads(raw) if raw else {}
        if not body.get("success"):
            raise TabTinApiError(status, body, str(body.get("message") or "request failed"))
        return body.get("data") or {}

    def create_task(
        self,
        project_id: str,
        *,
        title: str,
        responsible_user_id: str,
        description: str = "",
        priority: str = "medium",
    ) -> dict[str, Any]:
        data = self._request(
            "POST",
            f"/context/projects/{project_id}/tasks",
            {
                "title": title,
                "description": description,
                "priority": priority,
                "responsible_user_id": responsible_user_id,
            },
        )
        return data["task"]

    def get_task(self, project_id: str, task_id: str) -> dict[str, Any]:
        data = self._request("GET", f"/context/projects/{project_id}/tasks/{task_id}")
        return data["task"]

    def add_comment(self, project_id: str, task_id: str, content: str) -> dict[str, Any]:
        data = self._request(
            "POST",
            f"/context/projects/{project_id}/tasks/{task_id}/comments",
            {"content": content},
        )
        return data["task"]

    def create_context_item(
        self,
        project_id: str,
        *,
        title: str,
        preview: str,
        item_type: str = "team_asset",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/context/projects/{project_id}/context-items",
            {
                "item_type": item_type,
                "title": title,
                "preview": preview,
                "metadata": metadata or {},
            },
        )
