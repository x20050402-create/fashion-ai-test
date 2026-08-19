# Gemini Vision Migration Plan

审查日期：2026-08-19

审查对象：`D:\AI服装电商智能生成助手\测试网站`

目标：准备将 Coze 内部“服装分析师”能力迁移到 Gemini 3.7 Flash。

本次范围：只读审计 + 迁移设计。未修改生产代码、Coze workflow、Prompt、数据库、TOS、前端、环境变量；未 commit、未 deploy。

## 0. 依据与边界

本地可审计材料：

- `backend/coze_client.py`
- `backend/ai/schemas.py`
- `backend/ai/orchestrator.py`
- `backend/ai/providers/coze.py`
- `backend/main.py`
- `COZE_MIGRATION_AUDIT.md`
- `COZE_MIGRATION_STAGE_1_REPORT.md`
- `COZE_MIGRATION_STAGE_2_READINESS.md`
- `STAGE_2_5_PLAN.md`
- `STAGE_2_8_PLAN.md`

重要边界：

- 当前仓库没有 Coze workflow 导出 JSON。
- 当前仓库没有 Coze 运行日志样例。
- 当前本地 `data/app.db` 没有 `generations` 表，不能从历史生成记录补全 Coze 实际返回字段。
- 因此，“Coze 服装分析师完整输出字段”无法仅靠本地代码完整确认；当前只能确认 FastAPI 实际能看到的 Coze 最终输出字段，以及当前代码未暴露服装分析师内部字段。

官方能力参考：

- Google Gemini API models 文档列出 `gemini-3.7-flash` 为 Gemini 3 stable Flash endpoint。
- Gemini 支持结构化输出，可按 JSON Schema 约束返回。
- Gemini 支持图片理解，图片可通过 Files API、inline base64 等方式传入；官方文档说明 PNG/JPEG/WEBP/HEIC/HEIF 为支持的图片 MIME 类型。

参考链接：

- https://ai.google.dev/gemini-api/docs/models
- https://ai.google.dev/gemini-api/docs/structured-output
- https://ai.google.dev/gemini-api/docs/image-understanding

## 1. 当前 Coze 服装分析师输出字段审计

### 1.1 当前 FastAPI 可见的 Coze 最终输出

`backend/coze_client.py:154` `run_workflow(front_file_id, back_file_id)` 调用 Coze workflow。

请求参数只有：

```json
{
  "front_image1": "{\"file_id\":\"front_file_id\"}",
  "back_image1": "{\"file_id\":\"back_file_id\"}"
}
```

当前代码没有向 Coze 传入商品分析、商品策划、商品档案、用户画像、模特、动作、背景或 prompt 参数。

Coze 顶层响应中，当前代码实际使用：

- `code`
- `data`
- `execute_id`
- `usage`

`payload.data` 会被 `_parse_inner_data()` 和 `_extract_workflow_result()` 解析成 `workflow_result`。

`workflow_result` 当前实际识别：

- `data1`
- `data2`
- `data3`
- `data4`
- `marketing`
- 其他未被排除的非空字段

图片字段：

- `_extract_images()` 只从 `data1` 到 `data4` 提取图片 URL。
- 每个 `dataN` 支持 string、JSON string、dict `{url|uri|image_url}`、list 中第一个可解析 URL。

营销字段：

- `_extract_marketing()` 先合并 `workflow_result["marketing"]` dict。
- 再将 workflow_result 顶层中未被排除的非空字段加入 marketing。

当前排除字段：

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

因此，FastAPI 当前能确认的 Coze 最终输出字段集合是：

```text
data1
data2
data3
data4
marketing
usage
execute_id
以及若干未知营销字段
```

历史保存时当前明确关心的文案字段：

```text
xiaohongshu_titles
xiaohongshu_content
wechat_copy
```

同时支持中文 alias：

```text
小红书标题
小红书标题列表
小红书正文
小红书文案
朋友圈文案
微信朋友圈文案
```

### 1.2 当前无法确认的 Coze 服装分析师内部字段

全项目搜索以下关键词：

```text
fashion_analysis
product_analysis
garment_lock
selling_points
product_strategy
style_tags
target_user
design_details
服装分析师
商品策划师
商品档案生成器
```

结论：

- 生产代码中没有 `fashion_analysis`。
- 生产代码中没有 `product_analysis`、`garment_lock`、`selling_points`、`product_strategy`、`style_tags`、`design_details`。
- `target_user` 只出现在后台用户管理变量名里，不是商品分析字段。
- 文档中只提到未来建议目录 `product_analysis.py`，不是当前可执行模块。
- 本地没有 Coze workflow 内部节点定义，因此不能确认“服装分析师”的内部完整输出字段。

### 1.3 本次迁移必须补做的 Coze 控制台审计

进入 Coze 后需要人工确认：

1. “服装分析师”节点类型：LLM 节点、图片理解节点、多模态节点，还是组合节点。
2. 节点输出变量名。
3. 节点输出是否是结构化 JSON，还是自然语言文本。
4. 商品策划师引用了哪些变量。
5. 商品档案生成器引用了哪些变量。
6. 后续生图 prompt 节点是否直接引用服装分析师变量。
7. 结束节点当前是否输出过任何中间分析字段。

建议在 Coze 控制台导出或记录一份变量依赖表：

```text
source_node
source_field
target_node
target_input
required_or_optional
example_value
```

## 2. 商品策划师、商品档案生成器依赖字段

### 2.1 代码审计结论

当前 FastAPI 代码中不存在“商品策划师”和“商品档案生成器”模块。

因此，本地代码层面不能找出它们的真实依赖字段。它们应位于 Coze workflow 内部，当前需要从 Coze 控制台确认。

### 2.2 迁移设计所需的最小依赖字段

为替换“服装分析师”而不重构下游节点，Gemini Vision Provider 输出必须至少覆盖以下依赖面。

商品策划师建议依赖：

- `garment_lock.product_category`
- `garment_lock.item_type`
- `garment_lock.gender_presentation`
- `garment_lock.season`
- `garment_lock.fit`
- `garment_lock.silhouette`
- `visual_features.colors`
- `visual_features.materials`
- `visual_features.patterns`
- `design_details`
- `style_tags`
- `selling_points`
- `target_user`
- `product_strategy.positioning`
- `product_strategy.occasions`
- `product_strategy.price_tier`
- `product_strategy.copy_angles`
- `confidence`
- `warnings`

商品档案生成器建议依赖：

- `garment_lock` 全量
- `visual_features` 全量
- `front_back_consistency`
- `design_details`
- `construction_details`
- `product_profile.category_path`
- `product_profile.attributes`
- `product_profile.search_keywords`
- `product_profile.title_base`
- `image_generation_constraints.preserve`
- `image_generation_constraints.avoid`
- `confidence`
- `warnings`

如果 Coze 控制台发现下游节点只依赖自然语言摘要，也应保留上述结构化字段，再额外提供一个 `analysis_summary_for_coze` 文本字段作为兼容输入。

## 3. Gemini Vision Provider 输出 Schema

建议 schema 名称：`FashionAnalysis`

设计原则：

- 输出是后端内部稳定 contract，不使用 Coze 节点名。
- JSON Schema 必须强约束，禁止模型返回 Markdown。
- 字段要覆盖商品策划、商品档案、生图保真和营销文案四类下游需求。
- 对不确定识别必须显式写入 `warnings` 和 `confidence`，不要让模型编造。
- TOS、图片持久化、数据库、前端不属于此 schema。

建议 JSON Schema：

```json
{
  "type": "object",
  "required": [
    "schema_version",
    "garment_lock",
    "visual_features",
    "design_details",
    "style_tags",
    "selling_points",
    "target_user",
    "product_strategy",
    "product_profile",
    "image_generation_constraints",
    "confidence",
    "warnings"
  ],
  "properties": {
    "schema_version": {
      "type": "string",
      "enum": ["fashion_analysis.v1"]
    },
    "input_observation": {
      "type": "object",
      "required": ["front_image_used", "back_image_used", "image_quality"],
      "properties": {
        "front_image_used": {"type": "boolean"},
        "back_image_used": {"type": "boolean"},
        "image_quality": {
          "type": "object",
          "required": ["front", "back"],
          "properties": {
            "front": {"type": "string"},
            "back": {"type": "string"}
          }
        }
      }
    },
    "garment_lock": {
      "type": "object",
      "required": [
        "product_category",
        "item_type",
        "gender_presentation",
        "season",
        "fit",
        "silhouette",
        "length",
        "neckline",
        "sleeve",
        "closure",
        "must_preserve"
      ],
      "properties": {
        "product_category": {"type": "string"},
        "item_type": {"type": "string"},
        "gender_presentation": {"type": "string"},
        "season": {"type": "array", "items": {"type": "string"}},
        "fit": {"type": "string"},
        "silhouette": {"type": "string"},
        "length": {"type": "string"},
        "neckline": {"type": "string"},
        "collar": {"type": "string"},
        "sleeve": {"type": "string"},
        "waist": {"type": "string"},
        "closure": {"type": "string"},
        "hem": {"type": "string"},
        "pockets": {"type": "string"},
        "hood": {"type": "string"},
        "lining": {"type": "string"},
        "must_preserve": {"type": "array", "items": {"type": "string"}}
      }
    },
    "visual_features": {
      "type": "object",
      "required": ["colors", "materials", "patterns", "texture", "brand_logo_visible"],
      "properties": {
        "colors": {
          "type": "object",
          "required": ["primary", "secondary", "accent"],
          "properties": {
            "primary": {"type": "array", "items": {"type": "string"}},
            "secondary": {"type": "array", "items": {"type": "string"}},
            "accent": {"type": "array", "items": {"type": "string"}}
          }
        },
        "materials": {"type": "array", "items": {"type": "string"}},
        "patterns": {"type": "array", "items": {"type": "string"}},
        "texture": {"type": "array", "items": {"type": "string"}},
        "brand_logo_visible": {"type": "boolean"}
      }
    },
    "design_details": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["name", "location", "description", "importance"],
        "properties": {
          "name": {"type": "string"},
          "location": {"type": "string"},
          "description": {"type": "string"},
          "importance": {"type": "string", "enum": ["high", "medium", "low"]}
        }
      }
    },
    "construction_details": {
      "type": "array",
      "items": {"type": "string"}
    },
    "front_back_consistency": {
      "type": "object",
      "properties": {
        "consistent": {"type": "boolean"},
        "back_specific_details": {"type": "array", "items": {"type": "string"}},
        "conflicts": {"type": "array", "items": {"type": "string"}}
      }
    },
    "style_tags": {
      "type": "array",
      "items": {"type": "string"}
    },
    "selling_points": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["point", "evidence", "marketing_angle"],
        "properties": {
          "point": {"type": "string"},
          "evidence": {"type": "string"},
          "marketing_angle": {"type": "string"}
        }
      }
    },
    "target_user": {
      "type": "object",
      "required": ["gender", "age_range", "lifestyle", "scenarios"],
      "properties": {
        "gender": {"type": "string"},
        "age_range": {"type": "string"},
        "lifestyle": {"type": "array", "items": {"type": "string"}},
        "scenarios": {"type": "array", "items": {"type": "string"}}
      }
    },
    "product_strategy": {
      "type": "object",
      "required": ["positioning", "occasions", "price_tier", "copy_angles"],
      "properties": {
        "positioning": {"type": "string"},
        "occasions": {"type": "array", "items": {"type": "string"}},
        "price_tier": {"type": "string"},
        "copy_angles": {"type": "array", "items": {"type": "string"}}
      }
    },
    "product_profile": {
      "type": "object",
      "required": ["title_base", "category_path", "attributes", "search_keywords"],
      "properties": {
        "title_base": {"type": "string"},
        "category_path": {"type": "array", "items": {"type": "string"}},
        "attributes": {
          "type": "object",
          "additionalProperties": {"type": "string"}
        },
        "search_keywords": {"type": "array", "items": {"type": "string"}}
      }
    },
    "image_generation_constraints": {
      "type": "object",
      "required": ["preserve", "avoid", "ambiguities"],
      "properties": {
        "preserve": {"type": "array", "items": {"type": "string"}},
        "avoid": {"type": "array", "items": {"type": "string"}},
        "ambiguities": {"type": "array", "items": {"type": "string"}}
      }
    },
    "analysis_summary_for_coze": {
      "type": "string"
    },
    "confidence": {
      "type": "object",
      "required": ["overall", "category", "material", "color", "details"],
      "properties": {
        "overall": {"type": "number"},
        "category": {"type": "number"},
        "material": {"type": "number"},
        "color": {"type": "number"},
        "details": {"type": "number"}
      }
    },
    "warnings": {
      "type": "array",
      "items": {"type": "string"}
    }
  }
}
```

建议内部 Python 类型：

```text
FashionAnalysis
GarmentLock
VisualFeatures
DesignDetail
SellingPoint
TargetUser
ProductStrategySeed
ProductProfileSeed
ImageGenerationConstraints
AnalysisConfidence
```

字段设计说明：

- `garment_lock`：供生图 prompt 和商品档案保真使用，避免模型换款。
- `visual_features`：供商品档案生成器结构化写属性。
- `design_details`：供商品策划师提炼卖点，也供生图约束保留细节。
- `selling_points`：供营销文案和商品策划直接消费。
- `target_user`：供营销文案、商品定位和商品策划使用。
- `product_strategy`：不是完整策划结果，而是视觉分析给策划师的 seed。
- `product_profile`：不是最终商品档案，而是档案生成器可消费的结构化 seed。
- `image_generation_constraints`：供 Coze 里现有生图链路继续约束商品一致性。
- `analysis_summary_for_coze`：兼容 Coze 节点难以读取深层 JSON 的情况。

## 4. `backend/ai/providers/gemini_vision.py` 文件结构设计

本阶段不创建文件。建议未来文件结构如下：

```text
backend/ai/providers/gemini_vision.py

Imports
  - base64 / json / logging / time
  - dataclasses or pydantic models from backend.ai.schemas
  - google genai SDK

Constants
  - DEFAULT_GEMINI_VISION_MODEL = "gemini-3.7-flash"
  - REQUEST_TIMEOUT_SECONDS
  - INLINE_IMAGE_MAX_TOTAL_BYTES
  - FASHION_ANALYSIS_SCHEMA_VERSION = "fashion_analysis.v1"

Exceptions
  - GeminiVisionConfigError
  - GeminiVisionRequestError
  - GeminiVisionSchemaError

Class
  - GeminiVisionProvider

Public methods
  - async analyze_product(request: GenerationRequest) -> FashionAnalysis

Private methods
  - _get_api_key()
  - _get_model_name()
  - _build_client()
  - _build_prompt()
  - _build_response_schema()
  - _build_input_parts(request)
  - _image_part_from_generation_input(image)
  - _should_use_files_api(request)
  - _call_gemini(input_parts, response_schema)
  - _parse_json_response(response)
  - _validate_analysis(payload)
  - _normalize_analysis(analysis)
  - _usage_from_response(response)
  - _provider_metadata(response)
```

建议职责边界：

- `gemini_vision.py` 只负责视觉分析。
- 不调用 Coze。
- 不上传 TOS。
- 不生成图片。
- 不生成营销文案。
- 不扣额度。
- 不写数据库。
- 不修改 API response。

输入设计：

- 复用 `GenerationRequest.front_image` 和 `GenerationRequest.back_image`。
- 因当前上传限制是单图最大 15MB，两张图可能超过 Gemini inline 总请求大小限制；因此 provider 应优先设计 Files API 路径，或在总字节数低于阈值时才用 inline base64。

输出设计：

- 返回 `FashionAnalysis` typed object。
- `provider_metadata` 应记录：
  - `analysis_provider = "gemini"`
  - `analysis_model = "gemini-3.7-flash"`
  - `analysis_schema_version = "fashion_analysis.v1"`
  - `analysis_latency_seconds`
  - `usage`
  - `fallback_used = false`

未来配置建议：

```text
FASHION_ANALYSIS_PROVIDER=coze|gemini
GEMINI_API_KEY=...
GEMINI_VISION_MODEL=gemini-3.7-flash
GEMINI_VISION_TIMEOUT_SECONDS=...
```

## 5. Coze workflow 需要新增的输入参数

目标状态：服装分析师由 FastAPI/Gemini 完成，Coze 继续承担商品策划师、商品档案生成器、Prompt 拼装、生图和/或营销 fallback。

当前 Coze workflow 输入保留：

```text
front_image1
back_image1
```

建议新增输入：

```text
fashion_analysis
analysis_schema_version
analysis_provider
analysis_model
analysis_confidence
analysis_warnings
```

如果 Coze 内部节点读取深层 JSON 不方便，建议额外新增展开输入：

```text
garment_lock
visual_features
design_details
style_tags
selling_points
target_user
product_strategy_seed
product_profile_seed
image_generation_constraints
analysis_summary_for_coze
```

参数类型建议：

- Coze workflow 入参统一传 JSON string，延续当前 `front_image1/back_image1` 传 JSON string 的模式。
- `fashion_analysis` 是完整 JSON string。
- 展开输入也是 JSON string，避免 Coze 节点因数组/object 类型兼容问题失败。
- `analysis_schema_version`、`analysis_provider`、`analysis_model` 可以是普通 string。

最小新增方案：

```text
fashion_analysis
analysis_schema_version
analysis_provider
analysis_model
```

稳妥新增方案：

```text
fashion_analysis
garment_lock
visual_features
design_details
style_tags
selling_points
target_user
product_strategy_seed
product_profile_seed
image_generation_constraints
analysis_summary_for_coze
analysis_schema_version
analysis_provider
analysis_model
analysis_confidence
analysis_warnings
```

推荐采用稳妥新增方案，但在 Coze 内部只选下游实际需要的字段引用。这样迁移时更容易把原“服装分析师”输出变量映射到新输入变量。

Coze 内部改造建议：

1. 不删除原服装分析师节点，先保留 fallback。
2. 新增“外部服装分析输入解析/适配”节点。
3. 商品策划师和商品档案生成器先接入适配节点输出。
4. 设置 fallback：如果 `analysis_provider != "gemini"` 或 `fashion_analysis` 为空，则使用原服装分析师节点输出。
5. 生图节点继续保留原图片输入 `front_image1/back_image1`，不要只依赖文字分析。

## 6. 后端迁移路径设计

### 6.1 Phase 0：只读核验

需要从 Coze 控制台补齐：

- 服装分析师真实输出字段。
- 商品策划师真实依赖字段。
- 商品档案生成器真实依赖字段。
- 生图 prompt 是否依赖服装分析师输出。

产物：

```text
COZE_ANALYST_DEPENDENCY_MAP.md
```

### 6.2 Phase 1：新增内部 schema，不改默认行为

建议修改：

- `backend/ai/schemas.py`
- 可选新文件 `backend/ai/product_analysis_schemas.py`

新增：

- `FashionAnalysis`
- `FashionAnalysisResult`
- `AnalysisProviderMetadata`

默认仍走 Coze，不调用 Gemini。

### 6.3 Phase 2：新增 Gemini Vision Provider，shadow mode

建议新增：

- `backend/ai/providers/gemini_vision.py`

配置：

```text
FASHION_ANALYSIS_PROVIDER=coze|gemini|shadow
```

shadow 模式：

- 继续使用 Coze 全流程生成。
- 后台同时调用 Gemini Vision。
- 不把 Gemini 结果传给 Coze。
- 只记录结构化结果和错误摘要。

目的：

- 验证 Gemini schema 稳定性。
- 对比 Coze 服装分析师输出。
- 发现图片质量、字段缺失、中文品类识别等问题。

### 6.4 Phase 3：Coze 接入外部 fashion_analysis

后端：

- `CozeProvider` 在调用 `run_workflow()` 前先拿到 `FashionAnalysis`。
- `coze_client.run_workflow()` 增加可选参数 `fashion_analysis_payload`。
- 调用 Coze 时新增 workflow parameters。

Coze：

- 新增输入参数。
- 下游节点改为读取外部分析输入。
- 原服装分析师保留 fallback。

### 6.5 Phase 4：灰度启用 Gemini

配置：

```text
FASHION_ANALYSIS_PROVIDER=gemini
FASHION_ANALYSIS_FALLBACK=coze
```

行为：

- Gemini 成功：Coze 使用 Gemini 分析结果。
- Gemini 失败：Coze 使用原服装分析师。
- Gemini schema 校验失败：fallback 到 Coze。
- Gemini 低置信度：可按阈值 fallback 到 Coze。

### 6.6 Phase 5：稳定后移除 Coze 服装分析师依赖

只有在生产监控稳定后再考虑：

- 停用 Coze 服装分析师。
- 删除 Coze fallback。
- 将商品策划师/档案生成器继续后端化。

不建议本阶段完成。

## 7. 回滚设计

推荐配置：

```text
FASHION_ANALYSIS_PROVIDER=coze|gemini|shadow
FASHION_ANALYSIS_FALLBACK=coze
```

回滚方式：

- 设置 `FASHION_ANALYSIS_PROVIDER=coze`。
- Coze workflow 继续使用原服装分析师节点。
- 后端不调用 Gemini。
- TOS、图片持久化、前端、数据库不受影响。

必须记录：

```text
analysis_provider
analysis_model
analysis_schema_version
analysis_fallback_used
analysis_error
analysis_confidence
```

不要把这些元数据混入 `marketing`，避免前端当作营销文案展示。

## 8. 风险

1. 当前没有 Coze workflow 导出，无法确认真实服装分析师字段。
2. 如果 Coze 下游节点依赖自然语言风格，而不是结构化字段，Gemini 输出即使结构完整，也可能改变策划/生图效果。
3. 当前 `_extract_marketing()` 是排除字段法，任何新增非空字段都可能被归入 marketing；后续新增分析字段时必须显式隔离。
4. Gemini 两张图 inline 可能超过请求大小限制，应设计 Files API 或阈值切换。
5. 商品分析迁移会影响生图保真，比单独营销文案迁移风险更高。
6. Gemini 与 Coze 服装分析师的品类/材质判断可能不一致，需要 shadow 对比样本。
7. 如果 Coze workflow 只接受字符串输入，JSON object 需要明确 stringify。
8. 如果 FastAPI 先调用 Gemini 再调用 Coze，整体延迟会增加一次视觉模型调用。

## 9. 不允许修改范围

本迁移阶段仍应禁止：

- TOS 存储代码。
- 图片持久化流程。
- 额度扣减逻辑。
- 账号系统。
- 数据库 schema，除非另开元数据存储需求。
- 前端展示逻辑。
- 生图 provider。
- Seedream / 图片生成相关 prompt。
- Railway 配置和生产环境变量实际值。

## 10. 本次结论

1. 当前代码层面无法完整审计 Coze 服装分析师内部输出字段；只能确认 FastAPI 当前看到 `data1` 到 `data4`、`marketing`、`usage`、`execute_id` 等最终字段。
2. 商品策划师和商品档案生成器不在本地生产代码中，真实依赖字段必须从 Coze workflow 控制台核验。
3. Gemini Vision Provider 应输出 `FashionAnalysis` 结构化 schema，覆盖 `garment_lock`、`visual_features`、`design_details`、`style_tags`、`selling_points`、`target_user`、`product_strategy`、`product_profile`、`image_generation_constraints`。
4. `backend/ai/providers/gemini_vision.py` 应是独立视觉分析 provider，不碰 Coze、TOS、图片持久化、数据库和前端。
5. Coze workflow 最小新增输入是 `fashion_analysis` 加 provider/schema metadata；稳妥方案是同时传入展开后的关键 section。
6. 推荐先 shadow mode 对比，再让 Coze 下游节点读取外部分析，并保留原 Coze 服装分析师 fallback。

