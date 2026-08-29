# TabTin × OpenClaw：Shared Task State 源码调查与最小 PoC

本文只依据仓库源码，不依据 README 推测。调查范围是 TabTin 公开仓当前 `main` 快照。

结论先行：

1. **两个外部进程可以通过 TabTin HTTP API 共同读写同一个 `ProjectTask`。** 路由已公开，不依赖 Electron UI。
2. **不能把 `research_complete` 写成 `ProjectTask.work_status`。** 工作状态是固定枚举，且没有通用 PATCH。
3. **外部 Agent 可写的协作入口是评论事件，不是 TaskEvent 任意类型、也不是 Agent Runtime Event。**
4. **Task 状态变化没有出站 Webhook。** 第一版 PoC 应使用轮询 `GET Task`。
5. **机器身份是 User API Key（`ttn_`），不是 Agent / Service Account。** 两个 OpenClaw 应使用两个 User + 两把 Key，并都加入同一 Project。

配套代码：本目录。后端真源验证：`apps/tabtin_django/apps/tabtinspace/tests/test_openclaw_shared_task_state_poc.py`。

---

## 1. Project / Task 数据模型

### 1.1 关系

宿主在 `apps/tabtin_django/apps/tabtinspace/models.py`。

| 模型 | 表 | 关键关系 |
| --- | --- | --- |
| `Project` | `tabtinspace_project` | `organization` → `Organization` |
| `ProjectMembership` | `tabtinspace_project_membership` | `(project, user)` 唯一；角色 owner/admin/editor/viewer/participant |
| `ProjectMemberWorkspace` | `tabtinspace_project_member_workspace` | `(project, user)` → 成员私有 `Workspace` |
| `ProjectTask` | `tabtinspace_project_task` | `project`、`created_by` User、`responsible_user` User、可选 `selected_agent` → `agent.Agent` |
| `ProjectTaskEvent` | `tabtinspace_project_task_event` | `task`、可选 `actor` User |
| `ProjectTaskRun` | `tabtinspace_project_task_run` | `task` + 不可变快照：`responsible_user`、`agent`、`workspace`、`device`、可选 `chat_session` |
| `ProjectTaskDeliverable` | `tabtinspace_project_task_deliverable` | `task` + **必填** `task_run` + `context_item`（OneToOne）+ `published_by` User |

`Agent` 定义在 `apps/tabtin_django/apps/agent/models.py`：`organization` + `owner_user`。它是 TabTin 内部 AI 身份，不是 OpenClaw 进程身份。

`Workspace` 是个人执行现场（设备 + 工作目录）。Project 不持有共享执行目录；执行落到责任人自己的 `ProjectMemberWorkspace`。

### 1.2 `ProjectTask` 实际生命周期

源码枚举（`ProjectTask.AssignmentStatus` / `ProjectTask.WorkStatus`，`models.py` 1431–1442 行）：

**指派状态**

- `pending` 待确认
- `accepted` 已接受
- `rejected` 已拒绝

**工作状态**

- `todo` 待执行（创建默认值）
- `in_progress` 执行中
- `in_review` 待验收（存量兼容；新路径不再作为主门禁）
- `blocked` 受阻
- `done` 已完成
- `cancelled` 已取消

**源码支持的真实流转**（全部是命令副作用，不是自由写 status）：

```
create_task
  → work_status=todo
  → assignment_status=accepted（自指派）或 pending（指派他人）

respond_assignment
  → accepted | rejected
  → 不改 work_status

configure_execution
  → 绑定 selected_agent + ProjectMemberWorkspace
  → 不改 work_status

prepare_run
  → 创建 ProjectTaskRun(status=preparing)
  → 不改 work_status

start_run
  → Run pending，随后 Celery 执行
  → work_status=in_progress
  → 需要：已接受 + 已配置 Agent/Workspace + Device 在线

run 成功 (_finish_run)
  → Run completed
  → work_status=in_progress（保持，等责任人验收）

run 失败
  → Run failed
  → work_status=blocked

accept_result
  → 必须已有 COMPLETED Run，且无活跃 Run
  → 创建 ContextItem + ProjectTaskDeliverable
  → work_status=done

cancel_task
  → 取消活跃 Run
  → work_status=cancelled
```

对应函数：

- `ProjectTaskService.create_task` / `respond_assignment` / `configure_execution` / `prepare_run` / `start_run` / `accept_result` / `cancel_task`  
  `apps/tabtin_django/apps/tabtinspace/services/project_task_service.py`
- `_finish_run`  
  `apps/tabtin_django/apps/tabtinspace/services/project_task_runtime.py` 约 696 行：成功保持 `in_progress`，失败设 `blocked`

**不存在的状态：** `research_complete`、`processing`、`assigned`、`accepted`（作为 work_status）、自由字符串。

**不存在的 API：** `PATCH /tasks/{id}`、`PUT work_status`、通用“修改 Task 字段”。

前端类型与后端一致：`apps/tabtin-electron/src/renderer/src/types/project.ts` 中 `ProjectTaskWorkStatus`。

---

## 2. Task API 全表

路由挂载：

- `apps/tabtin_django/tabtin/urls.py`：`_safe_add_router("/context", tabtinspace_router)`
- Ninja 前缀 `/api` → 完整前缀 **`/api/context`**
- `apps/tabtin_django/apps/tabtinspace/routers/__init__.py` 聚合 `project.py`
- 全部 `auth=jwt_auth`（`JWTAuth`，同时接受 JWT 与 `ttn_` API Key）
- 功能开关：`TABTIN_ENABLE_PROJECTS`（`tabtin/settings.py`）。DEBUG/测试默认开，托管环境需显式 `true`

信封：`{"success": true, "code": "SUCCESS", "message": "...", "data": ...}`（`apps/i18n/response.py`）。

| 动作 | Method | 路径 | 请求 | 返回 data | 权限 | 可被外部 HTTP 调用 |
| --- | --- | --- | --- | --- | --- | --- |
| 列出 Project | GET | `/api/context/projects?organization_id=` | query | `{projects,total}` | 组织成员 | 是 |
| 创建 Project | POST | `/api/context/projects/create-with-workspace` | `{organization_id,name,description,device_id,working_dir,working_dir_type}` | `{project,workspace}` | 组织成员；**必须带 Device** | 是，但依赖 TabTin Device |
| 读取 Project | GET | `/api/context/projects/{id}` | — | project | Project 成员 | 是 |
| 列出 Task | GET | `/api/context/projects/{id}/tasks` | — | `{tasks,total}` | Project 成员 | 是 |
| Inbox | GET | `/api/context/projects/{id}/tasks/inbox` | — | `{tasks,total}` | 当前用户待确认任务 | 是 |
| 按 Agent 聚合 | GET | `/api/context/organizations/{org}/agents/{agent}/tasks` | `limit,cursor` | 分页 tasks | 调用者可见的 Project | 是；Agent 是 TabTin Agent |
| 创建 Task | POST | `/api/context/projects/{id}/tasks` | `{title,description,priority,responsible_user_id}` | `{task}` 201 | Project 成员 | 是 |
| 批量创建 | POST | `/api/context/projects/{id}/tasks/batch` | `{tasks:[...]}` 最多 20 | `{tasks,total}` | 同上 | 是 |
| 读取 Task | GET | `/api/context/projects/{id}/tasks/{tid}` | — | `{task}` **含 events** | Project 成员 | 是 |
| 当前工作面 | GET | `/api/context/projects/tasks/current` | Header `X-Tabtin-Session-Id` | workbench | 责任人 + 执行会话 | 是，但绑定 TabTin ChatSession |
| 空白资源 | POST | `/api/context/projects/tasks/current/resources` | `{resource_type,title}` + Session header | `{resource}` | 同上 | 是，仅 TabTin Run 会话 |
| 评论增量 | GET | `/api/context/projects/{id}/tasks/{tid}/feedback` | `cursor,limit` | 评论事件 | Project 成员 | 是 |
| 工作面 | GET | `/api/context/projects/{id}/tasks/{tid}/workbench` | — | 脱敏 workbench | 责任人侧重 | 是 |
| 响应指派 | POST | `.../assignment-response` | `{accept:bool}` | `{task}` | **仅责任人** | 是 |
| 配置执行 | PUT | `.../execution` | `{agent_id,workspace_id}` | `{task}` | **仅责任人**；Agent 必须是自己拥有的 TabTin Agent | 是 |
| 添加评论 | POST | `.../comments` | `{content}` ≤4000 | `{task}` 含 events | Project 成员 | 是 |
| 准备 Run | POST | `.../runs/prepare` | — | `{task,run}` | 责任人 + Device 在线 | 是，启动 TabTin Agent |
| 开始 Run | POST | `.../runs` | `{message,attachments}` | `{task,run}` | 同上 | 是，enqueue Celery |
| 取消 Task | POST | `.../cancel` | — | `{task}` | 责任人 | 是 |
| 验收完成 | POST | `.../acceptance` | `{result_summary,deliverable_title,result_item_ids}` | `{task}` | 责任人 + 已有 COMPLETED Run | 是 |
| 结果可见性 | POST | `.../result-visibility` | `{result_visibility}` | `{task}` | 责任人 | 是 |
| 创建资产 | POST | `/api/context/projects/{id}/context-items` | `{item_type,title,preview,resource_id,metadata}` | ContextItem 201 | **editor 及以上** | 是 |

前端契约：`packages/tabtin-config/src/endpoints.ts` `API_ENDPOINTS.PROJECT.*`。其中 `UPDATE`/`DELETE`/`CREATE`（无 workspace）在 `endpoints.ts` 有字面量，**`routers/project.py` 没有对应 handler**。不要假设前端常量等于后端存在。

**没有这些 API：**

- 通用修改 Task（标题/描述/状态）
- 直接 POST `ProjectTaskEvent`（除 comment 外）
- 为外部 OpenClaw 创建 `ProjectTaskRun`
- 不经 TabTin Run 创建 `ProjectTaskDeliverable`
- Task 变更出站 Webhook

调用链：

```
Frontend UI (ProjectTasksPane / ProjectApiService)
    ↓ HTTP Bearer JWT 或 ttn_ API Key
Ninja Router  apps/tabtinspace/routers/project.py
    ↓
ProjectTaskService  apps/tabtinspace/services/project_task_service.py
    ↓
Django ORM  Project / ProjectTask / ProjectTaskEvent / ProjectTaskRun / ProjectTaskDeliverable
    ↓ PostgreSQL
```

Agent 工具链（TabTin 自己的 Agent，不是 OpenClaw）：`packages/agent-runtime/src/tools/project-task-tools.ts` 只暴露 `project_members_list`、`project_tasks_list`、`project_tasks_create`。TabTin Agent **不能** 代责任人接单、开跑、验收。

---

## 3. “点点点”能否 API 化

UI 源：`apps/tabtin-electron/src/renderer/src/components/layout/project/ProjectTasksPane.tsx`  
HTTP 客户端：`apps/tabtin-electron/src/renderer/src/services/projectApi.ts`

| UI Action | Frontend Handler | API | Backend | Model | 结论 |
| --- | --- | --- | --- | --- | --- |
| 创建 Project | `ProjectApiService.createWithWorkspace` | POST `.../create-with-workspace` | `create_project_with_workspace` → `ProjectService.create_project_with_my_workspace` | `Project` + `Workspace` + `Device` | **可 API 化，但必须有 TabTin Device** |
| 创建 Task | `handleCreate` → `createTask` | POST `.../tasks` | `create_project_task` → `create_task` | `ProjectTask` + Event `created` | **可外部调用** |
| 修改 Task 字段 | 无 | 无 | 无 | — | **没有公开 API** |
| 修改 Task 状态 | 无独立控件写 status | 无 PATCH | 仅 `start_run`/`_finish_run`/`accept_result`/`cancel_task` 副作用 | `work_status` | **不能写成 `research_complete`** |
| 指派 User | 创建时 `responsible_user_id`；之后无转派 API | POST create | `create_task` | `responsible_user` | **创建时可指派；创建后无改派 API** |
| 指派 Agent | `configureTaskExecution` | PUT `.../execution` | `configure_execution` | `selected_agent` | **只能绑当前责任人拥有的 TabTin Agent，不能绑 OpenClaw** |
| 添加评论/事件 | `addTaskComment` | POST `.../comments` | `add_comment` → `_event(..., 'comment')` | `ProjectTaskEvent` | **可外部调用；event_type 固定为 `comment`，source 固定 `human`** |
| 上传/创建 Artifact | 验收或空白资源 | POST `.../acceptance` 或 Session `.../resources` 或 POST `context-items` | `accept_result` / `create_blank_task_resource` / `ContextItemService.create_item` | Deliverable 或 ContextItem | **Deliverable 不能独立创建；ContextItem 可作为项目资产** |
| 完成 Task | `acceptTaskResult` | POST `.../acceptance` | `accept_result` | `work_status=done` + Deliverable | **要求 TabTin Agent Run 已 COMPLETED** |

以上都不是“前端内部私有调用”。它们是同一套 HTTP API。缺口是：**没有通用状态机 API，没有外部 Run/Deliverable API。**

---

## 4. TaskEvent / TaskRun / Deliverable

### 4.1 `ProjectTaskEvent`

- 谁产生：几乎全是 `ProjectTaskService._event()` 或 runtime `_finish_run` 直接 `objects.create`。
- 人还是 Agent：`actor` FK 只指向 **User**。没有 `actor_agent`。Agent 操作仍记为责任人 User。
- 时间戳：`created_at`（`auto_now_add`）。
- 能否记录状态变化：能，但是 **服务内部** 写入固定 `event_type`，外部不能自选类型。
- 外部 Agent：唯一公开写入点是 `add_comment`。payload 固定：

```python
{
  'content': clean_content,
  'content_format': 'plain_text',
  'visibility': 'project',
  'source': 'human',  # 写死，即使调用者是 API Key
}
```

已出现的 `event_type`（源码字符串）：

`created`、`assignment_accepted`、`assignment_rejected`、`execution_configured`、`run_prepared`、`run_started`、`run_completed`、`run_failed`、`run_results_refreshed`、`comment`、`result_visibility_changed`、`task_cancelled`、`result_accepted`

GET Task 默认 `include_events=True`（`get_task`）。非责任人会从 payload 去掉 `chat_session_id`，评论正文仍可见。

### 4.2 `ProjectTaskRun`

一次 Run = **TabTin 自己的 Agent 在责任人 Workspace/Device 上的一次执行尝试**。

- 与具体 Agent 绑定：创建后不可改（`agent` FK PROTECT + `binding_snapshot`）。
- 开始/结束：`started_at` / `ended_at`。
- 成功/失败：`preparing|pending|running|completed|failed|cancelled`。
- 同一 Task 同时只能有一个活跃 Run（partial unique constraint）。
- **不能容纳外部 OpenClaw Run**：必须 TabTin `Agent` + 在线 `Device` + `ChatSession`，并由 `execute_project_task_run.delay` 派发。

### 4.3 `ProjectTaskDeliverable`

- 只在 `accept_result` 创建。
- 必须挂已完成的 `ProjectTaskRun`。
- 内容落到 `ContextItem`（`item_type='team_asset'`，metadata `asset_kind=task_deliverable`）。
- 权限：发布后是 Project 资产；验收前 `result_items` 对未完成任务的成员默认可读（`serialize_task`）。
- 外部 URL：没有独立 URL 字段。可用 ContextItem `metadata` / `resource_id` / `preview`。
- **OpenClaw 文件/报告不应走 Deliverable。** 可选：`POST /api/context/projects/{id}/context-items`（需 editor）。

---

## 5. Agent Runtime Event / Trace

路径：`packages/agent-runtime/src/event/`

| 概念 | 作用 |
| --- | --- |
| `AgentEvent` | 出站 stream 事件构造基类 |
| `EventEmitter` | 给 `event_id` / `arrival_seq` / `trace_id` / `run_id` / `thread_id` / `_seq` 盖章 |
| persist 族 | `agent.stream.persist_message` → TabTin 对话 transcript 落库 |

生命周期：runtime 进程内构造 → EventEmitter 盖章 → generator / `emitStreamEvent` → 前端 WS / Django relay 写 `ChatMessage`。

持久化：消息级 persist 事件会落库；普通 stream 事件主要服务实时 UI，不是 `ProjectTaskEvent` 表。

是否只服务 TabTin Agent Runtime：**是。** 没有通用 HTTP Event API 给外部 Agent 写入 `packages/agent-runtime` 事件。

能否映射 OpenClaw Event：**不能直接当入口。** 这是 TabTin 自己 Agent 的 wire protocol。

**最小改造（若以后要接 Trajectory）：** 不要改 runtime EventEmitter。应在 Django 增加例如 `POST /api/context/projects/{id}/tasks/{tid}/events`，允许 `actor` 为 User、payload 带外部 `run_id`/`trace_id`。那是后续工作，本 PoC 不做。

判断：**TabTin 当前 Event System 不能直接作为外部 OpenClaw 的事件入口。**

---

## 6. Webhook / Notification / Realtime

搜索结果分层：

| 系统 | 路径 | 与 ProjectTask 的关系 |
| --- | --- | --- |
| TabData Open API Webhook | `apps/tabdata/models_webhook.py` `TableWebhook` | **只订阅表格** `record.created/updated/...`，不订阅 Task |
| Tracker inbound webhook | `apps/tracker/services/tracker_trigger_service.py` `trigger_by_webhook` | 入站触发 Tracker，不是 Task 出站 |
| Tracker health webhook | `apps/tracker/tasks.py` `_send_health_webhook` | Tracker 健康告警 |
| Task 失效广播 | `publish_project_task_invalidated` | **用户级 WebSocket** `agent.user.project_task_invalidated`，payload 仅 `project_id/task_id/event_type/version` |
| Centrifugo | IM / 协作实时 | 浏览器/桌面登录态，不适合两台无 UI 的 OpenClaw 服务器 |

Task 更新链路现状：

```
Task Updated
  → ProjectTaskEvent（内部）
  → transaction.on_commit → publish_to_user（每个 Project 成员的 WS）
  ✗ 没有 HTTP Webhook → OpenClaw B
```

**第一版 PoC 采用 Polling：**

```
OpenClaw B  每 N 秒  GET /api/context/projects/{id}/tasks/{tid}
  → 读 events[] / work_status / version
```

也可轮询 `GET .../feedback?cursor=` 只读评论。

---

## 7. Authentication

`JWTAuth`（`apps/users/auth/permissions.py`）：

- `Authorization: Bearer <jwt>`：用户 session access token
- `Authorization: Bearer ttn_{key_id}_{sign}`：`UserApiKey.verify_key`

`UserApiKey`（`apps/users/auth/models.py`）：

> Personal Access Token — CLI / Daemon / CI / 第三方集成。独立于 JWT session，**等价于用户本人登录**。

- 用户级，不是 Agent 级，没有 Service Account 模型
- `organization_id` 可把 Key 限制在一个组织
- `/api/context/*` 写操作需要 scope `space:write`（`api_key_context.py`）
- 默认 `scopes=['*']`

**可以给 OpenClaw 后台用的机器身份：** 两把 User API Key。

理想映射：

```
OpenClaw A  →  User A 的 ttn_ Key（space:write） → TabTin API
OpenClaw B  →  User B 的 ttn_ Key（space:write） → TabTin API
```

`Agent A ≠ Agent B` 在 TabTin 里体现为 **两个 User**（评论 `actor` 不同），不是两个 `agent.Agent` 记录。两者只要都是同一 `ProjectMembership`，就能访问同一 Project/Task。

没有“以 Agent 身份调用 Task API”的凭据。`configure_execution` 的 Agent 是责任人名下的 TabTin Agent 资源。

Daemon JWT 也可当作用户访问，但绑定 Device，不适合无桌面的 OpenClaw 服务器。

---

## 8. 最小 PoC 设计（不改造 TabTin）

目标场景映射到**现有 API**：

| 产品愿望 | 第一版落地 |
| --- | --- |
| 自定义 `work_status=research_complete` | **做不到。** 把阶段写进评论 JSON：`stage=research_complete\|processing\|completed` |
| 添加 Task Event | `POST .../comments`，协议信封见 `protocol.py` |
| Artifact / Deliverable | 评论里的 `artifact` 对象；可选再 `POST context-items`。不创建 `ProjectTaskDeliverable` |
| Webhook 联动 | **Polling GET Task** |
| 两个 Agent 身份 | 两个 User API Key；fake server 用两把 key 模拟 |

协议信封（放在 comment `content` 里，因为 payload.source 被写死为 human）：

```json
{
  "protocol": "tabtin.openclaw.shared-task.v1",
  "agent_id": "knowledge-agent",
  "stage": "research_complete",
  "artifact": {
    "title": "项目恢复能力要点",
    "kind": "knowledge_note",
    "body": "..."
  }
}
```

原生 `work_status` 保持 `todo`，直到将来有人走 TabTin Run/验收。PoC 不假装完成了 TabTin 责任流。

运行：

```bash
python poc/openclaw-shared-task-state/run_poc.py
```

对接真实 TabTin（需 `TABTIN_ENABLE_PROJECTS=true`，两名成员，两把 Key）：

```bash
TABTIN_API_BASE=http://127.0.0.1:6060/api \
TABTIN_API_KEY_A=ttn_... \
TABTIN_API_KEY_B=ttn_... \
TABTIN_PROJECT_ID=... \
TABTIN_RESPONSIBLE_USER_ID=... \
python poc/openclaw-shared-task-state/run_poc.py --live
```

---

## 9. 若第二版要原生 Shared Task State：最小改造点

本任务明确不实现。按侵入性从低到高：

1. **Polling 已够用**（本 PoC）。
2. 允许 `add_comment` payload 带 `source=agent` + `agent_label`（一行改动，仍是 comment）。
3. 新增 `POST .../events` 写入任意业务 `event_type`（外部 Agent 时间线）。
4. 新增出站 Webhook，订阅 `ProjectTaskEvent`（不要复用 TabData `TableWebhook`）。
5. 只有确认要让 OpenClaw 替代 TabTin Agent 时，才考虑外部 Run/Deliverable；那会碰到 Device/Workspace 绑定，不是最小验证。
