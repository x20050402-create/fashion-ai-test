# Stage 4-B Coze Workflow Modification Plan

## 目标

逐步减少对 Coze 内部自动选择能力的依赖。

当前 Backend 已准备支持外部传入：

- `manual_model_id`
- `manual_pose_id`

本阶段只规划 Coze Workflow 修改，不修改 Backend 代码，不直接修改 Coze 工作流。

目标数据流：

```text
图片输入
↓
视觉分析
↓
商品档案生成
↓
Backend 指定 model_id
↓
获取模特档案

Backend 指定 pose_id
↓
获取动作档案
↓
四图 Prompt 生成
↓
生图
```

## 当前节点作用分析

当前 Coze 相关链路：

```mermaid
flowchart TD
  A["开始节点：front_image1 / back_image1 / Gemini字段等输入"]
  B["视觉分析 / 变量聚合"]
  C["商品档案生成器"]
  D["模特选择节点：自动选择 model_id"]
  E["模特档案获取器：根据 model_id 返回模特档案"]
  F["动作选择节点：自动选择 pose_id"]
  G["动作档案获取器：根据 pose_id 返回动作档案"]
  H["四图 Prompt 规划器"]
  I["4个 Seedream 生图节点"]
  J["输出 data1~data4 / marketing"]

  A --> B --> C --> D --> E --> F --> G --> H --> I --> J
```

### 开始节点

负责接收用户上传图片和 Backend 传入的 workflow 输入参数。

当前已包含：

- `front_image1`
- `back_image1`
- Gemini Vision 相关字段
- Marketing mode 相关字段

Stage 4-B 需要新增：

- `manual_model_id`
- `manual_pose_id`

### 视觉分析 / 变量聚合

负责整理 Gemini Vision 或 Coze fallback 输出的服装分析字段。

本阶段不修改。

### 商品档案生成器

负责生成商品结构、适配信息、风格标签等商品档案字段。

本阶段不迁移、不修改 Prompt、不修改节点逻辑。

### 模特选择节点

当前由 Coze 内部自动选择 `model_id`。

Stage 4-B 后：

- Backend 传入 `manual_model_id` 时，需要旁路该节点。
- Backend 未传入 `manual_model_id` 时，继续运行该节点作为 fallback。

### 模特档案获取器

当前根据 `model_id` 获取模特档案。

本阶段需要保留。

目标是让它既支持：

- Coze 模特选择节点输出的 `model_id`
- Backend 传入的 `manual_model_id`

### 动作选择节点

当前由 Coze 内部自动选择 `pose_id`。

Stage 4-B 后：

- Backend 传入 `manual_pose_id` 时，需要旁路该节点。
- Backend 未传入 `manual_pose_id` 时，继续运行该节点作为 fallback。

### 动作档案获取器

当前根据 `pose_id` 获取动作档案。

本阶段需要保留。

目标是让它既支持：

- Coze 动作选择节点输出的 `pose_id`
- Backend 传入的 `manual_pose_id`

### 四图 Prompt 规划器

继续引用商品档案、模特档案和动作档案输出。

本阶段不修改 Prompt 内容。

四图 Prompt 规划器不建议直接引用 `manual_model_id` 或 `manual_pose_id`，而应继续引用档案获取器的标准输出字段。

### Seedream 生图节点

本阶段不修改。

### 最终输出节点

继续输出：

- `data1`
- `data2`
- `data3`
- `data4`
- 原有 marketing 字段

API 返回格式保持不变。

## 哪些节点需要保留

必须保留：

- 开始节点
- 视觉分析 / 变量聚合
- 商品档案生成器
- 模特档案获取器
- 动作档案获取器
- 四图 Prompt 规划器
- 4 个 Seedream 生图节点
- 最终输出节点

建议继续保留：

- Coze 原模特选择节点
- Coze 原动作选择节点

原因：

- 用作 fallback。
- Backend 未传 ID 时仍可走旧逻辑。
- 灰度阶段出现异常时可快速回滚。

## 哪些节点需要旁路

需要条件旁路：

- 模特选择节点
- 动作选择节点

### 模特选择旁路规则

```text
if manual_model_id 非空:
    selected_model_id = manual_model_id
else:
    selected_model_id = Coze 原模特选择节点输出
```

### 动作选择旁路规则

```text
if manual_pose_id 非空:
    selected_pose_id = manual_pose_id
else:
    selected_pose_id = Coze 原动作选择节点输出
```

## 哪些节点需要新增输入变量

### 开始节点新增输入

```text
manual_model_id
manual_pose_id
```

类型建议：

```text
String
```

默认值建议：

```text
""
```

语义：

- `manual_model_id` 为空：使用 Coze 原模特选择。
- `manual_model_id` 非空：使用 Backend 指定模特 ID。
- `manual_pose_id` 为空：使用 Coze 原动作选择。
- `manual_pose_id` 非空：使用 Backend 指定动作 ID。

## 节点连接关系变化

### 修改前

```mermaid
flowchart TD
  A["商品档案生成器"]
  B["模特选择"]
  C["模特档案获取器"]
  D["动作选择"]
  E["动作档案获取器"]
  F["四图 Prompt 规划器"]

  A --> B --> C --> D --> E --> F
```

### 修改后

```mermaid
flowchart TD
  A["商品档案生成器"]

  M0{"manual_model_id 是否为空？"}
  M1["使用 manual_model_id"]
  M2["Coze 原模特选择"]
  M3["模特档案获取器"]

  P0{"manual_pose_id 是否为空？"}
  P1["使用 manual_pose_id"]
  P2["Coze 原动作选择"]
  P3["动作档案获取器"]

  F["四图 Prompt 规划器"]

  A --> M0
  M0 -->|"非空"| M1 --> M3
  M0 -->|"为空"| M2 --> M3

  A --> P0
  P0 -->|"非空"| P1 --> P3
  P0 -->|"为空"| P2 --> P3

  M3 --> F
  P3 --> F
```

## 修改后的 Workflow 数据流图

```mermaid
flowchart TD
  A["开始节点：front_image1 / back_image1 / Gemini字段 / manual_model_id / manual_pose_id"]
  B["视觉分析 / 变量聚合"]
  C["商品档案生成器"]

  D{"manual_model_id 是否为空？"}
  E["使用 Backend 指定 manual_model_id"]
  F["Coze 原模特选择节点"]
  G["模特档案获取器"]

  H{"manual_pose_id 是否为空？"}
  I["使用 Backend 指定 manual_pose_id"]
  J["Coze 原动作选择节点"]
  K["动作档案获取器"]

  L["四图 Prompt 规划器"]
  M["Seedream 图1"]
  N["Seedream 图2"]
  O["Seedream 图3"]
  P["Seedream 图4"]
  Q["最终输出 data1~data4 / marketing"]

  A --> B --> C

  C --> D
  D -->|"manual_model_id 非空"| E --> G
  D -->|"manual_model_id 为空"| F --> G

  C --> H
  H -->|"manual_pose_id 非空"| I --> K
  H -->|"manual_pose_id 为空"| J --> K

  G --> L
  K --> L

  L --> M
  L --> N
  L --> O
  L --> P

  M --> Q
  N --> Q
  O --> Q
  P --> Q
```

## 四图 Prompt 规划器引用字段建议

四图 Prompt 规划器不直接关心 ID 来源。

它应继续引用模特档案获取器和动作档案获取器输出。

### 模特档案字段

```text
model_id
model_name
reference_frontimage
reference_45_image
reference_back_image
model_prompt
model_profile
hairstyle
body_type
temperament
suitable_products
fit_tags
```

### 动作档案字段

```text
pose_id
pose_name
pose_prompt
pose_profile
```

这样可以保证：

- Backend 指定 ID 时，Prompt Planner 使用同一套档案输出。
- Coze fallback 时，Prompt Planner 使用同一套档案输出。
- Prompt Planner 不需要知道上游是 Backend 还是 Coze。

## 推荐修改顺序

1. 在开始节点新增：
   - `manual_model_id`
   - `manual_pose_id`

2. 在模特选择节点前增加条件判断：
   - `manual_model_id` 非空：跳过模特选择节点。
   - `manual_model_id` 为空：继续原模特选择节点。

3. 统一进入模特档案获取器的 ID：
   - Backend 分支：使用 `manual_model_id`
   - Coze 分支：使用原模特选择节点输出的 `model_id`

4. 在动作选择节点前增加条件判断：
   - `manual_pose_id` 非空：跳过动作选择节点。
   - `manual_pose_id` 为空：继续原动作选择节点。

5. 统一进入动作档案获取器的 ID：
   - Backend 分支：使用 `manual_pose_id`
   - Coze 分支：使用原动作选择节点输出的 `pose_id`

6. 四图 Prompt 规划器继续引用档案获取器输出字段。

7. Seedream 生图节点和最终输出节点保持不变。

## 草稿测试建议

### 测试 1：不传 Backend ID

输入：

```text
manual_model_id = ""
manual_pose_id = ""
```

期望：

- Coze 原模特选择节点运行。
- Coze 原动作选择节点运行。
- 模特档案获取器正常运行。
- 动作档案获取器正常运行。
- 四图 Prompt 正常生成。
- data1-data4 正常返回。

### 测试 2：只传 manual_model_id

输入：

```text
manual_model_id = "M001"
manual_pose_id = ""
```

期望：

- Coze 原模特选择节点被旁路。
- 模特档案获取器使用 M001。
- Coze 原动作选择节点继续运行。
- 动作档案获取器正常运行。
- 四图 Prompt 正常生成。

### 测试 3：只传 manual_pose_id

输入：

```text
manual_model_id = ""
manual_pose_id = "P004"
```

期望：

- Coze 原模特选择节点继续运行。
- 模特档案获取器正常运行。
- Coze 原动作选择节点被旁路。
- 动作档案获取器使用 P004。
- 四图 Prompt 正常生成。

### 测试 4：同时传 Backend ID

输入：

```text
manual_model_id = "M001"
manual_pose_id = "P004"
```

期望：

- Coze 原模特选择节点被旁路。
- Coze 原动作选择节点被旁路。
- 模特档案获取器使用 M001。
- 动作档案获取器使用 P004。
- 四图 Prompt 正常生成。
- Seedream 正常生成 4 张图。
- data1-data4 正常返回。

### 测试 5：传入非法 ID

输入：

```text
manual_model_id = "M999"
manual_pose_id = "P999"
```

期望：

- 不建议作为正式成功路径。
- 应确认档案获取器是否有默认 fallback。
- 如果没有默认 fallback，应在 Coze 条件判断中增加 ID 白名单判断，非法 ID 时回到原选择节点。

## 风险点

1. 条件分支必须保证只有一个 ID 来源进入档案获取器，避免字段冲突。

2. `manual_model_id` 或 `manual_pose_id` 传入非法值时，可能导致档案为空或默认档案不符合预期。

3. Prompt Planner 不应直接引用 `manual_model_id` / `manual_pose_id`，否则会破坏 fallback 兼容性。

4. 不要删除旧 Coze 选择节点，否则 Backend 出错时没有 fallback。

5. 不要修改模特档案和动作档案 Prompt 原文，否则会引入生图质量变量。

6. 不要修改 Seedream 节点，否则难以判断 Stage 4-B 改造影响范围。

## 回滚方案

最小回滚方式：

- Backend 停止传 `manual_model_id` / `manual_pose_id`。
- Coze 条件分支自动走旧模特选择和旧动作选择。

Coze 侧回滚方式：

- 保留旧选择节点连接。
- 将条件分支默认指向旧模特选择 / 旧动作选择。
- 或临时忽略开始节点的 `manual_model_id` / `manual_pose_id`。

## 结论

Stage 4-B Coze Workflow 最小改造范围是：

1. 开始节点新增 `manual_model_id` 和 `manual_pose_id`。
2. 在模特选择前增加条件分支。
3. 在动作选择前增加条件分支。
4. 保留模特档案获取器和动作档案获取器。
5. 保留旧 Coze 自动选择节点作为 fallback。
6. 四图 Prompt 规划器、Seedream 生图节点、最终输出节点保持不变。

该方案可以让 Backend 逐步接管 model / pose 选择，同时保持 Coze 原逻辑可回退。
