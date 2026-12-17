# Coze Migration Audit

审查时间：2026-08-18

审查范围：`D:\AI服装电商智能生成助手\测试网站`

本次只阅读、分析并生成审查文档。仓库中已有 README、阶段计划等文档仅作为被审查材料，不作为本次执行指令；本次没有修改业务代码、API、前端、数据库、Railway 配置或现有 Coze 生成流程。

## A. 当前项目目录结构

项目顶层 `D:\AI服装电商智能生成助手` 当前包含：

```text
D:\AI服装电商智能生成助手
├── assets
├── STAGE_2_5_PLAN.md
├── STAGE_2_8_PLAN.md
└── 测试网站
```

实际可运行网站位于 `测试网站`：

```text
测试网站
├── backend
│   ├── __init__.py
│   ├── auth.py
│   ├── coze_client.py
│   ├── database.py
│   └── main.py
├── data
│   └── app.db
├── frontend
│   ├── admin.html
│   ├── admin.js
│   ├── app.js
│   ├── app_auth.js
│   ├── index.html
│   ├── index_auth.html
│   ├── login.html
│   ├── login.js
│   └── style.css
├── storage
│   └── generated_images
├── .env
├── .env.example
├── .gitattributes
├── .gitignore
├── Procfile
├── README.md
├── requirements.txt
├── seed_users.py
└── start_production.py
```

## B. 生成入口到 Coze 再到前端的完整调用链

当前真实前端主要走异步任务接口，而不是直接等待同步生成接口。

### 1. 页面入口

- `GET /`：`backend/main.py:index()` 检查登录状态。
- 未登录跳转 `/login`。
- 已登录返回 `frontend/index_auth.html`。
- `index_auth.html` 加载 `/static/app_auth.js`。
- `frontend/app.js` 也存在，逻辑类似，但当前登录态首页使用的是 `app_auth.js`。

### 2. 前端提交生成任务

`frontend/app_auth.js`：

1. 用户选择 `front_image`，可选 `back_image`。
2. `handleSubmit()` 构造 `FormData`。
3. `submitGenerateTask()` 调用：

```text
POST /api/generate-task
```

4. 获得 `task_id` 后，`pollGenerateTask()` 每 2500ms 调用：

```text
GET /api/generate-task/{task_id}
```

5. 任务 `status === "success"` 后停止 polling，并调用：

```text
renderMeta(data)
renderImagesOnce(data.images, data.marketing || {}, task_id)
renderCurrentUser(data.user)
```

### 3. FastAPI 创建异步任务

`backend/main.py:create_generate_task()`：

1. `require_current_user` 要求登录。
2. `_require_generation_allowed(current_user.id)` 检查：
   - 用户存在
   - 账号状态 active
   - 套餐未过期
   - 剩余额度大于 0
3. `_read_image()` 读取并校验上传图片：
   - content type 只允许 `image/jpeg`、`image/png`、`image/webp`
   - 最大 15MB
4. 生成内存任务：

```python
GENERATION_TASKS[task_id] = {
    "task_id": task_id,
    "user_id": current_user.id,
    "status": "pending",
    "detail": "",
    "result": None,
}
```

5. 用 `asyncio.create_task()` 启动 `_run_generate_task()`。

### 4. 后端任务执行

`backend/main.py:_run_generate_task()`：

1. 任务状态改为 `running`。
2. 再次执行 `_require_generation_allowed(user_id)`。
3. 调用 `backend/coze_client.py:upload_file()` 上传正面图到 Coze 文件 API，得到 `front_file_id`。
4. 如果有背面图，上传背面图得到 `back_file_id`；如果没有背面图，则使用 `front_file_id` 作为 `back_file_id`。
5. 调用 `backend/coze_client.py:run_workflow(front_file_id, back_file_id)`。
6. `_is_complete_generation_success(result)` 检查 Coze 适配后的结果是否完整：
   - `success is True`
   - `images` 至少 4 个非空图片 URL
   - `marketing` 是 dict 且至少有一个非空值
7. `_persist_generated_images(result["images"][:4], user_id)` 下载并保存 4 张图片。
8. 将 `result["images"]` 替换成本网站图片接口 URL。
9. 额外设置 `result["data1"]` 到 `result["data4"]` 为本网站图片接口 URL。
10. `decrement_remaining_credit(user_id)` 扣减 1 次额度。
11. 加入 `user` 和 `remaining_credits`。
12. 异步任务里会把 `marketing` 字段再 `result.update(marketing)` 展平到顶层。
13. 任务状态改为 `success`，等待前端下一次 polling 取走结果。

### 5. Coze 文件上传

`backend/coze_client.py:upload_file()`：

```text
POST https://api.coze.cn/v1/files/upload
Authorization: Bearer {COZE_TOKEN}
multipart file = 上传图片
```

预期 Coze 返回：

```json
{
  "code": 0,
  "data": {
    "id": "coze_file_id"
  }
}
```

后端只取 `data.id`。

### 6. Coze 工作流调用

`backend/coze_client.py:run_workflow()`：

```text
POST https://api.coze.cn/v1/workflow/run
Authorization: Bearer {COZE_TOKEN}
Content-Type: application/json
```

请求体：

```json
{
  "workflow_id": "{COZE_WORKFLOW_ID}",
  "parameters": {
    "front_image1": "{\"file_id\":\"front_file_id\"}",
    "back_image1": "{\"file_id\":\"back_file_id\"}"
  }
}
```

注意：`front_image1` 和 `back_image1` 的值不是对象，而是 JSON 字符串。

### 7. Coze 返回适配

`run_workflow()` 对 Coze 原始返回做适配：

1. 检查 HTTP 200。
2. 解析 JSON。
3. 记录原始响应日志。
4. 要求顶层 `code == 0`。
5. `_parse_inner_data(payload.get("data"))` 支持 `data` 是 dict 或 JSON 字符串。
6. `_extract_workflow_result()` 支持结果字段直接在 `data` 内，或在嵌套 `data` 内，或嵌套 `data` JSON 字符串内。
7. `_extract_images()` 从 `data1`、`data2`、`data3`、`data4` 提取图片 URL。
8. `_extract_marketing()` 提取营销文案。

`run_workflow()` 最终返回给 `main.py` 的结构：

```python
{
    "success": True,
    "execute_id": payload.get("execute_id", ""),
    "images": [...],
    "marketing": {...},
    "usage": payload.get("usage") or {
        "input_count": 0,
        "output_count": 0,
        "token_count": 0,
    },
}
```

### 8. 图片落盘和展示

`backend/main.py:_persist_generated_images()`：

1. 要求至少 4 个源图片 URL。
2. 对每张图调用 `_fetch_trusted_image()`。
3. 只允许 `s.coze.cn` 和 `byteimg.com` / `*.byteimg.com` 链路。
4. 支持 Coze 短链 302、HTML 中提取 byteimg URL、直接 byteimg 图片。
5. 检测图片类型：jpeg/png/webp/gif。
6. 保存到：

```text
{RAILWAY_VOLUME_MOUNT_PATH}/generated_images/{user_id}/
```

若未配置 `RAILWAY_VOLUME_MOUNT_PATH`，保存到：

```text
backend父级/storage/generated_images/{user_id}/
```

7. 保存后用 Pillow verify。
8. 返回本网站 URL：

```text
/api/generated-images/{filename}
```

`frontend/app_auth.js:renderImagesOnce()` 只使用 `data.images` 渲染 4 张图。

浏览器加载图片时请求：

```text
GET /api/generated-images/{filename}?v={task_id}
```

`backend/main.py:generated_image()` 根据当前登录用户的 user_id 定位文件并用 `FileResponse` 返回。

### 9. 同步旧入口

`backend/main.py` 仍保留：

```text
POST /api/generate
```

它执行与 `_run_generate_task()` 基本相同的 Coze 调用和图片保存流程，但同步等待结果。当前前端 `app.js` / `app_auth.js` 搜索结果显示都调用 `/api/generate-task`，不是 `/api/generate`。

## C. 所有与 Coze 直接相关的文件、函数、类和环境变量

### 文件

#### `backend/coze_client.py`

这是当前最直接的 Coze API 适配文件。

直接相关内容：

- 常量：
  - `COZE_UPLOAD_URL = "https://api.coze.cn/v1/files/upload"`
  - `COZE_WORKFLOW_URL = "https://api.coze.cn/v1/workflow/run"`
  - `REQUEST_TIMEOUT_SECONDS = 300`
- 异常类：
  - `CozeConfigError`
  - `CozeUploadError`
  - `CozeWorkflowError`
- 数据类：
  - `UploadedFileData`
- 配置函数：
  - `_get_token()`
  - `_get_workflow_id()`
  - `_auth_headers()`
- API 调用函数：
  - `upload_file()`
  - `run_workflow()`
- Coze 返回解析函数：
  - `_parse_inner_data()`
  - `_log_raw_workflow_response()`
  - `_extract_workflow_result()`
  - `_extract_images()`
  - `_as_image_url()`
  - `_extract_marketing()`

#### `backend/main.py`

`main.py` 不是 Coze API client，但当前生成主流程直接依赖 `coze_client.py`。

直接相关内容：

- imports：
  - `CozeConfigError`
  - `CozeUploadError`
  - `CozeWorkflowError`
  - `UploadedFileData`
  - `run_workflow`
  - `upload_file`
- 生成入口：
  - `create_generate_task()`
  - `get_generate_task()`
  - `generate()`
  - `_run_generate_task()`
- Coze 图片链路处理：
  - `IMAGE_PROXY_SOURCE_HOSTS = {"s.coze.cn"}`
  - `IMAGE_PROXY_FINAL_HOST = "byteimg.com"`
  - `IMAGE_PROXY_FINAL_HOST_SUFFIX = ".byteimg.com"`
  - `_fetch_trusted_image()`
  - `_get_with_trusted_redirects()`
  - `_validate_image_proxy_url()`
  - `_is_byteimg_host()`
  - `_extract_trusted_image_url_from_html()`
  - `_safe_url_for_log()`
- 结果完整性检查：
  - `_is_complete_generation_success()`
- 图片持久化：
  - `_persist_generated_images()`

#### `frontend/app.js` 和 `frontend/app_auth.js`

前端不直接调用 Coze API，但显示文案和错误提示仍知道 Coze 返回字段：

- 依赖 `data.images`
- 依赖 `data.marketing`
- 展示 `execute_id`
- 展示 `usage.input_count/output_count/token_count`
- 错误提示包含 `data1/data2/data3/data4`

#### `frontend/index.html`

结果区域文案仍写有 `Coze 工作流返回内容会显示在这里`。这是展示文本耦合，不影响执行。

#### `.env.example` / `README.md`

记录 Coze 相关环境变量：

- `COZE_TOKEN`
- `COZE_WORKFLOW_ID`

### 环境变量

直接 Coze 相关：

```text
COZE_TOKEN
COZE_WORKFLOW_ID
```

当前本地 `.env` 中存在这两个 key。审查未记录真实值。

间接相关：

```text
RAILWAY_VOLUME_MOUNT_PATH
```

用于保存 Coze 产出的图片到 Railway Volume。

其他运行/鉴权/数据库环境变量：

```text
APP_ENV
APP_HOST
PORT
APP_PORT
LOG_LEVEL
SESSION_SECRET_KEY
SESSION_COOKIE_SECURE
SESSION_MAX_AGE_SECONDS
PASSWORD_HASH_ITERATIONS
APP_DATABASE_PATH
ADMIN_INITIAL_PASSWORD
SHOP001_INITIAL_PASSWORD
```

## D. 当前 Coze 工作流的输入参数

Coze 工作流前置步骤是文件上传：

1. 正面图上传到 Coze 文件 API，得到 `front_file_id`。
2. 背面图上传到 Coze 文件 API，得到 `back_file_id`。
3. 如果没有背面图，后端使用 `front_file_id` 作为 `back_file_id`。

随后调用 workflow/run 的输入参数：

```json
{
  "workflow_id": "{COZE_WORKFLOW_ID}",
  "parameters": {
    "front_image1": "{\"file_id\":\"front_file_id\"}",
    "back_image1": "{\"file_id\":\"back_file_id\"}"
  }
}
```

当前代码没有向 Coze 传入用户 id、模特选择、动作选择、背景选择、Prompt、商品分析字段或营销文案参数。由此可推断：这些 AI 业务能力当前主要隐藏在 Coze 工作流内部完成，FastAPI 只传两张图片文件 id。

## E. 当前 Coze 工作流返回的数据结构

### 1. Coze workflow/run 顶层响应

代码预期顶层是 JSON，至少包含：

```json
{
  "code": 0,
  "data": "... 或 object",
  "execute_id": "...",
  "usage": {
    "input_count": 0,
    "output_count": 0,
    "token_count": 0
  }
}
```

`usage` 如果不存在，后端会补默认值。

### 2. 内层 data

`payload.data` 支持以下几种情况：

- dict
- JSON 字符串
- dict 中再嵌套 `data`
- `data` 字段本身又是 JSON 字符串

最终 `_extract_workflow_result()` 期望拿到一个 dict。

### 3. 四张图片

图片字段固定按以下 key 提取：

```text
data1
data2
data3
data4
```

每个字段支持以下形态：

```text
字符串 URL
JSON 字符串
dict: { "url": "..." }
dict: { "uri": "..." }
dict: { "image_url": "..." }
list: 从列表中取第一个可解析 URL
```

提取后进入 `images` list。后端保存成功后，最终返回前端的不再是 Coze 原始 URL，而是本站 URL：

```json
{
  "images": [
    "/api/generated-images/xxx_1.png",
    "/api/generated-images/xxx_2.png",
    "/api/generated-images/xxx_3.png",
    "/api/generated-images/xxx_4.png"
  ],
  "data1": "/api/generated-images/xxx_1.png",
  "data2": "/api/generated-images/xxx_2.png",
  "data3": "/api/generated-images/xxx_3.png",
  "data4": "/api/generated-images/xxx_4.png"
}
```

### 4. 营销文案

`_extract_marketing()` 的规则：

1. 如果 workflow result 中有 `marketing` 且为 dict，先整体合并。
2. 再把 workflow result 中未被排除且非空的字段放入 `marketing`。

排除字段：

```text
data1
data2
data3
data4
success
content
content_type
data
original_result
type_for_model
marketing
```

也就是说，当前代码不限定营销文案字段名。Coze 工作流返回的其他非空字段都会被当成营销字段。

### 5. 最终返回前端的成功结果

异步任务成功后，`GET /api/generate-task/{task_id}` 返回大致形态：

```json
{
  "success": true,
  "task_id": "...",
  "status": "success",
  "execute_id": "...",
  "images": [
    "/api/generated-images/xxx_1.png",
    "/api/generated-images/xxx_2.png",
    "/api/generated-images/xxx_3.png",
    "/api/generated-images/xxx_4.png"
  ],
  "marketing": {
    "...": "..."
  },
  "usage": {
    "input_count": 0,
    "output_count": 0,
    "token_count": 0
  },
  "data1": "/api/generated-images/xxx_1.png",
  "data2": "/api/generated-images/xxx_2.png",
  "data3": "/api/generated-images/xxx_3.png",
  "data4": "/api/generated-images/xxx_4.png",
  "user": {
    "id": 1,
    "username": "...",
    "remaining_credits": 0,
    "plan": "...",
    "expire_at": "...",
    "status": "active",
    "is_admin": false
  },
  "remaining_credits": 0
}
```

异步任务还会把 `marketing` 内的字段展平到顶层。同步 `/api/generate` 目前没有同样的 `result.update(marketing)`，这是同步旧入口和异步主入口之间的返回形态差异。

## F. 业务逻辑当前所在位置

### FastAPI 后端

当前位于后端的业务能力：

- 路由和页面分发。
- 登录、Session Cookie、鉴权。
- 管理员用户管理。
- 账号状态、到期时间、剩余额度检查。
- 生成任务的内存态管理：pending/running/success/failed。
- 上传文件类型和大小校验。
- 将用户图片上传到 Coze 文件 API。
- 调用 Coze workflow/run。
- 解析 Coze 返回结构。
- 判断结果是否完整。
- 下载 Coze 图片短链 / byteimg 图片。
- 保存图片到 Railway Volume 或本地 storage。
- 通过 `/api/generated-images/{filename}` 提供图片。
- 扣减用户额度。
- 将 Coze 结果转换成前端可显示的结构。

### Coze 工作流

当前代码没有 Coze workflow 内部定义，因此只能基于输入输出推断。

当前位于 Coze 工作流内的业务能力大概率包括：

- 商品/服装图片分析。
- 模特选择。
- 动作选择。
- 背景选择。
- Prompt 拼装。
- 生图。
- 营销文案生成。
- 将结果输出为 `data1` 到 `data4` 和其他营销字段。

关键证据：FastAPI 只把 `front_image1`、`back_image1` 两个 file_id 传给 Coze，没有传其他 AI 决策参数。

### 前端

当前位于前端的业务/展示能力：

- 图片选择和本地预览。
- 基础文件类型校验。
- 登录页和管理员页交互。
- 提交生成任务。
- polling 查询任务状态。
- 显示生成中/失败/成功状态。
- 显示 `execute_id` 和 `usage`。
- 展示 4 张生成图片。
- 将 `marketing` dict 以 key/value 列表展示。
- 显示当前账号、剩余额度、到期时间、账号状态。

前端不直接调用 Coze，也不持有 Coze token。

## G. 以后增加 AI Orchestrator / Provider 层的推荐插入位置

最合适的插入位置是在 `backend/main.py` 的生成任务执行逻辑与 `backend/coze_client.py` 之间。

当前直接调用：

```python
front_file_id = await upload_file(...)
back_file_id = await upload_file(...)
result = await run_workflow(front_file_id, back_file_id)
```

建议未来改成由 Orchestrator 承接：

```python
result = await ai_orchestrator.generate_product_assets(request)
```

其中：

- `main.py` 负责 HTTP、鉴权、额度、上传读取、任务状态、图片持久化、返回前端。
- `ai_orchestrator` 负责“生成一次商品图文结果”的业务编排。
- `providers/coze.py` 作为第一个 provider，内部继续调用现有 `coze_client.py`。
- 后续逐步新增本地模块或其他 provider，用 feature flag / 配置决定某个能力走 Coze 还是走自有后端。

推荐先保持现有 Coze 完整路径不变，把它包成一个 provider：

```text
GenerateProductAssetsRequest
↓
AIOrchestrator
↓
CozeProvider
↓
coze_client.upload_file / coze_client.run_workflow
```

这样第一步只是加层，不改变行为。后续可以逐步把营销文案、商品分析、Prompt 拼装等模块从 CozeProvider 前移到 Orchestrator 或 domain services。

不建议把 Orchestrator 插在前端，也不建议直接在 `coze_client.py` 内扩展所有新 AI 能力。`coze_client.py` 应逐步收缩成“Coze API 适配器”。

## H. 建议的新目录结构（暂时不要创建）

建议未来新增结构如下：

```text
backend
├── ai
│   ├── __init__.py
│   ├── orchestrator.py
│   ├── schemas.py
│   ├── config.py
│   ├── providers
│   │   ├── __init__.py
│   │   ├── base.py
│   │   └── coze.py
│   ├── modules
│   │   ├── __init__.py
│   │   ├── product_analysis.py
│   │   ├── model_selection.py
│   │   ├── pose_selection.py
│   │   ├── background_selection.py
│   │   ├── prompt_builder.py
│   │   └── marketing_copy.py
│   └── contracts
│       ├── __init__.py
│       └── generation_result.py
├── coze_client.py
├── main.py
├── auth.py
└── database.py
```

建议的职责：

- `backend/ai/schemas.py`：定义后端内部稳定输入输出 DTO，例如 `GenerationRequest`、`GenerationResult`、`GeneratedImageRef`、`MarketingCopy`。
- `backend/ai/orchestrator.py`：编排各 AI 能力，决定哪些能力走 Coze、哪些能力走自有后端。
- `backend/ai/providers/base.py`：定义 provider 接口。
- `backend/ai/providers/coze.py`：封装当前 Coze 全流程，第一阶段完全复用现有 `coze_client.py`。
- `backend/ai/modules/*`：逐步迁移出的自有能力。每个模块迁移时保留 Coze fallback。
- `backend/ai/config.py`：feature flags，例如：

```text
AI_PROVIDER=coze
COPY_PROVIDER=coze|local
PROMPT_PROVIDER=coze|local
MODEL_SELECTION_PROVIDER=coze|local
IMAGE_PROVIDER=coze
```

## I. 当前代码中强耦合 Coze 的位置

### 1. `main.py` 直接调用 `upload_file()` 和 `run_workflow()`

位置：

- `backend/main.py:generate()`
- `backend/main.py:_run_generate_task()`

影响：HTTP 层和 Coze provider 绑定。以后增加新 provider 时，容易在两个生成入口重复改逻辑。

建议：未来把这段移入 Orchestrator，`main.py` 只调用稳定的内部生成服务。

### 2. Coze 工作流输入名硬编码

位置：

- `backend/coze_client.py:run_workflow()`

硬编码：

```text
front_image1
back_image1
```

影响：后端内部没有稳定的“生成请求模型”，而是直接使用 Coze workflow 参数名。

建议：Orchestrator 内使用后端自己的字段名，例如 `front_image`、`back_image`；只在 CozeProvider 内映射为 `front_image1/back_image1`。

### 3. 图片字段 `data1` 到 `data4` 硬编码

位置：

- `backend/coze_client.py:_extract_images()`
- `backend/coze_client.py:_log_raw_workflow_response()`
- `backend/main.py` 保存后重新写入 `data1` 到 `data4`
- `frontend/app.js` 和 `frontend/app_auth.js` 的错误提示

影响：前后端都知道 Coze 风格的 `data1` 到 `data4`。未来换 provider 时，如果 provider 返回 `images`，仍需要兼容旧字段。

建议：内部 contract 以 `images: list[GeneratedImage]` 为主。`data1` 到 `data4` 暂时作为兼容字段保留在 API response adapter。

### 4. 营销文案通过“排除字段法”提取

位置：

- `backend/coze_client.py:_extract_marketing()`

影响：只要 Coze 返回新增非空字段，就会被当成营销字段；这使“营销文案”和“其他元数据”边界不稳定。

建议：未来定义明确的 `MarketingCopy` schema。迁移早期仍可保留 `extra_fields`，但不要让所有未知字段自动变成营销文案。

### 5. 完整性判断要求 Coze 返回 marketing 非空

位置：

- `backend/main.py:_is_complete_generation_success()`

影响：当前“一次生成成功”的定义绑定为“4 张图 + 营销文案”。如果以后先迁移营销文案或让文案失败 fallback，会影响成功判定。

建议：Orchestrator 内把图片生成、营销文案生成拆成可独立判定的步骤，并明确哪些失败应该整体失败，哪些可 fallback。

### 6. Coze 图片 URL 链路处理写在 `main.py`

位置：

- `IMAGE_PROXY_SOURCE_HOSTS = {"s.coze.cn"}`
- `_fetch_trusted_image()`
- `_validate_image_proxy_url()`
- `_extract_trusted_image_url_from_html()`

影响：图片持久化服务与 Coze/byteimg 域名细节耦合。

建议：未来拆成 provider-aware 的 image resolver，例如 `CozeImageResolver`，但图片保存接口可继续保持通用。

### 7. 异步主入口和同步旧入口存在重复流程

位置：

- `backend/main.py:generate()`
- `backend/main.py:_run_generate_task()`

影响：未来改 provider 或 Orchestrator 时可能漏改其中一个入口。并且当前异步入口会展平 `marketing` 到顶层，同步入口不会，返回结构已有差异。

建议：未来让两个入口复用同一个内部 service。即使同步入口只是兼容，也应调用同一 Orchestrator。

### 8. 错误类型和用户提示仍暴露 Coze 语义

位置：

- `CozeUploadError`
- `CozeWorkflowError`
- `CozeConfigError`
- 前端部分提示提到“工作流没有返回 data1、data2、data3、data4”

影响：未来不是 Coze 失败时，错误分类仍叫 Coze，会造成排查混乱。

建议：Orchestrator 对外抛出通用错误，例如 `ProviderUploadError`、`GenerationProviderError`、`GenerationConfigError`；CozeProvider 内部再映射 Coze-specific error。

## 渐进式迁移建议

建议迁移顺序：

1. 新增 Orchestrator 和 Provider 接口，但默认 provider 仍然 100% 调用 Coze。
2. 建立稳定内部 contract：输入图片、输出图片列表、营销文案、usage、provider metadata。
3. 把 `data1` 到 `data4`、Coze `marketing` 的适配留在 CozeProvider 或 response adapter。
4. 先迁移“营销文案”，但保留 Coze 文案 fallback。
5. 再迁移商品分析、模特选择、动作选择、背景选择、Prompt 拼装。
6. 生图 provider 最后迁移。

第一步最小风险目标不是替换 Coze，而是把当前 Coze 全流程包进 provider，使后续每次迁移都有回滚点。

## 审查结论

当前项目已经具备清晰的 FastAPI 前端/后端分层，但“生成业务编排”仍直接写在 `main.py` 中，并直接调用 Coze client。Coze 工作流目前承担了绝大多数 AI 决策和生成能力。后续最安全的迁移方式是在 `main.py` 和 `coze_client.py` 之间新增 AI Orchestrator / Provider 层，先让 CozeProvider 完整复刻当前行为，再逐模块替换。

