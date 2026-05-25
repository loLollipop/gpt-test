# Codex Web Gateway

将 ChatGPT 网页端的 Codex 额度通过本地网关暴露为标准 OpenAI API，**无需手机号验证**。

```
本地客户端  ──►  Codex Web Gateway (:9090)  ──►  chatgpt.com/backend-api/codex
(OpenAI 格式)       (本地代理)                        (你的 ChatGPT 账号)
```

## 原理

- 官方 Codex CLI 登录走 OAuth device code flow → 要验证手机号
- ChatGPT 网页端也能调 Codex，用的是同一个后端 API (`/backend-api/codex/responses`)
- 本网关直接使用网页端 session token 认证，绕过 CLI 的手机号验证

## 功能

- **OpenAI 兼容** — `POST /v1/responses` + `POST /v1/chat/completions`
- **流式输出** — 完整 SSE streaming 支持
- **多种认证** — accessToken / session cookie / auth.json 三种方式
- **自动刷新** — session cookie 模式下自动续期 token
- **格式转换** — Chat Completions ↔ Responses API 双向翻译
- **工具调用** — 支持 function calling / tool calls 透传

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
# 用 session cookie
python login_helper.py --session-token "你的session_token"

# 或直接用 accessToken
python login_helper.py --access-token "你的accessToken"
```

### 3. 配置

```bash
cp .env.example .env
# 编辑 .env，填入 token
```

### 4. 启动

```bash
python server.py
```

启动后网关监听在 `http://0.0.0.0:9090`。

### 5. 使用

```bash
# 测试 - Responses API (Codex 原生格式)
curl http://localhost:9090/v1/responses \
  -H "Content-Type: application/json" \
  -d '{
    "model": "codex-mini-latest",
    "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hello!"}]}],
    "stream": false
  }'

# 测试 - Chat Completions API (通用格式)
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
# 让 Codex CLI 指向本地网关
export OPENAI_BASE_URL=http://localhost:9090/v1
export OPENAI_API_KEY=sk-placeholder  # 随意填，网关不检查

codex  # 正常使用 Codex
```

### 配合 OpenAI SDK 使用

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:9090/v1",
    api_key="sk-placeholder",  # 随意填
)

resp = client.chat.completions.create(
    model="codex-mini-latest",
    messages=[{"role": "user", "content": "写一个快排算法"}],
)
print(resp.choices[0].message.content)
```

## Docker

```bash
# 构建
docker build -t codex-gateway .

# 运行
docker run -d --name codex-gateway \
  -p 9090:9090 \
  -e ACCESS_TOKEN=your_token_here \
  codex-gateway
```

## 支持的模型

| 模型 | 说明 |
|------|------|
| `codex-mini-latest` | Codex 默认模型 |
| `o4-mini` | OpenAI o4-mini |
| `o3` | OpenAI o3 |
| `gpt-4.1` | GPT-4.1 |
| `gpt-4.1-mini` | GPT-4.1 Mini |
| `gpt-4.1-nano` | GPT-4.1 Nano |
| `gpt-4o` | GPT-4o |
| `gpt-4o-mini` | GPT-4o Mini |

## API 端点

| 端点 | 说明 |
|------|------|
| `GET /health` | 健康检查 |
| `GET /v1/models` | 列出可用模型 |
| `POST /v1/responses` | Responses API (透传到 Codex 后端) |
| `POST /v1/chat/completions` | Chat Completions API (自动转换格式) |

## 环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `ACCESS_TOKEN` | ChatGPT accessToken (JWT) | - |
| `SESSION_TOKEN` | ChatGPT session cookie | - |
| `AUTH_FILE` | auth.json 文件路径 | `~/.codex/auth.json` |
| `ACCOUNT_ID` | ChatGPT 账号 ID | 自动从 token 解析 |
| `HOST` | 监听地址 | `0.0.0.0` |
| `PORT` | 监听端口 | `9090` |

## License

MIT
