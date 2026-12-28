# Web 接口与扩展说明

当前仓库只保留 Flask Web 入口。浏览器通过 `web_app.py` 的 JSON / SSE 接口调用 `src/agent.py` 中的 `TravelAgent`。模块划分见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 1. HTTP 接口

### GET `/api/config`

```json
{
  "prompt_versions": ["v1", "v2", "v2_5_failed", "v3"],
  "current_prompt": "v3",
  "tools": ["get_date_info", "get_weather", "search_places_and_distance", "calculate_budget", "search_travel_tips"],
  "model": "deepseek-chat",
  "current_provider": "deepseek",
  "providers": [
    {"id": "deepseek", "label": "DeepSeek", "model": "deepseek-chat"},
    {"id": "qwen", "label": "通义千问", "model": "qwen-plus"}
  ],
  "mock_mode": false,
  "llm_configured": true
}
```

`providers` 为当前支持的模型平台，前端据此生成下拉选项。`llm_configured` 在 Mock 模式下为 `true`；真实模式下表示当前平台是否存在可用 Key。配置接口不返回任何密钥。

### POST `/api/chat`

请求：

```json
{"message": "帮我规划成都3天行程，预算2000元", "session_id": "s_xxx"}
```

`message` 必填，`session_id` 可选，未传时使用 `web`。成功时返回 `AgentResponse.to_dict()` 并附加 `"ok": true`。消息为空、超长或缺少模型配置时返回 400；运行异常返回 500。

### POST `/api/chat/stream`

请求体与 `/api/chat` 相同。响应是 `text/event-stream`，每帧格式：

```text
data: {"type": "tool_start", "tool_name": "get_weather", "arguments": {...}, "step": 1}

data: {"type": "tool_end", "tool_name": "get_weather", "status": "success", "summary": "...", "latency_ms": 420}

data: {"type": "result", "data": {...AgentResponse...}}
```

事件类型：

| type | 含义 |
| --- | --- |
| `llm_thinking` | 模型开始新一轮推理 |
| `tool_start` | 开始执行工具 |
| `tool_end` | 工具返回，带状态、摘要和耗时 |
| `llm_force_finalize` | 达到步数上限，正在强制总结 |
| `done` | 智能体完成，带总耗时 |
| `result` | 最终 `AgentResponse` |
| `error` | 一般错误 |
| `config_error` | 模型配置错误 |

### POST `/api/set_prompt`

```json
{"prompt_version": "v2"}
```

只接受 `PROMPT_VERSIONS` 中的版本。切换后会清空全部会话，避免新旧 Prompt 的上下文混在一起。成功返回：

```json
{"ok": true, "prompt_version": "v2"}
```

### POST `/api/reset`

```json
{"session_id": "s_xxx"}
```

只清空指定会话。

### POST `/api/llm_config`

切换模型平台。请求：

```json
{"provider": "qwen", "api_key": "sk-xxx"}
```

`provider` 取 `/api/config` 返回的 `providers[].id`；`api_key` 可省略，省略时使用当前服务进程为该平台保存的密钥。首次切换到某个平台时必须提供密钥。成功返回当前平台和模型：

```json
{"ok": true, "current_provider": "qwen", "model": "qwen-plus"}
```

缺少密钥、平台不存在时返回 400。密钥只保存在 `LLMClient` 的进程内字典中，不写入 `.env`、不落盘、不会出现在任何接口响应中。切换到真实平台后 `mock_mode` 会变为 `false`。

## 2. AgentResponse

```json
{
  "reply": "## 成都 3 日行程...",
  "tool_calls": [
    {
      "step": 1,
      "tool_name": "get_weather",
      "arguments": {"city": "成都", "days": 3},
      "status": "success",
      "result_summary": "成都未来3天实时预报已获取...",
      "raw_result": {},
      "source": "Open-Meteo 实时气象接口",
      "latency_ms": 420
    }
  ],
  "safety_events": [
    {"stage": "output", "event_type": "disclaimer", "action": "annotated", "reason": "..."}
  ],
  "metadata": {
    "prompt_version": "v3",
    "model": "deepseek-chat",
    "total_steps": 2,
    "latency_ms": 3120,
    "prompt_tokens": 1000,
    "completion_tokens": 450,
    "total_tokens": 1450,
    "mock_mode": false
  },
  "blocked": false,
  "needs_clarification": false,
  "extra": {}
}
```

字段定义在 `src/schemas.py`。

## 3. 会话与并发

- 同一 `session_id` 的请求串行执行，不同会话可以并行。
- 每个会话保留最近 12 轮（24 条消息）。
- 被安全护栏拦截的输入不会写入会话历史。
- 页面每次打开、清空或切换 Prompt 都会生成新的 `session_id`；因此刷新页面后不会继续使用预览中的旧上下文。
- Prompt 是服务级配置；切换后所有会话都会被清空。

## 4. 扩展方式

以下示例中的 `agent` 指 `web_app.py` 中的全局 `TravelAgent` 实例。要让 Web 服务生效，应在 `agent = TravelAgent()` 之后注册。

### 新增工具

```python
def convert_currency(amount: float, currency: str) -> dict:
    return {"status": "success", "amount": amount, "currency": currency}

# 在 web_app.py 中 agent = TravelAgent() 之后执行
agent.register_tool(
    name="convert_currency",
    description="把外币金额换算成人民币",
    parameters={
        "type": "object",
        "properties": {
            "amount": {"type": "number"},
            "currency": {"type": "string"},
        },
        "required": ["amount", "currency"],
    },
    handler=convert_currency,
)
```

注册后，工具会进入下一轮推理的 `tools` 列表。前端 `static/app.js` 的 `TOOL_LABELS` 中没有的新工具会显示为“扩展工具”，需要中文名称时补一行即可。

### 替换攻略检索器

```python
from src.tools import BaseKnowledgeRetriever

class MyRetriever(BaseKnowledgeRetriever):
    def retrieve(self, city: str, query: str = "", top_k: int = 5) -> dict:
        return {"status": "success", "city": city, "source": "my-index", "passages": []}

# 在创建 agent 后调用
agent.set_knowledge_retriever(MyRetriever())
```

返回值至少包含 `status`、`city`、`source`；建议同时提供 `passages`，供模型在回复中引用。

### 挂载后置处理

```python
from src.schemas import AgentResponse


def review_hook(user_message: str, response: AgentResponse, history: list) -> AgentResponse:
    response.extra["reviewed"] = True
    return response


# 在创建 agent 后调用
agent.add_post_hook(review_hook)
```

适合做行程二次审校、提取地图点位或生成导出数据。`response.extra` 会原样进入 `/api/chat` 的 JSON 结果。

### 更换模型

页面左下角选择平台并填写 API Key 后点击“切换”即可，不需要重启。默认平台为 DeepSeek，支持 DeepSeek、通义千问、智谱 GLM、Kimi、OpenAI。也可以通过 `.env` 固定启动配置，不需要改代码：

```env
LLM_PROVIDER=deepseek
LLM_API_KEY=...
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
```

`.env` 方式还可以接入其他 OpenAI 兼容服务或本地 Ollama（填写对应的 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`）。`--mock` 不读取真实 Key。

## 5. 测试

```bash
python -m unittest discover -s tests -v
```

`tests/test_web.py` 覆盖配置、会话、SSE、参数校验、Prompt 切换和模型平台切换；`tests/test_core.py` 覆盖智能体、工具和安全；`tests/test_rag.py` 覆盖检索器。
