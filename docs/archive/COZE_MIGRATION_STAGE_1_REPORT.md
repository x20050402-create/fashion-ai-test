# Coze Migration Stage 1 Report

阶段目标：建立 AI Orchestrator / Provider 架构，同时保持实际生成行为 100% 继续使用当前 Coze 工作流。

## Git checkpoint

修改前 checkpoint commit：

```text
bc7d5cdeb63ca4e7b23384f1baddc7ef0526feea
```

commit message：

```text
chore: checkpoint before coze provider refactor
```

## 修改文件

修改了：

```text
backend/main.py
```

新建了：

```text
backend/ai/__init__.py
backend/ai/config.py
backend/ai/orchestrator.py
backend/ai/schemas.py
backend/ai/providers/__init__.py
backend/ai/providers/base.py
backend/ai/providers/coze.py
COZE_MIGRATION_STAGE_1_REPORT.md
```

没有修改：

```text
backend/coze_client.py
frontend/*
backend/database.py
Procfile
start_production.py
requirements.txt
```

也没有创建未来迁移模块目录：

```text
backend/ai/modules
```

## 架构变化

修改前调用链：

```text
backend/main.py
↓
backend/coze_client.py
↓
Coze
```

修改后调用链：

```text
backend/main.py
↓
backend/ai/orchestrator.py
↓
backend/ai/providers/coze.py
↓
backend/coze_client.py
↓
Coze
```

## main.py 的迁移方式

`backend/main.py` 原来在两个入口直接调用：

```python
upload_file()
run_workflow()
```

本阶段改为统一调用：

```python
_generate_product_assets(front_data, back_data)
```

内部再通过：

```python
AI_ORCHESTRATOR.generate_product_assets(
    GenerationRequest(front_image=front_data, back_image=back_data)
)
```

`main.py` 继续保留以下职责：

```text
HTTP route
登录鉴权
额度检查
任务状态
图片持久化
扣额度
用户信息
API response
错误处理
```

没有把这些业务逻辑移动进 Orchestrator。

## 内部 Contract

新增 `backend/ai/schemas.py`：

```text
GenerationImageInput
GenerationRequest
GenerationResult
```

内部核心 contract 使用通用业务命名：

```text
front_image
back_image
images
marketing
usage
provider_metadata
```

没有把 Coze 的以下字段作为内部核心 contract：

```text
front_image1
back_image1
data1
data2
data3
data4
```

`data1` 到 `data4` 仍由 `main.py` 在最终 API response adapter 阶段补充，保持兼容。

## Provider

新增统一 Provider 接口：

```text
backend/ai/providers/base.py
```

新增 CozeProvider：

```text
backend/ai/providers/coze.py
```

CozeProvider 继续调用原来的：

```python
upload_file()
run_workflow()
```

来源仍是：

```text
backend/coze_client.py
```

没有复制或重写 Coze API 请求逻辑。

## 行为变化

预期行为变化：

```text
无
```

保持不变：

```text
COZE_TOKEN
COZE_WORKFLOW_ID
Coze API 地址
Coze workflow_id
Coze workflow 输入参数 front_image1 / back_image1
Coze workflow 输出解析规则
图片存储方式
/api/generated-images
前端 API 返回字段
异步任务状态逻辑
额度扣减时机
同步 /api/generate 兼容接口
```

## 验证结果

未发现现成测试文件：

```text
rg --files -g '*test*' -g '!*__pycache__*'
```

已完成的检查：

```text
Python syntax check: passed
AIOrchestrator import: passed
CozeProvider import: passed
FastAPI TestClient /api/health: 200 OK
FastAPI startup via TestClient context: 200 OK
main.py direct run_workflow/upload_file calls: none
CozeProvider run_workflow/upload_file calls: present
API response adapter base keys: success/images/marketing/usage/execute_id
No backend/ai/modules directory: passed
No diff in coze_client.py/frontend/database/Railway startup files/requirements: passed
git diff --check: passed
```

FastAPI TestClient 输出过一个 Starlette deprecation warning：

```text
Using httpx with starlette.testclient is deprecated; install httpx2 instead.
```

该 warning 来自依赖层，不是本阶段代码错误，不影响 `/api/health` 启动检查结果。

## 后续建议

下一阶段不要直接替换 Coze。建议先让 `CozeProvider` 继续作为默认 provider 运行一段时间，确认 Railway 自动部署和现有生成链路稳定后，再选择单个低风险模块，例如营销文案，设计可回滚的 provider/module 切换。

