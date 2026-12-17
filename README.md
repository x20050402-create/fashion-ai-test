# AI 服装电商智能生成助手测试网站

## 项目演示

[![衣图智造演示封面](docs/demo/yitu-demo.jpg)](docs/demo/yitu-demo.mp4)

[观看或下载 48 秒演示（MP4）](docs/demo/yitu-demo.mp4)

演示包含服装参考图上传、多角度模特图生成、文案输出和生成结果复核。

## 本地开发启动

```bash
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

本地开发访问：

```text
http://127.0.0.1:8000
```

## 生产环境启动

生产环境不要使用 `--reload`。

```bash
python start_production.py
```

部署平台需要设置 `PORT` 时，`start_production.py` 会自动读取。

## 环境变量

复制 `.env.example` 并在部署平台中配置真实值。不要提交真实 `.env`。

```env
APP_ENV=production
APP_HOST=0.0.0.0
PORT=8000
LOG_LEVEL=info
SESSION_SECRET_KEY=replace_with_a_long_random_secret
SESSION_COOKIE_SECURE=true
SESSION_MAX_AGE_SECONDS=604800
APP_DATABASE_PATH=/persistent/data/app.db
```

前端页面使用相对路径调用后端 API，例如 `/api/login` 和 `/api/generate`，正式域名部署时不需要写死本地地址。
