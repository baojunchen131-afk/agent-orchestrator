# 偏好设置与决策记忆

## 概述

agent-hub 的偏好设置系统支持业务决策记忆（D3）和任务模板统计（D4）。

## D3 业务决策记忆

### 功能说明

当用户对 L2 业务决策作出答复时，系统可以保存该决策供后续参考：

- **决策范围**：用户可选择决策的有效范围
  - `session`（仅本次）：只在当前会话有效
  - `task`（本任务）：在当前任务期间有效
  - `project`（本项目）：在整个项目范围内有效

- **L3 不套用**：操作审批（L3）决策不会被保存，每次都需要手动授权

### 决策来源

- `user`：用户明确作出的决策
- `orchestrator`：主控 agent 的建议

### 有效期

- `session`：会话结束后自动失效
- `task`：任务结束后自动失效
- `project`：长期有效，直到用户手动撤销

### 撤销入口

通过 API 撤销：
```
DELETE /api/preferences/{decision_id}
```

通过 Web UI 在偏好设置页面管理。

### 项目隔离

决策按项目目录隔离，不同项目的决策互不影响。

## D4 任务模板统计

### 六种预设模板

| 模板 ID | 名称 | 适用场景 |
|---------|------|----------|
| `daily-coding` | 日常编码 | 常规开发任务 |
| `complex-refactor` | 复杂重构 | 大规模代码重构 |
| `bug-fix` | Bug 修复 | 问题排查和修复 |
| `code-review` | 代码审查 | 代码审核任务 |
| `docs` | 文档整理 | 文档编写和整理 |
| `economy` | 经济模式 | 节省资源模式 |

### 统计维度

- **主任务统计**：按主任务维度汇总
- **执行统计**：按实际执行情况汇总
- **成本标注**：成本未知时明确标注

### API 端点

- `GET /api/templates`：获取模板列表和统计数据
- `POST /api/templates`：选择任务模板

## 数据存储

偏好设置数据存储在：
```
{project_dir}/.agent_hub/preferences.json
```

文件格式：
```json
{
  "decisions": [
    {
      "id": "uuid",
      "question": "决策问题文本",
      "answer": "用户答复",
      "scope": "task",
      "source": "user",
      "project": "/path/to/project",
      "created_at": "2025-01-01T00:00:00Z",
      "expires_at": null,
      "context": {}
    }
  ],
  "template": {
    "current": "daily-coding",
    "history": []
  }
}
```

## 使用示例

### 通过 Web UI

1. 打开 agent-hub Web 界面
2. 在决策卡片中选择范围（仅本次/本任务/本项目）
3. 提交决策后会自动保存（L2 优先）

### 通过 API

保存决策：
```bash
curl -X POST http://localhost:8082/api/preferences \
  -H "Content-Type: application/json" \
  -d '{
    "question": "是否删除旧日志？",
    "answer": "删除 7 天前的日志",
    "scope": "project",
    "project": "/path/to/project"
  }'
```

查看决策：
```bash
curl http://localhost:8082/api/preferences?project=/path/to/project
```

撤销决策：
```bash
curl -X DELETE http://localhost:8082/api/preferences/{decision_id}
```
