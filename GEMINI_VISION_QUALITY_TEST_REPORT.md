# Gemini Vision Quality Test Report

测试时间：2026-08-19
项目目录：`D:\AI服装电商智能生成助手\测试网站`
测试素材目录：`D:\AI服装电商智能生成助手\测试素材`
结果留档目录：`test_results/gemini_vision_quality/`

本阶段只调用现有 `GeminiVisionProvider` 做独立服装视觉分析质量验收。未修改生产生成链路，未修改 Coze、TOS、数据库、前端、Railway，未部署，未 commit。

## 1. 测试范围

素材目录实际扫描到 6 组根目录图片，本轮按用户要求只测试 5 组，使用 `1` 到 `5`：

| 组 | front_image | back_image | 结果文件 |
|---|---|---|---|
| 1 | `1.front_image.jpg` | `1.backen_image.jpg` | `test_results/gemini_vision_quality/01_result.json` |
| 2 | `2.front_image.jpg` | `2.backen_image.jpg` | `test_results/gemini_vision_quality/02_result.json` |
| 3 | `3.front_image.jpg` | `3.backen_image.jpg` | `test_results/gemini_vision_quality/03_result.json` |
| 4 | `4.front_image.jpg` | `4.backen_image.jpg` | `test_results/gemini_vision_quality/04_result.json` |
| 5 | `5.front_image.jpg` | `5.backen_image.jpg` | `test_results/gemini_vision_quality/05_result.json` |

第 6 组未纳入本轮测试。

## 2. 执行结果总览

| 组 | model | HTTP | 耗时 秒 | schema | 11 字段 | totalTokenCount | thoughtsTokenCount |
|---|---|---:|---:|---|---|---:|---:|
| 1 | `gemini-3.5-flash` | 200 | 11.3580 | 成功 | 完整 | 4050 | 1178 |
| 2 | `gemini-3.5-flash` | 200 | 12.6776 | 成功 | 完整 | 3902 | 1048 |
| 3 | `gemini-3.5-flash` | 200 | 10.2112 | 成功 | 完整 | 3965 | 1175 |
| 4 | `gemini-3.5-flash` | 200 | 12.6457 | 成功 | 完整 | 3766 | 959 |
| 5 | `gemini-3.5-flash` | 200 | 11.7234 | 成功 | 完整 | 3623 | 871 |

成功率：5/5，100%。

Schema 成功率：5/5，100%。

平均耗时：11.7232 秒。

最快：10.2112 秒，第 3 组。

最慢：12.6776 秒，第 2 组。

## 3. 每组完整 FashionAnalysis 输出

完整原始测试结果已逐组保存为 JSON 文件。本节摘录每组 11 字段，便于人工验收。

### 组 1

图片：`1.front_image.jpg` + `1.backen_image.jpg`

```json
{
  "fashion_analysis": "This is a two-piece school uniform-style set consisting of a short-sleeved white button-up shirt and a pleated plaid mini skirt. The shirt features a classic pointed collar and a chest pocket with an embroidered emblem, while the skirt showcases a vibrant blue, white, and yellow plaid pattern with structured knife pleats.",
  "silhouette_observation": "The shirt has a straight, relaxed fit with short sleeves, while the skirt features a flared, A-line silhouette shaped by structured pleats.",
  "neckline_observation": "The shirt features a classic pointed collar with a full button-down front placket.",
  "garment_length_observation": "The shirt is hip-length, and the skirt is a mini length, ending above the knee.",
  "hem_observation": "The shirt has a straight, clean-finished hemline. The skirt features a straight, pleated hem.",
  "pattern_observation": "The shirt is solid white, while the skirt features a multi-colored plaid pattern in shades of blue, white, and yellow.",
  "fabric_visual_observation": "The shirt is made from a smooth, lightweight woven fabric. The skirt is crafted from a structured, medium-weight woven fabric that holds its pleated shape.",
  "design_detail_observation": "Key details include a single chest patch pocket on the shirt with a dark embroidered crest, a front button closure, and a fully pleated skirt with an elasticated back waistband.",
  "proportion_observation": "The pairing of a standard-fit short-sleeve shirt with a high-waisted pleated mini skirt creates a classic, youthful silhouette with balanced proportions.",
  "product_type": "set",
  "style_tags": ["preppy", "school uniform", "jk fashion", "pleated skirt", "two-piece set", "classic", "casual"]
}
```

质量标记：product_type、领型、衣长、图案、廓形均与图片可见信息基本一致。未发现把人体特征当服装特征。面料描述停留在视觉层面的 woven / structured，未猜具体成分。背面松紧腰可见，未发现编造背面结构。

### 组 2

图片：`2.front_image.jpg` + `2.backen_image.jpg`

```json
{
  "fashion_analysis": "This two-piece casual set features a vibrant yellow ribbed knit sleeveless top paired with relaxed white sweat shorts. The combination offers a sporty yet cozy aesthetic, perfect for loungewear or casual summer outings.",
  "silhouette_observation": "The top has a fitted, sleeveless silhouette with a straight cut, while the shorts feature a relaxed, wide-leg fit with an elasticized waist.",
  "neckline_observation": "The top features a classic, ribbed crew neckline.",
  "garment_length_observation": "The top is a standard waist-length cut, and the shorts are a casual mid-thigh length.",
  "hem_observation": "The top has a ribbed, straight hemline. The shorts feature a clean, double-stitched straight hem.",
  "pattern_observation": "Both pieces are solid-colored, with the top in a bright yellow and the shorts in solid white, accented by minimal blue embroidery and a small purple tag.",
  "fabric_visual_observation": "The top is made from a medium-weight ribbed knit fabric with visible vertical texture. The shorts are crafted from a smooth, soft sweatshirt fleece or jersey fabric.",
  "design_detail_observation": "Key details include the top's thick ribbed collar, armholes, and hem. The shorts feature a gathered elastic waistband, side pockets, blue embroidered text on the right leg, and a small purple rectangular patch on the left hip.",
  "proportion_observation": "The fitted, textured top balances the loose, casual volume of the shorts, creating a comfortable and well-proportioned casual ensemble.",
  "product_type": "set",
  "style_tags": ["casual", "sporty", "loungewear", "summer", "two-piece", "streetwear"]
}
```

质量标记：product_type、无袖针织上衣、白色短裤、松紧腰等识别基本合理。`crew neckline` 可接受，但领口接近较高圆领/小高领，建议人工复核商品标准用词。`sweatshirt fleece or jersey` 属于视觉推断，未直接给出棉/涤等具体成分，但仍需人工确认是否过度具体。

### 组 3

图片：`3.front_image.jpg` + `3.backen_image.jpg`

```json
{
  "fashion_analysis": "This is a modern Chinese-style (Guofeng) dress featuring a two-piece illusion. The upper portion is a cream-colored, semi-sheer overlay adorned with playful, cartoon-style traditional Chinese illustrations, finished with green piping and a diagonal tie closure. The lower portion is a pleated, olive-green skirt with a subtle metallic sheen, creating a whimsical yet culturally inspired aesthetic.",
  "silhouette_observation": "An A-line silhouette featuring a structured, slightly loose top overlay and a flared, pleated skirt.",
  "neckline_observation": "A low mandarin collar that transitions into a diagonal front opening.",
  "garment_length_observation": "Midi length.",
  "hem_observation": "The top overlay features a curved, piped hemline, while the skirt has a simple straight hem.",
  "pattern_observation": "The top features a novelty cartoon print of traditional Chinese figures and landscapes. The skirt is solid-colored with a textured, crinkled finish.",
  "fabric_visual_observation": "The top is made of a lightweight, semi-sheer woven fabric with a slight luster. The skirt is a crinkled, lightweight fabric with a metallic, golden-green sheen.",
  "design_detail_observation": "Features a diagonal front closure with a green fabric tie ending in a pearl bead, green piped edges, a pleated skirt, and a concealed zipper closure down the center back.",
  "proportion_observation": "The short top overlay creates a high-waisted effect, visually elongating the pleated skirt and balancing the overall silhouette.",
  "product_type": "dress",
  "style_tags": ["Hanfu-inspired", "Guofeng", "Novelty Print", "Mandarin Collar", "Pleated", "A-line", "Cute"]
}
```

质量标记：国风、斜襟、绿色包边/系带、卡通图案、百褶/褶皱下摆识别较好。背面图中可见后中拉链，因此 `concealed zipper closure down the center back` 不是无图编造。`product_type=dress` 需要人工根据商品主数据确认：图片上可能是连衣裙式结构，也可能被商家作为套装/汉服套装售卖，模型无法仅凭图完全确定。未发现明显人体特征误判。

### 组 4

图片：`4.front_image.jpg` + `4.backen_image.jpg`

```json
{
  "fashion_analysis": "This is a cozy, oversized knit sweater featuring a bold checkerboard pattern in light blue and cream, overlaid with yellow graphic lettering. The garment has a distinct fuzzy, eyelash-knit texture that gives it a soft, tactile appearance. It is designed with a relaxed silhouette, drop shoulders, and solid cream ribbed trims at the collar, cuffs, and hem.",
  "silhouette_observation": "Oversized, relaxed fit with drop shoulders and long, loose sleeves.",
  "neckline_observation": "Round crew neck with a thick, fuzzy ribbed band in solid cream.",
  "garment_length_observation": "Regular length, likely hitting around the hips.",
  "hem_observation": "Straight hem with a solid cream, fuzzy ribbed band.",
  "pattern_observation": "A dual-tone checkerboard pattern in light blue and off-white, overlaid with yellow graphic letters scattered across the design.",
  "fabric_visual_observation": "Fuzzy, hairy, or eyelash-knit texture that appears soft, plush, and medium-weight.",
  "design_detail_observation": "Features contrasting solid cream ribbed collar, cuffs, and hem. The graphic letters are integrated into the knit pattern.",
  "proportion_observation": "Loose and slouchy proportions with elongated sleeves and a relaxed body, typical of streetwear or casual cozy aesthetics.",
  "product_type": "knitwear",
  "style_tags": ["casual", "cozy", "streetwear", "oversized", "graphic", "eyelash-knit", "playful"]
}
```

质量标记：棋盘格、蓝白/米白、黄色图形、毛绒针织质感、宽松落肩均识别较好。`yellow graphic lettering` 更像抽象图形/字母混合，建议商品文案阶段谨慎使用 `lettering`。`product_type=knitwear` 可接受；如果业务需要更窄分类，可后续映射为 sweater。未发现背面编造或人体误判。

### 组 5

图片：`5.front_image.jpg` + `5.backen_image.jpg`

```json
{
  "fashion_analysis": "A classic, minimalist off-white long coat featuring a notched lapel collar and a slightly flared A-line silhouette. The fabric has a soft, brushed, felt-like texture, suggesting warmth and comfort. It has a clean, simple design with minimal visible hardware, making it a versatile layering piece for cold weather.",
  "silhouette_observation": "A-line, relaxed fit with long sleeves and a slightly flared body.",
  "neckline_observation": "Notched lapel collar.",
  "garment_length_observation": "Midi to knee-length.",
  "hem_observation": "Straight, clean-finished hemline.",
  "pattern_observation": "Solid, plain off-white color.",
  "fabric_visual_observation": "Thick, soft, brushed felt-like or wool-like fabric with a matte finish.",
  "design_detail_observation": "Features notched lapels, double-breasted buttonhole details on the front panel, and a clean center back seam.",
  "proportion_observation": "Longline proportion with balanced shoulders and full-length sleeves.",
  "product_type": "coat",
  "style_tags": ["minimalist", "classic", "outerwear", "cozy", "neutral", "winter-wear"]
}
```

质量标记：coat、翻驳领、长款、A 字微廓形、纯色米白/白色基本准确。背面图中中心后缝可见。`double-breasted buttonhole details` 需要人工复核：图片前片能看到扣眼/门襟细节，但是否应称为 double-breasted 不够确定。`wool-like` 是视觉相似描述，不是成分断言，可接受但商品文案阶段应避免当成真实羊毛成分。

## 4. 风险检查汇总

| 风险项 | 结果 |
|---|---|
| product_type 明显错误 | 未确认明显错误。第 3 组 `dress` 需结合商品主数据复核。 |
| silhouette 明显错误 | 未发现。 |
| neckline 明显错误 | 未发现。第 2 组领型用词需人工复核是否应为高圆领/小高领。 |
| garment_length 明显错误 | 未发现。 |
| hem 明显错误 | 未发现。 |
| pattern 明显错误 | 未发现。第 4 组 `lettering` 可改由人工判断是否为字母/抽象图形。 |
| 乱猜具体材质成分 | 未出现棉、涤纶、羊毛等确定成分断言；存在 `fleece or jersey`、`wool-like` 这类视觉推断。 |
| 编造不可见设计 | 未发现。所有组均有 back image，第 3 组后中拉链、第 5 组后中缝可见。 |
| 把人体/模特特征当服装特征 | 未发现。 |
| style_tags 明显偏离商品 | 未发现。第 3 组标签大小写不统一，但语义合理。 |
| 明显幻觉 | 未确认明显幻觉。第 5 组 `double-breasted` 属于需人工复核的可能过度判断。 |

## 5. 主要识别结果

| 组 | 主要识别 |
|---|---|
| 1 | 学院风/JK 风白衬衫 + 蓝格百褶短裙套装。 |
| 2 | 黄色无袖罗纹针织上衣 + 白色休闲短裤套装。 |
| 3 | 国风/汉服灵感连衣裙或套装，斜襟、绿色包边、卡通图案、绿色褶裙。 |
| 4 | 宽松毛绒感棋盘格图案针织上衣，蓝白底配黄色图形。 |
| 5 | 米白/白色翻驳领长款大衣，A 字廓形，背面有中心缝。 |

## 6. 结论

5 组真实图片调用全部成功，HTTP 成功率 100%，schema 成功率 100%，11 字段完整率 100%，平均耗时 11.7232 秒。本轮没有发现会直接阻断替代 Coze 服装分析师的结构化输出问题。

质量上，Gemini 对 product_type、廓形、领型、衣长、图案、主要设计细节和 style_tags 的表现整体可用，且没有明显把人体特征当作服装特征。它的主要风险不是 JSON contract，而是少数视觉边界判断：第 3 组 `dress` 与套装边界、第 5 组 `double-breasted` 描述、第 2 组/第 5 组面料视觉用词在商品文案阶段需要避免被当成真实成分。

推荐结论：建议 Gemini 进入“替代 Coze 服装分析师”的下一阶段灰度集成验证；不建议仅凭 5 组样本立即全量替换。下一阶段应把这些字段接入 Coze 下游节点前，增加人工样本集回归，重点验收 `product_type`、`neckline_observation`、`fabric_visual_observation`、`design_detail_observation` 四类字段。

## 7. 本轮文件变更

新增留档目录和结果：

- `test_results/gemini_vision_quality/01_result.json`
- `test_results/gemini_vision_quality/02_result.json`
- `test_results/gemini_vision_quality/03_result.json`
- `test_results/gemini_vision_quality/04_result.json`
- `test_results/gemini_vision_quality/05_result.json`

新增报告：

- `GEMINI_VISION_QUALITY_TEST_REPORT.md`

Git 状态：仅新增 `test_results/` 和本报告，未 commit。
