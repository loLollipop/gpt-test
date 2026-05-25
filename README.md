# Codex Web Gateway

将 ChatGPT 网页端的 Codex 额度通过本地网关暴露为标准 OpenAI API，**无需手机号验证**。

```
本地客户端  ──►  Codex Web Gateway (:9090)  ──►  chatgpt.com/backend-api
(OpenAI 格式)       (本地代理)                     (你的 ChatGPT 账号)
```

## 原理

- 官方 Codex CLI 登录走 OAuth device code flow → 要验证手机号
- ChatGPT 网页端也能调 Codex，用的是 Cloud Tasks API (`/backend-api/wham/tasks`)
- 本网关使用网页端 session token 认证，通过 Cloud Tasks 创建编程任务
- Cloud Tasks 不需要手机号验证，但需要 Plus/Pro 订阅

## 两种模式

### 模式 1: Cloud Tasks（推荐 — 无需手机号）

通过 `/backend-api/wham/tasks` 创建异步编程任务，Codex 云端 agent 运行并返回代码 diff。

- ✅ **无需手机号验证**
- ✅ 与网页端 Codex 使用同一套 API
- ⚠️ 异步模式，任务通常需要 30-120 秒完成
- ⚠️ 需要关联 GitHub 仓库（environment）

### 模式 2: Responses API（需要手机号验证）

通过 `/backend-api/codex/responses` 直接调用 Codex 模型，实时返回。

- ✅ 实时响应
- ❌ 需要通过 Codex CLI 手机号验证获取 token

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 获取认证 Token

**方式 A — accessToken（最简单）**

1. 浏览器登录 [chatgpt.com](https://chatgpt.com)
2. 打开 <https://chatgpt.com/api/auth/session>
3. 复制 `accessToken` 字段的值

**方式 B — session cookie（推荐，可自动续期）**

1. 浏览器登录 [chatgpt.com](https://chatgpt.com)
2. 打开 DevTools (F12) → Application → Cookies → `chatgpt.com`
3. 找到 `__Secure-next-auth.session-token`，复制值

**方式 C — 使用登录助手**

```bash
python login_helper.py --session-token "你的session_token"
python login_helper.py --access-token "你的accessToken"
```

### 3. 配置

```bash
cp .env.example .env
# 编辑 .env，填入 token
# 如果从服务器运行，还需配置 PROXY_URL（住宅代理）
```

### 4. 启动

```bash
python server.py
```

启动后网关监听在 `http://0.0.0.0:9090`。

## Cloud Tasks 使用方法（无需手机号）

### 1. 查看已关联的环境（GitHub 仓库）

```bash
curl http://localhost:9090/v1/cloud/environments | python -m json.tool
```

记下你想用的环境的 `id` 字段。

### 2. 提交编程任务

```bash
# 创建任务并等待完成（返回 Chat Completions 格式）
curl http://localhost:9090/v1/cloud/run \
  -H "Content-Type: application/json" \
  -d '{
    "environment_id": "你的环境ID",
    "branch": "main",
    "prompt": "Create a Python script that prints Hello World",
    "stream": false
  }'
```

### 3. 流式输出（实时状态更新）

```bash
curl http://localhost:9090/v1/cloud/run \
  -H "Content-Type: application/json" \
  -d '{
    "environment_id": "你的环境ID",
    "branch": "main",
    "prompt": "Fix the bug in utils.py",
    "stream": true
  }'
```

### 4. 只创建任务（不等待完成）

```bash
# 创建任务
curl http://localhost:9090/v1/cloud/tasks \
  -H "Content-Type: application/json" \
  -d '{
    "environment_id": "你的环境ID",
    "branch": "main",
    "prompt": "Add unit tests for the auth module"
  }'

# 查看任务状态
curl http://localhost:9090/v1/cloud/tasks/TASK_ID

# 查看任务结果
curl http://localhost:9090/v1/cloud/tasks/TASK_ID/turns
```

### 5. 查看额度

```bash
curl http://localhost:9090/v1/cloud/usage
```

## Responses API 使用方法（需要手机号 token）

```bash
# Responses API (Codex 原生格式)
curl http://localhost:9090/v1/responses \
  -H "Content-Type: application/json" \
  -d '{
    "model": "codex-mini-latest",
    "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hello!"}]}],
    "stream": false
  }'

# Chat Completions API (通用格式)
curl http://localhost:9090/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "codex-mini-latest",
    "messages": [{"role": "user", "content": "Hello!"}],
    "stream": false
  }'
```

### 配合 Codex CLI 使用

```bash
export OPENAI_BASE_URL=http://localhost:9090/v1
export OPENAI_API_KEY=sk-placeholder  # 随意填，网关不检查
codex
```

### 配合 OpenAI SDK 使用

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:9090/v1",
    api_key="sk-placeholder",
)

resp = client.chat.completions.create(
    model="codex-mini-latest",
    messages=[{"role": "user", "content": "写一个快排算法"}],
)
print(resp.choices[0].message.content)
```

## Docker

```bash
docker build -t codex-gateway .
docker run -d --name codex-gateway \
  -p 9090:9090 \
  -e ACCESS_TOKEN=your_token_here \
  -e PROXY_URL=socks5://user:pass@proxy:port \
  codex-gateway
```

## API 端点

### Cloud Tasks（无需手机号）

| 端点 | 说明 |
|------|------|
| `GET /v1/cloud/environments` | 列出已关联的 GitHub 环境 |
| `GET /v1/cloud/usage` | 查看 Codex 额度 |
| `GET /v1/cloud/tasks` | 列出已有任务 |
| `GET /v1/cloud/tasks/{id}` | 查看任务详情 |
| `GET /v1/cloud/tasks/{id}/turns` | 查看任务输出 |
| `POST /v1/cloud/tasks` | 创建新任务 |
| `POST /v1/cloud/run` | 创建任务并等待完成（同步/流式） |

### Responses API（需要手机号 token）

| 端点 | 说明 |
|------|------|
| `GET /health` | 健康检查 |
| `GET /v1/models` | 列出可用模型 |
| `POST /v1/responses` | Responses API 透传 |
| `POST /v1/chat/completions` | Chat Completions API（自动转换） |

## 环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `ACCESS_TOKEN` | ChatGPT accessToken (JWT) | - |
| `SESSION_TOKEN` | ChatGPT session cookie | - |
| `AUTH_FILE` | auth.json 文件路径 | `~/.codex/auth.json` |
| `ACCOUNT_ID` | ChatGPT 账号 ID | 自动从 token 解析 |
| `PROXY_URL` | SOCKS5/HTTP 代理 URL | - |
| `HOST` | 监听地址 | `0.0.0.0` |
| `PORT` | 监听端口 | `9090` |

## License

MIT
