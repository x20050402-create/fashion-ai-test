# Stage 4-B Implementation Plan

## 1. 当前调用链确认

当前真实调用链：

```text
frontend/app_auth.js 或 frontend/app.js
-> backend/main.py
-> AI_ORCHESTRATOR.generate_product_assets()
-> backend/ai/orchestrator.py
-> CozeProvider.generate_product_assets()
-> backend/ai/providers/coze.py
-> backend/coze_client.py upload_file()
-> backend/coze_client.py run_workflow()
-> Coze workflow
```

当前 Coze workflow 参数由 `backend/ai/providers/coze.py` 组装，再通过 `backend/coze_client.py:run_workflow()` 发送。

当前后端已发送：

- `front_image1`
- `back_image1`
- Gemini Vision 成功时的 11 个视觉字段和 `vision_ready`
- Qwen Marketing 成功/失败决定的 `marketing_mode`

本阶段将在 `CozeProvider` 调用 `run_workflow()` 前追加模特/动作选择参数。

## 2. 需要新增文件

```text
backend/data/models.json
backend/data/poses.json
backend/ai/model_pose/__init__.py
backend/ai/model_pose/schemas.py
backend/ai/model_pose/repositories.py
backend/ai/model_pose/selectors.py
backend/ai/model_pose/coze_adapter.py
tests/test_model_pose.py
STAGE_4B_MIGRATION_REPORT.md
```

## 3. 需要修改文件

```text
backend/ai/providers/coze.py
```

只在调用 Coze workflow 前注入 `model_pose_ready`、模特字段、动作字段。

不修改：

- `backend/main.py`
- `backend/coze_client.py`
- `backend/database.py`
- `backend/image_storage.py`
- `frontend/`
- TOS 逻辑
- 图片返回逻辑
- 营销逻辑
- Prompt 内容

## 4. 风险点

- M001-M008 / P004-P015 必须原样迁移；任何 Prompt 或 URL 改写都可能影响生成一致性。
- Coze workflow 尚未改造时，即使后端传入 `model_pose_ready=1`，旧 Coze 节点可能仍运行；这需要后续 Coze UI 手工增加 Selector。
- 如果 catalog JSON 格式错误，会导致后端选择失败；实现必须 fallback 到 `model_pose_ready=0`，不能让生成失败。
- 当前第一版只随机选择，不保证与 Coze 当前随机序列一致。
- Prompt Planner 仍在 Coze 内部，字段名必须与后续 Coze UI 改造一致。

## 5. 回滚方案

代码回滚：

- 回滚 `backend/ai/providers/coze.py` 的 model/pose 参数注入。
- 或让 model/pose 选择失败时保持 `model_pose_ready=0`。

Coze 回滚：

- 不删除旧模特选择、模特档案、动作选择、动作档案节点。
- Coze Selector 中 `model_pose_ready!="1"` 继续走旧链路。

运行时 fallback：

```text
Backend model/pose selection success -> model_pose_ready="1"
Backend model/pose selection failure -> model_pose_ready="0" -> Coze old logic
```
