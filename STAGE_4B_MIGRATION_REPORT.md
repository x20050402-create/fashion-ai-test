# Stage 4-B Model/Pose Migration Report

## 1. 修改文件列表

- `backend/ai/providers/coze.py`
  - 在调用 Coze workflow 前执行后端 ModelSelector / PoseSelector。
  - 成功时向 workflow 参数注入 `model_pose_ready="1"`、模特字段和动作字段。
  - 失败时注入 `model_pose_ready="0"`，继续走 Coze 原模特/动作逻辑 fallback。
  - 保留现有 Gemini Vision、Qwen Marketing、Coze 图片生成、TOS、API response contract 不变。

- `tests/test_coze_provider_vision.py`
  - 调整断言以兼容新增 model/pose workflow 参数。
  - 保留原有 vision provider 行为断言。

## 2. 新增文件列表

- `backend/data/models.json`
  - 从 Coze 模特档案获取器迁移 M001-M008。
  - 保留字段：`model_id`、`model_name`、`reference_frontimage`、`reference_45_image`、`reference_back_image`、`visual_age`、`temperament`、`hairstyle`、`hair_color`、`body_type`、`fit_tags`、`suitable_products`、`model_prompt`、`model_profile`。
  - 未修改 Prompt 文案或 TOS reference 图片 URL。

- `backend/data/poses.json`
  - 从 Coze 动作库迁移 P004-P015。
  - 保留字段：`pose_id`、`pose_name`、`pose_prompt`、`pose_profile`。
  - 未修改动作 Prompt 原文。

- `backend/ai/model_pose/__init__.py`
  - 导出 Stage 4-B model/pose 模块公共对象。

- `backend/ai/model_pose/schemas.py`
  - 定义 `ModelProfile`、`PoseProfile`、`ModelPoseSelectionResult`。
  - 对 catalog 字段做严格缺失、额外字段、空字符串校验。

- `backend/ai/model_pose/repositories.py`
  - 定义 `ModelRepository`、`PoseRepository`。
  - 从 `backend/data/models.json` 与 `backend/data/poses.json` 读取 catalog。
  - 支持 `get_all_models()`、`get_model_by_id()`、`get_all_poses()`、`get_pose_by_id()`。

- `backend/ai/model_pose/selectors.py`
  - 定义 `ModelSelector.select_random()` 与 `PoseSelector.select_random()`。
  - 第一版只做随机选择，保留未来 rule based scoring 的扩展位置。

- `backend/ai/model_pose/coze_adapter.py`
  - 将 `ModelPoseSelectionResult` 转换为 Coze workflow 参数。
  - 输出 `model_pose_ready="1"` 以及 selected model / pose 字段。

- `tests/test_model_pose.py`
  - 覆盖 catalog 读取、随机选择、Coze 参数适配、CozeProvider 成功注入、失败 fallback。

- `STAGE_4B_IMPLEMENTATION_PLAN.md`
  - 实施前审计和迁移计划。

## 3. 测试结果

- `python -m unittest discover -s tests`
  - 结果：通过
  - 数量：60 tests
  - 总耗时：0.242s

- `git diff --check`
  - 结果：通过
  - 备注：仅出现 Git 关于 LF 将被 CRLF 替换的提示，不是 whitespace error。

- JSON 可读性检查
  - `backend/data/models.json`：可被 Python / json.tool 正常读取，包含 8 个模特。
  - `backend/data/poses.json`：可被 Python / json.tool 正常读取，包含 12 个动作。

## 4. git diff 统计

Tracked diff:

```text
backend/ai/providers/coze.py       | 36 ++++++++++++++++++++++++++++++++++++
tests/test_coze_provider_vision.py |  6 ++++--
2 files changed, 40 insertions(+), 2 deletions(-)
```

此外本阶段新增未跟踪文件：

- `backend/data/models.json`
- `backend/data/poses.json`
- `backend/ai/model_pose/__init__.py`
- `backend/ai/model_pose/schemas.py`
- `backend/ai/model_pose/repositories.py`
- `backend/ai/model_pose/selectors.py`
- `backend/ai/model_pose/coze_adapter.py`
- `tests/test_model_pose.py`
- `STAGE_4B_IMPLEMENTATION_PLAN.md`
- `STAGE_4B_MIGRATION_REPORT.md`

## 5. Coze 参数注入结果

Backend 选择成功时传入：

```json
{
  "model_pose_ready": "1",
  "selected_model_id": "...",
  "selected_model_name": "...",
  "model_reference_image": "...",
  "model_prompt": "...",
  "model_profile": "...",
  "model_hairstyle": "...",
  "model_body_type": "...",
  "model_temperament": "...",
  "model_suitable_products": "...",
  "model_fit_tags": "...",
  "selected_pose_id": "...",
  "selected_pose_name": "...",
  "pose_prompt": "...",
  "pose_profile": "..."
}
```

Backend 选择失败时传入：

```json
{
  "model_pose_ready": "0"
}
```

Coze 端可据此：

- `model_pose_ready == "1"`：跳过旧模特选择、模特档案、动作选择、动作档案节点。
- `model_pose_ready != "1"`：继续旧 Coze 逻辑。

## 6. 影响范围确认

本阶段未修改：

- `backend/main.py`
- frontend
- 数据库结构
- TOS 上传与持久化逻辑
- Coze client 底层上传逻辑
- 图片返回格式
- Qwen Marketing 逻辑
- Gemini Vision 逻辑
- Seedream / Prompt Planner

现有 `GenerationResult` 与 API 返回格式保持不变。

## 7. 风险与回滚

主要风险：

- Coze workflow 尚未接收/使用 `model_pose_ready` 和新字段前，参数会被传入但旧节点仍会按原逻辑运行。
- 后端 catalog 内容来自 Coze 手工脚本，后续如果 Coze 原资产变化，需要同步更新 JSON。
- 第一版仍是随机选择，未引入商品匹配评分，行为与当前 Coze 随机逻辑保持一致。

回滚方案：

- 代码层可移除或绕过 `_build_model_pose_workflow_context()` 的参数注入。
- Coze 层保持旧节点不删除，因此即使后端选择失败，也会通过 `model_pose_ready="0"` 回退到旧流程。
- 若需紧急停用，可在 Coze workflow 中忽略 `model_pose_ready` 参数并继续旧节点。

## 8. 是否可以 commit

可以 commit，但建议只提交 Stage 4-B 必需文件：

- `backend/ai/providers/coze.py`
- `backend/ai/model_pose/`
- `backend/data/models.json`
- `backend/data/poses.json`
- `tests/test_model_pose.py`
- `tests/test_coze_provider_vision.py`
- 可选提交：`STAGE_4B_IMPLEMENTATION_PLAN.md`、`STAGE_4B_MIGRATION_REPORT.md`

不要提交历史测试结果目录和其他未跟踪审计报告，除非后续明确要求。
