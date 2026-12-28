# 代码结构与模块关系

本文档对应当前代码，方便快速理解每个模块负责什么、彼此如何连接，以及本次整理改了什么。

## 1. 入口与调用链

当前只有 Web 入口 `web_app.py`。

```text
static/index.html + app.js + style.css
                 │
                 │ POST /api/chat/stream（SSE）
                 ▼
web_app.py
  ├─ 读取 /api/config、/api/set_prompt、/api/llm_config、/api/reset
  ├─ 校验 message、session_id
  └─ TravelAgent.chat_with_session
        │
        ├─ SafetyGuard.check_input
        ├─ Prompt + 会话历史
        ├─ LLMClient.chat ──► OpenAI 兼容接口或 Mock
        │       └─ 返回文本 / tool_calls
        ├─ ToolRegistry.execute
        │       ├─ get_date_info
        │       ├─ get_weather
        │       ├─ search_places_and_distance
        │       ├─ calculate_budget
        │       └─ search_travel_tips ──► VectorGuideRetriever
        ├─ SafetyGuard.inspect_tool_result
        ├─ SafetyGuard.check_output
        └─ 返回 AgentResponse
                 │
                 ▼
        SSE：tool_start / tool_end / done / result
```

`web_app.py` 只处理 HTTP、SSE 和会话 ID，不包含业务判断。模型、工具和安全规则都在 `src/` 中，浏览器只负责展示。

## 2. 模块说明

### `web_app.py`

Flask 服务入口。提供页面、配置、一次性对话、流式对话、清空会话、切换 Prompt 和模型平台的接口。

- 启动参数：`--mock`、`--prompt`、`--port`、`--host`、`--no-tools`。
- 聊天接口不接受 `prompt_version`，Prompt 只能通过 `/api/set_prompt` 切换，避免一次聊天请求偷偷改动全局配置。
- `/api/llm_config` 接收 `provider` 和可选的 `api_key`，调用 `LLMClient.switch_provider()`；密钥只保存在进程内，不在响应或配置接口中返回。
- `/api/chat/stream` 用后台线程执行智能体，主线程从队列读取事件并写入 SSE。
- 会话 ID 只允许字母、数字、下划线和连字符，最长 64 字符。
- 单条消息限制 4000 字。

### `src/agent.py`

智能体核心。

- `chat()`：单次推理，接收用户输入、可选历史和进度回调。
- `chat_with_session()`：按 `session_id` 读取并写回历史，保留最近 12 轮。
- 每个会话有独立锁，同一会话串行、不同会话并行。
- Function Calling 循环最多 `AGENT_MAX_STEPS` 步；达到上限后会要求模型基于已有工具结果直接总结。
- 支持通过 `register_tool()`、`set_knowledge_retriever()`、`add_post_hook()` 扩展。
- 如果模型最终没有返回文本，会给出明确的兜底回复，而不是显示空白。

### `src/llm_client.py`

模型调用层。

- 从环境变量或 `.env` 读取 `LLM_PROVIDER`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`。
- 统一输出 `LLMCompletion`，包含文本、工具调用和 Token。
- 缺失 Key、未安装 `openai` 时抛出 `LLMConfigError`。
- `LLM_MOCK_MODE` 或启动参数 `--mock` 会走本地模拟：不请求真实模型，但仍调用真实工具。
- Mock 模式会识别最新一轮中的城市、天数和预算，并同时调用日期、天气、景点、预算和攻略检索，便于验证完整链路。
- 支持在运行时切换平台，当前平台密钥保存在内存字典中；调用中的请求会继续使用旧客户端，不会被切换打断。

### `src/llm_providers.py`

模型平台目录。当前包含 DeepSeek（默认）、通义千问、智谱 GLM、Kimi、OpenAI，记录每个平台的默认 Base URL 与模型名。

### `src/tools.py`

工具定义与执行。

- `ToolRegistry` 保存工具 Schema 与处理函数，`execute()` 捕获异常并统一返回字典。
- 本地工具：日期、预算、攻略检索。
- 外部接口：天气（高德或 Open-Meteo）、景点（高德或本地库）、地理编码（Open-Meteo / Nominatim）。
- 外部接口失败时返回 `fallback` 或 `error`，由提示词和安全规则约束模型不要编造。
- 日期、预算和本地景点库不依赖任何 Key。
- `AMAP_API_KEY`、`TOOL_OFFLINE_MODE`、`TOOL_HTTP_TIMEOUT` 可调整外部查询行为。

### `src/rag.py`

本地攻略检索。

- 把城市的交通、美食、避坑和景点拆成 204 条文档。
- 使用中文字符 / 双字特征和英文数字词计算 TF-IDF，检索时按城市过滤，再做余弦相似度与景点名重排。
- 返回带 JSON Pointer 的 `passages`，例如 `data/city_guides.json#/cities/成都/pois/0`，方便引用和回查。
- 未收录城市返回 `fallback`，不生成虚构片段。

### `src/safety.py`

三阶段安全护栏。

- 输入：提示词注入、违法或危险出行、明显越界任务。
- 工具结果：失败或降级时加入 `_anti_hallucination_notice`。
- 输出：检查内部标记泄露；较长行程若没有边界说明，自动补充时效性提示。
- 具体规则集中在文件顶部的正则列表，新增规则时改列表即可。

### `src/prompts.py`

Prompt 版本库。

- `PROMPT_VERSIONS` 保存 `v1`、`v2`、`v2_5_failed`、`v3`。
- `get_system_prompt()` 会按当前日期注入运行时上下文。
- `PROMPT_ITERATION_RECORDS` 保留迭代说明，供评测和报告使用。
- 修改 Prompt 后，Web 页面的版本下拉框会从 `/api/config` 自动读取。

### `src/schemas.py`

返回结构定义。

- `ToolCallRecord`：工具调用记录。
- `SafetyEvent`：安全事件。
- `AgentMetadata`：模型、Prompt、步数、Token、Mock 状态。
- `AgentResponse`：统一返回对象，`to_dict()` 直接给前端。

### `static/`

- `index.html`：页面骨架、侧栏、欢迎区和输入区。
- `style.css`：纸面与墨色配色，避免大面积渐变和悬浮卡片；包含深色主题和移动端抽屉。
- `app.js`：加载配置、生成会话 ID、发送请求、解析 SSE、渲染 Markdown、工具轨迹、安全标记和主题。

### `data/city_guides.json`

15 座城市的景点、坐标、票价、室内外属性、闭馆标记、交通、美食和避坑资料。天气接口、景点工具和 RAG 共用这份数据。

### `tests/`

- `test_core.py`：Prompt、安全、工具、智能体循环。
- `test_rag.py`：检索器、引用回查、确定性排序。
- `test_web.py`：Web 配置、会话隔离、SSE、参数校验、Prompt 切换和模型平台切换。
- `eval_prompt_versions.py`：按 Prompt 版本批量评测。
- `eval_rag.py`：RAG 检索评测和旧版关键词基线对照。
- `questions_sample.json`、`rag_questions.json`：评测题集。

## 3. 本次整理内容

### 已删除或移走的内容

- 删除 `app.py`，不再维护命令行交互入口。
- 从 `src/tools.py` 移除未参与运行的 `LocalGuideRetriever`，只在 `tests/eval_rag.py` 中保留为评测基线。
- 删除 `src/safety.py` 的 `check_output(..., used_tools)` 死参数。
- 删除 `TravelAgent.get_session_history()` 等未使用的便捷接口。
- 删除 `src/llm_client.py` 中重复的 `.env` 解析兜底；项目依赖已包含 `python-dotenv`。
- 删除 `src/tools.py` 的网络请求 urllib 兜底；项目依赖已包含 `requests`。
- 删除历史 Gradio 元组格式的会话兼容代码，历史只接受 `role` / `content` 字典。
- 删除 `LLMCompletion` 中未被读取的 `finish_reason`、`latency_ms`、`mock_mode` 字段。
- 删除正常界面中的模式、Key 状态、固定免责声明和引导性标语；保留出错时的必要提示和输出中的安全说明。

### 已修复的对接问题

- 前端一直发送 `session_id`，但旧服务端固定使用一个会话。现在服务端按 `session_id` 隔离会话，前端每次加载和清空都会生成新会话。
- 旧版聊天接口会因请求里的 `prompt_version` 修改全局智能体，存在切换 Prompt 与并发请求互相影响的问题。现在只允许 `/api/set_prompt` 修改，并清空全部会话。
- 同一会话增加锁，避免连续消息写乱历史。
- Prompt 在单次推理开始时取快照，避免中途切换导致 Prompt 与元数据不一致。
- SSE 超时从 120 秒调到 300 秒，避免模型重试或工具查询较慢时误报超时。
- 模型返回空文本时补充兜底回复。
- 高德 POI 结果现在也会执行 `indoor_only` 和偏好排序，与本地景点结果行为一致。
- 景点偏好排序改按字符匹配，修复中文不分词时 `preference.split()` 基本失效的问题。
- Mock 模式增加攻略检索调用，并根据最新一轮消息更新城市、天数和预算，避免多轮修改沿用旧值。
- Mock 的日期默认从当天开始，和天气接口的起始日期一致；遇到周一会避开标注为闭馆的景点。
- 增加运行时的模型平台切换：Web 端选择平台并写入 API Key 即可切换到 DeepSeek、通义千问、智谱 GLM、Kimi 或 OpenAI；默认 DeepSeek。
- 模型切换对并发请求做了快照，避免一个请求执行途中被另一个请求的切换打断。
- 修复中文输入法组合输入时按 Enter 误发送的问题。
- 工具轨迹、安全徽章和 Markdown 输出统一做 HTML 转义。

### 界面调整

- 从通用聊天框改成“行程工作台”：左侧目的地与设置，右侧对话和输入区。
- 去掉 emoji 图标、强渐变、大面积圆角卡片和营销式文案。
- 使用纸面背景、墨绿主色、砖红强调色和宋体标题。
- 保留流式工具进度、工具轨迹、安全提示、Prompt 切换、模型平台切换和深浅色主题。
- 移动端侧栏改为抽屉，目的地列表可点击。

## 4. 已知边界

- 本地景点和攻略覆盖 15 座城市；未收录城市会得到 `fallback`，由模型给出通用建议并说明缺失数据。
- 天气、地理编码和高德接口需要网络；断网时会明确降级。
- `v1` 和 `v2` 是历史 Prompt，默认体验与正式版本使用 `v3`。
- RAG 是词面检索，不做神经网络语义匹配；问题措辞差异很大时可能检索不到。
- 页面输入的模型密钥只保存在当前服务进程内存中，服务重启后需要重新填写；需要长期使用时写入 `.env`。
- 服务使用 Flask 开发服务器，适合本机演示；公开部署应改用生产 WSGI 服务器并补充访问控制。
