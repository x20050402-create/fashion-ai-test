# Stage 4-B Architecture Audit

## 当前项目结构

### 根目录

```text
.
├── backend/
├── data/
├── frontend/
├── scripts/
├── storage/
├── tests/
├── test_results/
├── Procfile
├── requirements.txt
├── start_production.py
├── seed_users.py
└── *.md audit/report files
```

`tree /F` 已执行。输出在当前 Windows 中文路径下出现字符编码乱码，但层级和文件名可识别。

### backend 目录

| 文件 | 作用 |
| --- | --- |
| `backend/__init__.py` | Python package marker |
| `backend/main.py` | FastAPI 应用入口；路由、鉴权依赖、任务状态、图片上传读取、调用 AI Orchestrator、TOS 持久化、历史记录、额度扣减 |
| `backend/auth.py` | 用户认证、密码/session/token 相关逻辑 |
| `backend/database.py` | SQLite 数据库初始化、用户、额度、历史记录 CRUD |
| `backend/image_storage.py` | 图片持久化抽象；当前 TOS 存储客户端与图片 key/URL 处理 |
| `backend/coze_client.py` | Coze API 低层适配；文件上传、workflow/run 调用、Coze 返回解析 |

### backend/ai 目录

| 文件 | 作用 |
| --- | --- |
| `backend/ai/__init__.py` | AI package marker |
| `backend/ai/config.py` | AI provider 配置读取；`AI_GENERATION_PROVIDER`、`VISION_PROVIDER`、`MARKETING_PROVIDER`、Gemini/Qwen 配置 |
| `backend/ai/orchestrator.py` | AI 生成统一入口；当前按 provider name 创建 `CozeProvider` |
| `backend/ai/schemas.py` | 内部 contract；`GenerationRequest`、`GenerationResult`、`FashionAnalysis`、`MarketingCopy` |

### backend/ai/providers 目录

| 文件 | 作用 |
| --- | --- |
| `backend/ai/providers/__init__.py` | providers package marker |
| `backend/ai/providers/base.py` | `GenerationProvider` 抽象接口 |
| `backend/ai/providers/coze.py` | 当前主生成 provider；编排 Gemini Vision、Qwen Marketing、Coze 文件上传和 workflow 调用 |
| `backend/ai/providers/gemini_vision.py` | Gemini Vision Provider；输出 11 字段 `FashionAnalysis` |
| `backend/ai/providers/qwen_marketing.py` | Qwen Marketing Provider；输出 `MarketingCopy` |

### frontend 目录

| 文件 | 作用 |
| --- | --- |
| `frontend/index.html` | 旧/未鉴权主页面 |
| `frontend/app.js` | 旧/未鉴权生成页面脚本；调用生成接口、展示结果 |
| `frontend/index_auth.html` | 鉴权版主页面 |
| `frontend/app_auth.js` | 当前主要鉴权生成页面脚本；上传图片、轮询 `/api/generate-task/{task_id}`、展示图片和 marketing |
| `frontend/login.html` | 登录页面 |
| `frontend/login.js` | 登录交互脚本 |
| `frontend/admin.html` | 管理员页面 |
| `frontend/admin.js` | 管理员用户、额度、状态、到期时间操作 |
| `frontend/style.css` | 全站样式 |

### 其他目录

| 目录 | 作用 |
| --- | --- |
| `data/app.db` | 本地 SQLite 数据库 |
| `scripts/` | 独立测试脚本：Gemini Vision / Qwen Marketing |
| `tests/` | 单元测试 |
| `storage/generated_images/` | 本地/历史生成图片缓存，不是当前 Stage 4-B 迁移目标 |
| `test_results/` | 历史真实 API 测试结果，不属于生产代码 |

## 当前 Coze 调用位置

### 直接 Coze API 适配

文件：`backend/coze_client.py`

函数：

- `upload_file(file_data, image_name="unknown")`
- `run_workflow(front_file_id, back_file_id, extra_parameters=None)`
- `_get_workflow_id()`
- `_extract_workflow_result(inner_data)`
- `_extract_images(workflow_result)`
- `_extract_marketing(workflow_result)`

Coze endpoint：

```text
COZE_UPLOAD_URL = https://api.coze.cn/v1/files/upload
COZE_WORKFLOW_URL = https://api.coze.cn/v1/workflow/run
```

workflow_id：

- 代码不硬编码 workflow id。
- `backend/coze_client.py` 通过环境变量 `COZE_WORKFLOW_ID` 读取。
- 本轮审计不打印 `.env` 或实际 workflow id 值。

### CozeProvider 编排位置

文件：`backend/ai/providers/coze.py`

主函数：

```text
CozeProvider.generate_product_assets(request)
```

当前做的事情：

1. 根据 `VISION_PROVIDER` 决定是否调用 Gemini Vision。
2. Gemini 成功时构造 Coze 视觉 extra parameters。
3. 根据 `MARKETING_PROVIDER` 决定是否调用 Qwen Marketing。
4. Qwen 成功时发送 `marketing_mode=qwen`；失败时发送 `marketing_mode=coze`。
5. 上传正面/背面图片到 Coze 文件 API。
6. 调用 `run_workflow(front_file_id, back_file_id, workflow_parameters)`。
7. 将 Coze 图片 + Qwen/Coze marketing 合成 `GenerationResult`。

### FastAPI 入口

文件：`backend/main.py`

主要入口：

- `POST /api/generate-task` -> `create_generate_task()`
- 后台任务 -> `_run_generate_task()`
- 同步旧入口 -> `POST /api/generate` -> `generate()`

内部 AI 调用：

```text
_generate_product_assets(front_data, back_data)
-> AI_ORCHESTRATOR.generate_product_assets(...)
-> CozeProvider.generate_product_assets(...)
```

`main.py` 当前不直接调用 `run_workflow()`，Coze 低层调用已在 Provider 内。

### 输入参数结构

`backend/coze_client.py` 固定发送：

```json
{
  "workflow_id": "{COZE_WORKFLOW_ID}",
  "parameters": {
    "front_image1": "{\"file_id\": \"...\"}",
    "back_image1": "{\"file_id\": \"...\"}"
  }
}
```

`backend/ai/providers/coze.py` 可追加：

```text
vision_ready = "1"
fashion_analysis
silhouette_obs
neckline_obs
garment_len_obs
hem_obs
pattern_obs
fabric_visual_obs
design_detail_obs
proportion_obs
product_type
style_tags
marketing_mode = "qwen" | "coze"
```

其中 `style_tags` 从 Gemini `list[str]` 转为顿号分隔 String。

### 输出解析位置

文件：`backend/coze_client.py`

解析：

- `_parse_inner_data()`：解析 Coze `payload.data`
- `_extract_workflow_result()`：提取最终 workflow result dict
- `_extract_images()`：提取 `data1`、`data2`、`data3`、`data4`
- `_extract_marketing()`：排除图片和系统字段后，把其他非空字段归入 marketing

`run_workflow()` 返回：

```python
{
    "success": True,
    "execute_id": "...",
    "images": [...],
    "marketing": {...},
    "usage": {...},
}
```

`backend/ai/providers/coze.py` 再转为：

```text
GenerationResult
```

`backend/main.py` 后续：

1. `_is_complete_generation_success(result)` 检查是否有 4 图和非空 marketing。
2. `_persist_generated_images()` 下载并上传/保存到 TOS。
3. `_create_successful_generation_history_and_decrement_credit()` 写历史并扣额度。
4. 返回前端 `images`、`data1`~`data4`、`marketing`、`usage`、用户额度信息。

## 当前 AI 生成链路

以下是当前真实链路。部分 Coze 内部节点来自用户已确认的 Coze 行为和既有审计文档；本地仓库不能直接读取 Coze DAG。

| 步骤 | 当前执行位置 | 文件/节点 | 说明 |
| --- | --- | --- | --- |
| 用户上传图片 | Frontend | `frontend/app_auth.js` / `frontend/app.js` | 提交正面/背面图片 |
| 接收请求 | Backend | `backend/main.py:create_generate_task()` | 校验登录、额度、读取图片 |
| 后台任务 | Backend | `backend/main.py:_run_generate_task()` | 调用 `_generate_product_assets()` |
| AI 统一入口 | Backend | `backend/ai/orchestrator.py:AIOrchestrator.generate_product_assets()` | 当前 provider 为 CozeProvider |
| 视觉分析 | Backend 或 Coze fallback | `backend/ai/providers/gemini_vision.py` / Coze 原服装分析师 | `VISION_PROVIDER=gemini` 时优先 Gemini；失败回到 Coze |
| FashionAnalysis 传参 | Backend -> Coze | `backend/ai/providers/coze.py:_to_coze_vision_parameters()` | 发送 11 字段和 `vision_ready=1` |
| 商品分析 / 商品档案 | Coze | Coze workflow 内部 | 当前仍在 Coze；本地没有商品档案生成代码 |
| 商品策略 | Coze 或跳过 | Coze 商品策划师 | `marketing_mode=qwen` 时营销链跳过；`coze` 时旧营销链运行 |
| Qwen 营销 | Backend | `backend/ai/providers/qwen_marketing.py` | `MARKETING_PROVIDER=qwen` 且 Gemini 成功时先于 Coze workflow 执行 |
| 模特选择 | Coze | Coze workflow 内部 | 当前 Stage 4-B 目标迁移；本地没有实现 |
| 模特档案 | Coze | Coze workflow 内部 | 当前 Stage 4-B 目标迁移；本地没有库 |
| 动作选择 | Coze | Coze workflow 内部 | 当前 Stage 4-B 目标迁移；本地没有实现 |
| 动作档案 | Coze | Coze workflow 内部 | 当前 Stage 4-B 目标迁移；本地没有库 |
| Prompt 规划 | Coze | Coze 四图 Prompt Planner | 暂不迁移；需继续接收模特/动作字段 |
| Seedream 生图 | Coze / Seedream | Coze workflow 内部 | 暂不迁移 |
| 图片返回 | Coze -> Backend | `data1`~`data4` | `backend/coze_client.py:_extract_images()` |
| 图片持久化 | Backend | `backend/main.py` + `backend/image_storage.py` | TOS 保存 |
| 前端展示 | Frontend | `frontend/app_auth.js` / `frontend/app.js` | 展示 4 图和 marketing |

当前简图：

```text
用户图片
-> FastAPI
-> AIOrchestrator
-> CozeProvider
-> Gemini Vision(成功则传 11 字段；失败 Coze fallback)
-> Qwen Marketing(成功则 marketing_mode=qwen；失败 marketing_mode=coze)
-> Coze workflow
   -> 商品档案生成器(Coze)
   -> 模特选择(Coze)
   -> 模特档案(Coze)
   -> 动作选择(Coze)
   -> 动作档案(Coze)
   -> Prompt Planner(Coze)
   -> Seedream(Coze)
-> data1~data4
-> TOS
-> API response
```

## 可以迁移的节点

本阶段可迁移：

1. 模特选择逻辑
2. 模特档案库
3. 营销动作选择逻辑
4. 营销动作档案库

不建议本阶段迁移：

- Gemini Vision
- 商品档案生成
- Prompt Planner
- Seedream 生图节点
- 前端页面
- 数据库系统
- TOS

迁移前必须由 Coze UI 补齐：

- M001-M008 的完整字段和原始 prompt。
- P004-P015 的完整字段和原始 prompt。
- 当前四图 Prompt Planner 实际引用哪些模特/动作变量。
- 当前 Coze 模特选择/动作选择是否只是随机，还是存在 Selector/Prompt 规则。

## 迁移风险

| 风险 | 等级 | 说明 | 缓解 |
| --- | --- | --- | --- |
| Coze 内部字段未知 | 高 | 本地仓库没有 DAG，不能直接证明输入/输出字段名 | 先从 Coze UI 导出节点输入输出 |
| 模特库/动作库内容缺失 | 高 | 本地没有 M001-M008 / P004-P015 资产 | 实施前必须原样搬迁 |
| Prompt 内容被意外改变 | 高 | 用户要求不改变现有 Prompt 内容 | JSON 中保存原文，不做重写 |
| TOS reference 图片地址变化 | 高 | 用户要求不改变 TOS 图片地址 | 原样复制 reference URL，不下载/改写 |
| Prompt Planner 直接引用旧节点 | 中高 | 后端传入字段后，Prompt Planner 可能仍读旧节点输出 | Coze 变量聚合器统一新旧来源 |
| 随机逻辑不一致 | 中 | Python 随机可能与 Coze 随机分布不同 | 第一版只保证随机选择，不保证复现同一随机序列 |
| fallback 断裂 | 中 | 后端选择失败时必须回到 Coze 原逻辑 | `model_pose_ready=0` 或不传，并保留旧节点 |
| public API 被污染 | 低 | 模特/动作不应暴露给前端 | 不改变 API response |

## 推荐迁移方案

推荐采用“后端 catalog + 随机 selector + Coze fallback”的最小方案。

第一版不要引入 AI 判断：

```text
FashionAnalysis / ProductProfile(未来)
-> Backend ModelSelector.random()
-> Backend ModelRepository
-> Backend PoseSelector.random()
-> Backend PoseRepository
-> extra_parameters 传给 Coze
-> Coze Prompt Planner
-> Seedream
```

关键原则：

- 模特库和动作库作为数据资源保存。
- 选择逻辑先保持随机。
- prompt/profile/reference URL 原样保存。
- 后端只负责选择和传参，不改 Prompt Planner。
- Coze 保留旧模特/动作节点作为 fallback。

# Stage 4-B Migration Design

## 1. 模特库迁移

当前 Coze 已有字段，用户说明包括：

- `M001`~`M008`
- 模特名称
- reference 图片
- `model_prompt`
- `model_profile`
- `hairstyle`
- `body_type`
- `temperament`
- `suitable_products`
- `fit_tags`

推荐新增：

```text
backend/data/models.json
```

理由：

- 数据和代码分离。
- 支持未来增加 `M009`。
- 可以原样保存 prompt 和 TOS reference 图片地址。
- 不需要改数据库。

建议结构：

```json
[
  {
    "model_id": "M001",
    "model_name": "...",
    "reference_image": "...",
    "model_prompt": "...",
    "model_profile": "...",
    "hairstyle": "...",
    "body_type": "...",
    "temperament": "...",
    "suitable_products": ["..."],
    "fit_tags": ["..."]
  }
]
```

注意：本报告不填充 M001-M008 的实际内容，因为本地仓库没有这些数据；实施前必须从 Coze UI 原样导出。

## 2. 动作库迁移

当前 Coze 已有：

- `P004`~`P015`
- `pose_id`
- `pose_name`
- `pose_prompt`
- `pose_profile`

推荐新增：

```text
backend/data/poses.json
```

建议结构：

```json
[
  {
    "pose_id": "P004",
    "pose_name": "...",
    "pose_prompt": "...",
    "pose_profile": "..."
  }
]
```

未来如果四图需要不同动作，可在 selector 层返回 4 个 pose：

```text
pose_1
pose_2
pose_3
pose_4
```

第一版按当前“随机选择动作”迁移，不增加复杂评分。

## 3. 选择逻辑迁移

第一版保持随机：

```text
ModelSelector.select_random(models)
PoseSelector.select_random(poses)
```

但接口预留未来能力：

```text
FashionAnalysis / ProductProfile
-> rule scoring
-> best model / best pose
```

建议新增：

```text
backend/ai/model_pose/
  __init__.py
  schemas.py
  repositories.py
  selectors.py
  coze_adapter.py
```

职责：

| 文件 | 职责 |
| --- | --- |
| `schemas.py` | `ModelProfile`、`PoseProfile`、`ModelPoseSelectionResult` |
| `repositories.py` | 从 JSON 加载 M001-M008 / P004-P015 |
| `selectors.py` | 随机选择；未来扩展规则评分 |
| `coze_adapter.py` | 转成 Coze Start parameters |

## 4. Coze 兼容要求

必须保留 fallback。

建议新增 Coze Start 变量：

```text
model_pose_ready
selected_model_id
selected_model_name
model_reference_image
model_prompt
model_profile
model_hairstyle
model_body_type
model_temperament
model_suitable_products
model_fit_tags
selected_pose_id
selected_pose_name
pose_prompt
pose_profile
```

如果 Coze 更适合接收 JSON string，也可以只传：

```text
model_pose_ready
selected_model
selected_pose
```

其中：

```text
selected_model = JSON string
selected_pose = JSON string
```

推荐先用展开字段，便于 Prompt Planner 低风险接入；同时保留 JSON string 供日志和后续调试。

fallback：

```text
Backend selection success
-> model_pose_ready = "1"
-> Coze 跳过旧模特选择/动作选择/档案节点
-> Prompt Planner 使用后端字段

Backend selection failure
-> model_pose_ready = "0" 或不传
-> Coze 运行旧模特选择/动作选择/档案节点
```

## 5. 新增文件

建议 Stage 4-B 实施新增：

```text
backend/data/models.json
backend/data/poses.json
backend/ai/model_pose/__init__.py
backend/ai/model_pose/schemas.py
backend/ai/model_pose/repositories.py
backend/ai/model_pose/selectors.py
backend/ai/model_pose/coze_adapter.py
tests/test_model_pose_repositories.py
tests/test_model_pose_selectors.py
tests/test_coze_provider_model_pose.py
```

如果想减少文件数，也可以合并为：

```text
backend/ai/model_pose.py
backend/data/models.json
backend/data/poses.json
tests/test_model_pose.py
```

但考虑未来会继续迁移背景选择和 Prompt Planner，推荐使用目录结构。

## 6. 修改文件

预计修改：

```text
backend/ai/config.py
backend/ai/providers/coze.py
```

可能修改：

```text
backend/ai/schemas.py
```

不应修改：

```text
backend/main.py
backend/database.py
frontend/
backend/image_storage.py
backend/coze_client.py
```

`backend/coze_client.py` 理论上不需要改，因为 `run_workflow()` 已支持 `extra_parameters`。

## 7. API 变化

对前端/API：

- 不改变 `/api/generate-task`。
- 不改变 `/api/generate-task/{task_id}` response。
- 不新增前端字段。
- 不改历史记录 schema。
- 不改数据库。

对 Backend -> Coze：

- 新增 `model_pose_ready` 和模特/动作字段。

## 8. Coze 变量变化

建议 Coze Start 新增：

```text
model_pose_ready
selected_model_id
selected_model_name
model_reference_image
model_prompt
model_profile
model_hairstyle
model_body_type
model_temperament
model_suitable_products
model_fit_tags
selected_pose_id
selected_pose_name
pose_prompt
pose_profile
```

Coze workflow 修改建议：

1. 在旧模特选择前增加 Selector。
2. `model_pose_ready="1"`：跳过旧模特选择、模特档案、动作选择、动作档案。
3. `model_pose_ready!="1"`：走旧 Coze 逻辑。
4. 变量聚合器输出统一字段给 Prompt Planner。
5. Prompt Planner 只改变量来源，不改原 prompt 内容。
6. Seedream 节点不改。

## 9. 测试方案

### 单元测试

- `models.json` 能加载 M001-M008，字段完整。
- `poses.json` 能加载 P004-P015，字段完整。
- 未来新增 M009 / P016 不需要改代码。
- `ModelSelector` 随机返回合法 model。
- `PoseSelector` 随机返回合法 pose。
- selector 输入为空时抛可捕获错误。
- Coze adapter 能把 selection result 转成 String extra parameters。
- 后端选择成功时 `model_pose_ready="1"`。
- 后端选择失败时 `model_pose_ready="0"` 或不传，并继续调用 Coze。

### 集成测试

- `MARKETING_PROVIDER=qwen` + model/pose success：Coze 参数包含 `marketing_mode=qwen` 和 `model_pose_ready=1`。
- model/pose failure：Coze 参数不影响现有 Gemini/Qwen/TOS 链路，fallback 到 Coze 原逻辑。
- Coze 返回 4 图 + Qwen marketing 时 API response 不变。

### Coze 草稿测试

- 传 `model_pose_ready=1` + 后端字段，确认旧模特/动作节点不运行，Prompt Planner 正常，4 图正常。
- 传 `model_pose_ready=0`，确认旧 Coze 模特/动作链正常。
- 核验图1~图4 prompt 是否仍包含原始 `model_prompt` / `pose_prompt` 内容。

## 10. 回滚方案

配置级回滚：

```text
MODEL_POSE_PROVIDER=coze
```

或后端发送：

```text
model_pose_ready = "0"
```

Coze 侧：

- 保留旧模特选择、模特档案、动作选择、动作档案节点。
- Selector 走旧分支即可恢复。

代码级回滚：

- 不删除旧 Coze 参数和节点。
- 若新增模块出错，`CozeProvider` 捕获并 fallback，不让生成失败。

## 11. 需要 Coze UI 补充的信息

实施前必须提供：

1. M001-M008 完整 JSON/表格：
   - `model_id`
   - 模特名称
   - reference 图片/TOS 地址
   - `model_prompt`
   - `model_profile`
   - `hairstyle`
   - `body_type`
   - `temperament`
   - `suitable_products`
   - `fit_tags`
2. P004-P015 完整 JSON/表格：
   - `pose_id`
   - `pose_name`
   - `pose_prompt`
   - `pose_profile`
3. 当前 Coze 模特选择节点输入/输出字段。
4. 当前 Coze 动作选择节点输入/输出字段。
5. 当前四图 Prompt Planner 引用变量截图。
6. 当前变量聚合器字段映射。

## 12. 最终建议

可以进入 Stage 4-B 实施准备，但不建议在没有 Coze UI 导出的 M/P 库内容时直接编码。

推荐下一步：

1. 用户从 Coze UI 导出 M001-M008 和 P004-P015 原始内容。
2. 后端新增 JSON catalog 和随机 selector。
3. `CozeProvider` 在调用 workflow 前尝试选择 model/pose。
4. 成功时传 `model_pose_ready=1`。
5. 失败时传 `model_pose_ready=0`，Coze fallback。
6. 完成单元测试后，再手工改 Coze Selector 和变量聚合器。
