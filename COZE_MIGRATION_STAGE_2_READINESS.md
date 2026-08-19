# COZE Migration Stage 2 Readiness Audit

审查日期：2026-08-19

审查对象：`D:\AI服装电商智能生成助手\测试网站`

本次范围：只读审查 + Stage 3 迁移准备。未修改业务代码、Coze 工作流、Prompt、TOS、数据库、前端、环境变量，也未 commit/push/redeploy。

## A. 当前最新架构

当前真实生成链路仍是：

`backend/main.py`
-> `backend/ai/orchestrator.py`
-> `backend/ai/providers/coze.py`
-> `backend/coze_client.py`
-> Coze
-> 返回图片 URL
-> `backend/main.py` 持久化到 TOS 或 legacy volume
-> API response

逐步对应关系：

1. FastAPI 入口：
   - 同步入口：`backend/main.py:720` `generate()`
   - 异步任务入口：`backend/main.py:900` `_run_generate_task()`
   - 两者都调用 `backend/main.py:962` `_generate_product_assets()`

2. 统一 AI 入口：
   - `backend/main.py:103` 创建全局 `AI_ORCHESTRATOR = AIOrchestrator()`
   - `backend/main.py:966` 调用 `AI_ORCHESTRATOR.generate_product_assets(...)`
   - `backend/ai/orchestrator.py:18` `AIOrchestrator.generate_product_assets()`

3. Provider 选择：
   - `backend/ai/config.py:4` 默认 `DEFAULT_GENERATION_PROVIDER = "coze"`
   - `backend/ai/config.py:7` `get_generation_provider_name()`
   - `backend/ai/orchestrator.py:7` `create_generation_provider()`
   - `backend/ai/orchestrator.py:9` 仅支持 `"coze"`，返回 `CozeProvider()`

4. Coze Provider：
   - `backend/ai/providers/coze.py:8` `CozeProvider.generate_product_assets()`
   - `backend/ai/providers/coze.py:9` 上传正面图
   - `backend/ai/providers/coze.py:13` 上传背面图；无背面图时复用正面 file id
   - `backend/ai/providers/coze.py:19` 调用 `run_workflow(front_file_id, back_file_id)`
   - `backend/ai/providers/coze.py:31` `_to_generation_result()`

5. Coze client：
   - `backend/coze_client.py:55` `upload_file()`
   - `backend/coze_client.py:154` `run_workflow()`
   - `backend/coze_client.py:158` 入参使用 `front_image1`
   - `backend/coze_client.py:159` 入参使用 `back_image1`
   - `backend/coze_client.py:191` `_parse_inner_data(payload.get("data"))`
   - `backend/coze_client.py:192` `_extract_workflow_result(inner_data)`
   - `backend/coze_client.py:197` `_extract_images(workflow_result)`
   - `backend/coze_client.py:198` `_extract_marketing(workflow_result)`

明确结论：

1. `main.py` 没有直接调用 `run_workflow()`。全项目搜索显示 `run_workflow` 只在 `backend/ai/providers/coze.py:3` 导入，并在 `backend/ai/providers/coze.py:19` 调用。
2. `main.py` 没有直接调用 Coze 的 `upload_file()`。全项目搜索显示 Coze `upload_file` 只在 `backend/ai/providers/coze.py:3` 导入，并在 `backend/ai/providers/coze.py:9`、`backend/ai/providers/coze.py:14` 调用。
3. `AIOrchestrator` 仍然是 AI 生成统一入口，FastAPI 通过 `_generate_product_assets()` 进入 orchestrator。
4. `CozeProvider` 仍然完整承担当前 Coze 文件上传和 workflow 调用。
5. TOS 存储不在 provider 层；发生在 `main.py` 的图片持久化函数链中。

## B. TOS 与 AI Provider 的真实边界

Coze 图片返回以后，负责上传 TOS 的函数链：

1. `backend/main.py:739`、`backend/main.py:923` 调用 `_persist_generated_images(result["images"][:4], ...)`
2. `backend/main.py:1198` `_persist_generated_images()`
3. `backend/main.py:1202` 根据 `is_tos_storage_enabled()` 判断是否走 TOS
4. `backend/main.py:1207` `_persist_generated_images_to_tos()`
5. `backend/main.py:1270` `_upload_tos_images_in_parallel()`
6. `backend/main.py:1425` `_upload_single_tos_image()`
7. `backend/main.py:1442` `TosStorageClient().put_image(...)`
8. `backend/image_storage.py:94` `TosStorageClient.put_image()`

TOS 上传发生位置：`main.py` 应用/service 编排层，不在 `CozeProvider`，也不在 `coze_client.py`。

TOS URL 进入最终 API response 的方式：

1. `CozeProvider` 返回的 `GenerationResult.images` 是 Coze 原始图片 URL。
2. `GenerationResult.to_api_response()` 在 `backend/ai/schemas.py:27` 生成 dict，其中 `images` 是原始 URL。
3. `main.py` 在 `backend/main.py:739`/`923` 下载这些 URL 并上传 TOS。
4. `main.py` 在 `backend/main.py:744`/`928` 将 `result["images"]` 替换为 `/api/generated-images/{filename}`。
5. `main.py` 在 `backend/main.py:745`/`929` 同步填充兼容字段 `data1` 到 `data4`。
6. 历史记录保存的是 TOS object key：`backend/main.py:997` `_generation_image_keys_from_urls()`，`backend/main.py:1044` `build_tos_object_key(...)`。
7. 历史 API 再由 `backend/main.py:1124` `_generated_image_url_from_key()` 转回 `/api/generated-images/{filename}`。
8. 图片实际访问时，`backend/main.py:260` `/api/generated-images/{filename}` 会在 `backend/main.py:281` `_redirect_to_tos_generated_image()` 里生成 TOS presigned URL 并 302 跳转。

营销文案迁移不需要修改任何 TOS 代码。目标边界成立：未来营销文案迁移必须与 TOS 完全解耦。

## C. 当前内部 Contract

当前已有 contract：

1. `backend/ai/schemas.py:12` `GenerationRequest`
   - `front_image: GenerationImageInput`
   - `back_image: GenerationImageInput | None = None`

2. `backend/ai/schemas.py:18` `GenerationResult`
   - `success: bool`
   - `images: list[str]`
   - `marketing: dict[str, Any]`
   - `usage: dict[str, Any]`
   - `provider_metadata: dict[str, Any] = field(default_factory=dict)`
   - `compatibility_fields: dict[str, Any] = field(default_factory=dict)`

`GenerationResult` 已经能承载：

- `images`：能。
- `marketing`：能。
- `usage`：能。
- `provider_metadata`：能。

Coze 专属字段进入内部核心 Contract 的情况：

- `data1` 到 `data4` 不在 `GenerationResult` 顶层字段中。
- `front_image1`、`back_image1` 不在 `GenerationRequest` 或 `GenerationResult` 中；仅在 `coze_client.py` 的 Coze workflow 请求 body 中使用。
- `execute_id` 进入了 `provider_metadata` 和 `compatibility_fields`。
- `data1` 到 `data4` 会在 `main.py:745`/`929` 从 TOS 后的 `images` 重新写入 API response，用于前端/旧接口兼容。

`data1` 到 `data4` 当前用途：只用于 Coze 图片解析和 API compatibility。

Stage 3 如果增加 `MarketingCopy`，最小 Contract 建议：

- 不新增和 TOS 有关的字段。
- 新增一个明确营销文案结构，例如：
  - `xiaohongshu_titles: list[str]`
  - `xiaohongshu_content: str`
  - `wechat_copy: str`
  - 可选 `extra: dict[str, Any]` 或保留 `marketing: dict[str, Any]` 作为兼容承载。
- `GenerationResult.marketing` 可继续承载 API 兼容 dict；新增内部 typed schema 应只服务 provider switch 和字段校验，不影响图片存储。

## D. fashion_analysis 搜索结果

搜索关键词：

`fashion_analysis`, `product_analysis`, `garment_lock`, `selling_points`, `product_strategy`, `style_tags`, `target_user`, `design_details`

结果：

- 当前项目代码中没有 `fashion_analysis`。
- 当前项目代码中没有 `product_analysis`、`garment_lock`、`selling_points`、`product_strategy`、`style_tags`、`design_details`。
- `target_user` 只出现在 `backend/main.py:450` 等后台用户删除逻辑，含义是目标账号用户，不是商品分析字段。
- `COZE_MIGRATION_AUDIT.md` 中提到过 `product_analysis.py`，但这是文档内容，不是当前可执行代码。

问题结论：

1. 当前 FastAPI 不能获得 `fashion_analysis`。没有字段、没有 schema、没有返回映射。
2. 当前代码无法证明 Coze workflow 返回中存在 `fashion_analysis`；代码没有解析或保存该字段。
3. `coze_client.py` 是否实际收到该字段：无法仅凭当前代码和仓库文件证明。`_log_raw_workflow_response()` 会记录原始 response，但项目中没有实际运行日志或样例 response 可审查。
4. `_extract_workflow_result()` 理论上能返回包含 `fashion_analysis` 的 dict，只要它位于 `payload.data` 或嵌套 `data` 被解析出的 workflow_result 顶层。
5. `_extract_marketing()` 可能把 `fashion_analysis` 错误归进 `marketing`，因为它使用排除字段法，`fashion_analysis` 不在 excluded keys 中。
6. `GenerationResult` 没有保存 Coze 原始 workflow 中间字段；`coze_client.run_workflow()` 只返回 `success`、`execute_id`、`images`、`marketing`、`usage`。
7. `provider_metadata` 当前只保存 `provider` 和 `execute_id`，不足以让 FastAPI 从当前返回对象中获取 `fashion_analysis`。

## E. 当前营销文案数据流

当前 Coze 返回的营销字段，如 `xiaohongshu_titles`、`xiaohongshu_content`、`wechat_copy`，解析位置：

1. `backend/coze_client.py:335` `_extract_marketing(workflow_result)`
2. 若 workflow_result 有 `marketing` dict，`backend/coze_client.py:350` 到 `352` 先合并它。
3. 然后 `backend/coze_client.py:354` 到 `359` 遍历 workflow_result 顶层字段，排除 `data1` 到 `data4` 等固定 key，把剩余非空字段加入 `marketing`。
4. `backend/coze_client.py:198` 将 `_extract_marketing(...)` 放入 run_workflow 返回 dict。
5. `backend/ai/providers/coze.py:39` 将 dict 放入 `GenerationResult.marketing`。
6. `backend/ai/schemas.py:31` `to_api_response()` 输出 `marketing`。
7. `backend/main.py:941` 到 `943` 在异步任务结果中还会把 marketing 字段展开到 result 顶层。
8. 前端生成结果使用 `data.marketing`：
   - `frontend/app.js:96`
   - `frontend/app_auth.js:194`
9. 前端展示：
   - `frontend/app.js:269` `renderMarketing(marketing)`
   - `frontend/app_auth.js:592` `renderMarketing(marketing)`
10. 历史记录保存：
   - `backend/main.py:1007` `xiaohongshu_titles`
   - `backend/main.py:1008` `xiaohongshu_content`
   - `backend/main.py:1009` `wechat_copy`
   - `backend/main.py:1010` `marketing_json`
   - aliases 在 `backend/main.py:1145` `_marketing_value()`
11. 历史详情返回：
   - `backend/main.py:1115` `marketing`
   - `backend/main.py:1116` `xiaohongshu_titles`
   - `backend/main.py:1117` `xiaohongshu_content`
   - `backend/main.py:1118` `wechat_copy`

`marketing` 当前仍使用“排除字段法”提取未知字段。未来如果增加明确 `MarketingCopy` schema，需要修改：

- `backend/coze_client.py`：从排除字段法迁到显式字段提取，或至少将 `fashion_analysis` 等非营销中间字段排除。
- `backend/ai/schemas.py`：增加 typed marketing schema 或在 `GenerationResult` 中增加明确字段。
- `backend/ai/providers/coze.py`：将 Coze 返回映射到明确 schema，同时保留兼容 dict。
- `backend/ai/orchestrator.py`：如果引入 `MARKETING_PROVIDER`，这里适合编排营销 provider 和 fallback。
- `backend/ai/config.py`：增加营销 provider 配置读取。
- `backend/main.py`：只在必要时调整历史保存字段来源；不应涉及 TOS。
- 前端可暂不改，如果 API 继续输出现有 `marketing` dict；若改成新字段名才需要改。

## F. 方案 A/B/C 比较

### 方案 A

Coze 继续商品分析 + 生图，但额外输出 `fashion_analysis`；FastAPI 接收后调用 `LocalMarketingProvider` 生成营销文案；Coze 原文案作为 fallback。

需要修改：

- Coze workflow 最终输出增加 `fashion_analysis` 字段。
- `coze_client.py` 捕获并返回该字段，避免被 `_extract_marketing()` 当作 marketing。
- `GenerationResult` 或 `provider_metadata` 增加可承载商品分析的字段。
- 新增 `LocalMarketingProvider`。
- `orchestrator/config` 增加 `MARKETING_PROVIDER=coze|local` 和 fallback 记录。

风险：

- 低到中。主要风险是 Coze 输出字段位置/格式不稳定，以及当前排除字段法污染 marketing。

是否增加视觉模型调用：

- 不增加。

延迟：

- 增加一次本地大模型营销文案调用；不增加额外视觉分析延迟。

模型成本：

- 增加一次文本模型成本；不增加视觉模型成本。

对现有生图影响：

- 最小。Coze 原商品分析和生图链路不变。

对 TOS 影响：

- 无。

回滚难度：

- 低。将 `MARKETING_PROVIDER=coze` 即可回到现有 Coze 文案。

### 方案 B

FastAPI 另外调用视觉模型重新生成 `fashion_analysis`，再交给 `LocalMarketingProvider`。

需要修改：

- 新增视觉分析 provider。
- 新增视觉模型调用、错误处理、超时和成本控制。
- 新增 `fashion_analysis` schema。
- 新增 `LocalMarketingProvider`。

风险：

- 中到高。会产生两套商品理解来源：Coze 内部分析一套，FastAPI 新视觉分析一套，可能与生图结果不一致。

是否增加视觉模型调用：

- 增加。

延迟：

- 明显增加。

模型成本：

- 增加视觉模型成本 + 文本营销模型成本。

对现有生图影响：

- 直接链路不影响，但营销文案依据可能与 Coze 生图依据不一致。

对 TOS 影响：

- 无。

回滚难度：

- 中。可切回 Coze 文案，但新增视觉分析链路更复杂。

### 方案 C

商品分析 + 营销文案一起迁出 Coze。

需要修改：

- 拆出商品分析能力。
- 重新定义商品分析 schema。
- 新增商品分析 provider。
- 新增营销 provider。
- 调整 Coze 生图输入或后续迁移生图链路。
- 增加更多回归测试和灰度策略。

风险：

- 高。会影响当前最核心的商品理解和生图前置逻辑。

是否增加视觉模型调用：

- 大概率增加，除非同步迁移到已有非 Coze 商品分析能力。

延迟：

- 明显增加或至少不可控。

模型成本：

- 增加视觉/多模态分析成本 + 文本营销成本。

对现有生图影响：

- 风险最高。商品分析迁出后，现有生图提示链路和结果一致性都可能变化。

对 TOS 影响：

- 原则上无，但若图片数量/URL格式/生成时机变化，可能间接增加持久化失败面。

回滚难度：

- 高。涉及商品分析和营销两个能力边界。

## G. 推荐方案

推荐方案 A。

理由：它最符合当前 Stage 2/Stage 3 的目标：只迁营销文案，保留 Coze 商品分析和生图稳定链路，不新增视觉模型调用，不触碰 TOS，并且可通过 `MARKETING_PROVIDER=coze` 快速回滚。

## H. Stage 3 需要修改的文件

建议最小修改面：

- `backend/coze_client.py`：显式提取 `fashion_analysis`，从 marketing 排除中间字段，保留 Coze 原营销文案作为 fallback。
- `backend/ai/schemas.py`：增加最小商品分析承载字段或 typed schema；增加营销 provider 结果元数据字段。
- `backend/ai/providers/coze.py`：把 Coze 返回映射到新的内部字段。
- `backend/ai/orchestrator.py`：编排 `MARKETING_PROVIDER`，执行 local/coze switch 和 fallback。
- `backend/ai/config.py`：新增 `get_marketing_provider_name()`，读取 `MARKETING_PROVIDER=coze|local`。
- 新文件：`backend/ai/providers/local_marketing.py` 或 `backend/ai/marketing/local.py`，具体命名应贴合现有 provider 结构。
- 测试文件：针对 `coze_client` 提取、orchestrator fallback、schema mapping 做单元测试。

`backend/main.py` 原则上不应参与营销 provider 调度；只在 API response 需要暴露 `marketing_provider`、`fallback_used`、`local_error` 时做最小透传。

## I. Stage 3 不允许修改的文件

建议 Stage 3 明确禁止修改：

- `backend/image_storage.py`
- `backend/main.py` 中 TOS 相关函数：`_persist_generated_images()`、`_persist_generated_images_to_tos()`、`_upload_tos_images_in_parallel()`、`_upload_single_tos_image()`、`_redirect_to_tos_generated_image()`、`_generated_image_url_from_key()`
- 数据库 schema 和迁移逻辑，除非另开独立存储需求。
- 前端文件，除非 API 字段改名；推荐保持 `marketing` dict 兼容以避免前端变更。
- Railway 配置、环境变量实际值、账号/额度系统、生图/Seedream 相关逻辑。

## J. 回退设计

建议新增配置：

`MARKETING_PROVIDER=coze|local`

行为设计：

- `MARKETING_PROVIDER=coze`：完全使用现有 Coze 文案，不调用 `LocalMarketingProvider`。
- `MARKETING_PROVIDER=local`：使用 Coze 输出的 `fashion_analysis` 作为输入，调用 `LocalMarketingProvider` 生成营销文案。
- 如果 `LocalMarketingProvider` 出错：fallback 到 Coze 原文案。

必须记录到 `provider_metadata` 或 API 可观察元数据：

- `marketing_provider`: `"coze"` 或 `"local"`
- `fallback_used`: `true/false`
- `local_error`: 本地营销生成失败时的错误类型/短消息；成功时为空

建议不要把这些调度元数据混入 `marketing` 文案 dict，避免前端把它当作可复制文案展示。

## K. 风险

1. 当前 `_extract_marketing()` 是排除字段法；如果 Coze 增加 `fashion_analysis`，它会被归入 `marketing`，除非同步加显式排除或单独提取。
2. 当前 `GenerationResult.to_api_response()` 不输出 `provider_metadata`，所以即使 provider 内部记录更多元数据，API 也不会自动返回。
3. 当前 `provider_metadata` 只有 `provider` 和 `execute_id`，不包含原始 workflow_result，也不包含商品分析中间结果。
4. 当前代码没有实际 Coze response 样例；无法证明 Coze workflow 内部已有 `fashion_analysis` 或其字段结构。
5. 如果直接把 `fashion_analysis` 作为大字段加入 `marketing`，历史 `marketing_json` 可能膨胀，前端也会显示非营销中间数据。
6. 如果 `LocalMarketingProvider` 失败但没有保留 Coze 原文案，用户会失去当前已有营销输出；所以 fallback 必须以 Coze 原文案为基线。

## L. 下一步

Stage 3 前建议先做两件准备：

1. 在 Coze 控制台确认 workflow 最终结束节点是否能输出商品分析中间变量，并约定字段名为 `fashion_analysis`。
2. 在代码中设计最小承载路径：`coze_client` 显式返回 `fashion_analysis`，`GenerationResult` 承载它，`AIOrchestrator` 在 `MARKETING_PROVIDER=local` 时把它传给 `LocalMarketingProvider`。

## 方案 A 可行性判断

如果当前 Coze workflow 内部已经存在商品分析变量，只是最终结束节点没有输出，那么通常只需要在 Coze workflow 的最终结束/输出节点增加一个输出字段：

- 字段名：`fashion_analysis`
- 字段值：引用工作流中已有商品分析节点的输出变量
- 类型：建议为 object/dict；如果 Coze 只能输出 string，则输出 JSON string，并由 FastAPI 解析

FastAPI 侧还需要同步做最小代码改动来显式接收该字段。否则当前 `_extract_marketing()` 会把它当作 marketing 未知字段。

如果 Coze workflow 内部根本没有结构化商品分析变量，或者该变量只存在于某个 prompt 内部文本中、未作为节点输出暴露，那么仅修改最终结束节点不够，需要在 Coze workflow 内新增或调整中间节点输出，把商品分析结构化为可引用变量，再从最终结束节点输出。

本次未实际进入或修改 Coze，因此以上是基于当前代码和 Coze 工作流常见输出机制的判断，不是对线上 workflow 配置的确认。

## 最终两个问题

1. 现在是否可以只迁营销文案，而暂时不迁商品分析？

可以。当前架构已经把 AI 入口集中在 `AIOrchestrator`，并把 Coze provider 与 TOS 持久化分开。只迁营销文案不需要迁商品分析，也不需要动 TOS。但前提是 FastAPI 能拿到足够的营销输入，优先是 Coze workflow 输出的 `fashion_analysis`。

2. 如果可以，FastAPI 获得营销文案输入数据的最小改动是什么？

最小改动是：让 Coze workflow 最终输出 `fashion_analysis`，然后在 `backend/coze_client.py` 中从 `workflow_result` 显式提取 `fashion_analysis`，不要让它落入 `_extract_marketing()`；再在 `GenerationResult` 中增加一个最小承载字段或放入明确的非展示元数据，供 Stage 3 的 `LocalMarketingProvider` 使用。TOS、图片持久化、前端和数据库都不需要参与这个最小输入链路。
