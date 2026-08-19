# Gemini Vision Stage 1 Report

完成日期：2026-08-19

目标：建立独立 Gemini Vision Provider，用于未来替代 Coze workflow 内部“服装分析师”。本阶段未接入生产生成链路。

## 1. 新增/修改文件

新增：

- `backend/ai/providers/gemini_vision.py`
- `scripts/gemini_vision_test.py`
- `tests/test_gemini_vision_provider.py`
- `GEMINI_VISION_STAGE_1_REPORT.md`

修改：

- `backend/ai/schemas.py`
- `backend/ai/config.py`

未修改：

- `backend/main.py`
- `backend/coze_client.py`
- `backend/ai/orchestrator.py`
- `backend/ai/providers/coze.py`
- `backend/image_storage.py`
- `backend/database.py`
- `frontend/*`
- `requirements.txt`
- Railway / TOS / Coze workflow / Seedream / 生图 Prompt

## 2. FashionAnalysis Schema

在 `backend/ai/schemas.py` 中新增：

```text
FashionAnalysis
FashionAnalysisSchemaError
FASHION_ANALYSIS_FIELDS
```

严格字段为人工审计确认的 11 个字段：

```text
fashion_analysis: str
silhouette_observation: str
neckline_observation: str
garment_length_observation: str
hem_observation: str
pattern_observation: str
fabric_visual_observation: str
design_detail_observation: str
proportion_observation: str
product_type: str
style_tags: list[str]
```

校验规则：

- 必须是 object。
- 11 个字段必须全部存在。
- 不允许额外字段。
- 除 `style_tags` 外全部必须是 string。
- `style_tags` 必须是 string array。

本阶段没有增加：

```text
color
garment_lock
model_fit_tags
pose_fit_tags
shooting_scene_tags
front_structure
back_structure
```

## 3. Gemini API 调用方式

新增 `backend/ai/providers/gemini_vision.py`。

Provider 使用 Gemini REST `generateContent` 调用：

```text
POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
```

默认 model：

```text
gemini-3.7-flash
```

结构化输出方式：

- `generationConfig.responseMimeType = "application/json"`
- `generationConfig.responseSchema` 明确声明 11 个字段
- 本地 `FashionAnalysis.from_dict()` 再做最终严格校验

本阶段未新增 SDK 依赖，继续复用现有 `httpx`。

## 4. 图片如何传入

Gemini Vision Provider 复用现有：

```text
GenerationImageInput
```

输入：

- `front_image` 必填
- `back_image` 可选

图片来源设计：

- 使用用户原始上传图。
- 不使用 AI 生成结果。
- 不经过 TOS。
- 不新增上传系统。

图片编码：

- 当前实现使用 Gemini REST inline image part。
- 将 `GenerationImageInput.data` base64 编码后传入 `inlineData.data`。
- MIME 使用 `GenerationImageInput.content_type`。

支持内容类型：

```text
image/jpeg
image/png
image/webp
```

Provider 会在调用 Gemini 前用 Pillow 校验图片 bytes。

## 5. Prompt 设计

Prompt 强调：

- 这是女装电商商品分析。
- 只分析服装本身，不分析人物。
- 优先真实和保守，不追求复杂。
- 禁止 Markdown、代码块、额外解释。
- 必须返回 11 字段 JSON。
- `style_tags` 必须是 string array。
- 没有背面图时，不允许编造背面结构。

Prompt 明确禁止：

- 猜测未知材质成分
- 猜测品牌
- 猜测价格
- 猜测看不清的设计
- 把模特身体特征当服装特征
- 因拍摄光线随意改变商品颜色
- 无背面图时编造背面结构

## 6. 错误处理

新增错误类型：

```text
GeminiVisionError
GeminiVisionConfigError
GeminiVisionInputError
GeminiVisionRequestError
FashionAnalysisSchemaError
```

覆盖场景：

- 缺少 `GEMINI_API_KEY`
- 缺少 model
- 正面图为空
- 不支持的 MIME
- 无效图片 bytes
- HTTP timeout
- HTTP request error
- Gemini HTTP 4xx/5xx
- Gemini response 不是 JSON
- Gemini text 不是 JSON
- 缺字段
- 字段类型错误
- `style_tags` 不是 string array
- 存在额外字段

Provider 记录诊断信息：

```text
elapsed_seconds
http_status
json_parse_success
fields_present
raw_error_type
model
```

这些诊断只属于独立 Provider，不进入生产生成任务。

## 7. 测试结果

已完成自动化测试：

```text
python -m unittest tests.test_gemini_vision_provider -v
```

结果：

```text
Ran 10 tests in 0.107s
OK
```

覆盖：

1. 单张正面图 JPG
2. 正面 + 背面 PNG
3. WebP 输入
4. 无效图片
5. Gemini API timeout
6. 非 JSON response text
7. 缺字段
8. `style_tags` 类型错误
9. 额外字段拒绝
10. 请求体使用 structured output 和 inline image

额外验证：

```text
python -m py_compile backend\ai\schemas.py backend\ai\config.py backend\ai\providers\gemini_vision.py scripts\gemini_vision_test.py tests\test_gemini_vision_provider.py
```

结果：通过。

生产 app 最小健康检查：

```text
python -c "from fastapi.testclient import TestClient; from backend.main import app; client=TestClient(app); response=client.get('/api/health'); print(response.status_code, response.json())"
```

结果：

```text
200 {'success': True, 'status': 'ok'}
```

该检查只访问 `/api/health`，未触发 Coze、生图、TOS、数据库写入或额度扣减。

## 8. 平均/单次测试耗时

自动化测试使用 `httpx.MockTransport`，没有真实调用 Gemini API。

最终单元测试耗时：

```text
10 tests / 0.107s
```

平均单测耗时约：

```text
0.0107s
```

真实 Gemini API 延迟本阶段未测量，因为本阶段不使用生产环境变量、不触发外部模型费用、不接入正式生成链路。

## 9. 环境变量

新增设计：

```text
VISION_PROVIDER=coze|gemini
GEMINI_API_KEY=...
GEMINI_VISION_MODEL=gemini-3.7-flash
GEMINI_VISION_TIMEOUT_SECONDS=120
```

默认行为：

```text
VISION_PROVIDER=coze
GEMINI_VISION_MODEL=gemini-3.7-flash
GEMINI_VISION_TIMEOUT_SECONDS=120
```

本阶段没有修改 Railway 实际环境变量。

API Key 未写入代码。

## 10. 是否影响现有生产链路

不影响。

原因：

- `AI_GENERATION_PROVIDER` 默认仍为 `coze`。
- `VISION_PROVIDER` 默认设计为 `coze`。
- `AIOrchestrator` 没有改为调用 Gemini。
- `CozeProvider` 没有改。
- `coze_client.run_workflow()` 没有改。
- `/api/generate-task` 行为没有改。
- TOS、数据库、前端、额度系统没有改。

当前 Gemini Provider 只能通过独立脚本或单元测试调用。

独立测试脚本：

```text
python scripts/gemini_vision_test.py --front-image path\to\front.jpg --back-image path\to\back.png
```

脚本只调用 `GeminiVisionProvider`，不会调用 Coze、生图、Seedream、TOS、额度或数据库。

## 11. Checkpoint Commit

```text
acc1b23b367c14dfe7758f946392bc62ca154594
```

Commit message：

```text
chore: checkpoint before gemini vision provider
```

## 12. Stage Commit

```text
9c1a27e4ca25489727f01f4d3ef15c1f78beb7c6
```

Commit message：

```text
feat: add gemini vision provider
```

## 13. Git Status

实现 commit 后、生成本报告前：

```text
clean
```

本报告生成后将作为文档 commit 单独提交，最终状态以完成回复中的 git status 为准。

