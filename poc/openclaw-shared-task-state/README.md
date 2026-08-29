# OpenClaw × TabTin Shared Task State PoC

调查报告：[`INVESTIGATION.md`](INVESTIGATION.md)

本目录**不修改** TabTin 核心。它用现有 HTTP 契约验证：

```
mock-agent-a (knowledge-agent, User A API Key)
        POST /api/context/projects/{id}/tasks
        POST /api/context/projects/{id}/tasks/{tid}/comments
                ↓
            TabTin (or local fake server)
                ↓
        GET  /api/context/projects/{id}/tasks/{tid}   ← polling
mock-agent-b (task-agent, User B API Key)
        POST .../comments
```

自定义阶段 `research_complete` / `processing` / `completed` **不能**写入 `ProjectTask.work_status`。它们编码在评论 JSON 里。原生 `work_status` 保持 `todo`。

## 运行

```bash
python3 poc/openclaw-shared-task-state/run_poc.py
python3 poc/openclaw-shared-task-state/run_poc.py --two-processes
python3 poc/openclaw-shared-task-state/tests/test_poc_collaboration.py
```

对接真实 TabTin（两名 Project 成员、两把 `ttn_` Key、`TABTIN_ENABLE_PROJECTS=true`）：

```bash
export TABTIN_API_BASE=http://127.0.0.1:6060/api
export TABTIN_API_KEY_A=ttn_...
export TABTIN_API_KEY_B=ttn_...
export TABTIN_PROJECT_ID=...
export TABTIN_RESPONSIBLE_USER_ID=...
python3 poc/openclaw-shared-task-state/run_poc.py --live
```

真实后端协作测试（Django）：

```bash
cd apps/tabtin_django
python -m pytest apps/tabtinspace/tests/test_openclaw_shared_task_state_poc.py -q
```
