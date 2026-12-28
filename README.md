# 结合大模型的智能旅行规划系统

《智能系统》课程大作业 · 选题 8：旅行或出行规划助手。

系统根据用户给出的目的地、天数、日期、预算和偏好，调用日期、天气、景点、预算与本地攻略工具，生成带数据来源的行程方案。当前只保留 Web 入口，原 `app.py` 命令行交互已移除。

## 功能

- 多轮对话：信息不足时追问，已有目的地和天数时先出方案。
- 手写 Function Calling 循环：模型按需调用 5 个工具，工具调用过程实时显示在页面中。
- 日期与闭馆检查：本地日历推算，提醒周一博物馆闭馆。
- 天气查询：默认使用 Open-Meteo，配置 `AMAP_API_KEY` 后优先使用高德天气。
- 景点与距离：本地 15 座城市景点资料；配置高德 Key 时可查询实时 POI；支持 Haversine 距离与通勤估算。
- 预算核算：本地 Python 计算总额、人均、日均和超支差额。
- 攻略检索：本地 TF-IDF 检索，返回带 JSON Pointer 的引用片段。
- 安全护栏：输入阶段拦截提示词注入、危险请求和明显越界任务；工具失败时注入防幻觉提示；输出阶段检查内部标记并补充边界说明。
- 多版本 Prompt：保留 `v1`、`v2`、`v2_5_failed`、`v3`，可在页面切换做对比。
- 模型切换：左下角可切换 DeepSeek、通义千问、智谱 GLM、Kimi、OpenAI；选择平台后填写对应 API Key 即可切换，默认 DeepSeek。

详细模块说明见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，接口说明见 [docs/INTERFACE_GUIDE.md](docs/INTERFACE_GUIDE.md)，RAG 实现见 [docs/RAG_GUIDE.md](docs/RAG_GUIDE.md)。

## 数据流

```text
浏览器
  │  POST /api/chat/stream（SSE）
  ▼
web_app.py（Flask）
  │  会话 ID、参数校验、SSE 转发
  ▼
src/agent.py（TravelAgent）
  ├─ src/safety.py       输入安全检查
  ├─ src/prompts.py      System Prompt 与版本
  ├─ src/llm_client.py   OpenAI 兼容接口 / Mock / 运行时切换
  ├─ src/llm_providers.py 模型平台目录
  ├─ src/tools.py        工具注册与调度
  │    ├─ get_date_info
  │    ├─ get_weather
  │    ├─ search_places_and_distance
  │    ├─ calculate_budget
  │    └─ search_travel_tips → src/rag.py
  └─ src/schemas.py      AgentResponse 等返回结构
```

## 安装与配置

要求 Python 3.10 及以上。

```bash
pip install -r requirements.txt
```

复制环境变量模板，填入任一 OpenAI 兼容平台的 Key：

```bash
cp .env.example .env
```

```env
LLM_PROVIDER=deepseek
LLM_API_KEY=你的真实API_Key
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
```

也可以不写 `.env`，启动后在页面左下角选择模型平台并输入 API Key。`AMAP_API_KEY` 为可选项，留空不影响主要流程。真实模型模式还需要安装 `openai`，它已包含在 `requirements.txt` 中。

## 启动 Web

```bash
# 真实模型模式
python web_app.py

# 无 Key 演示：Mock 模型 + 真实工具与安全护栏
python web_app.py --mock

# 指定端口和初始 Prompt 版本
python web_app.py --prompt v3 --port 8000
```

打开 <http://127.0.0.1:8000>。页面包含目的地列表、Prompt 版本切换、大模型切换、工具列表、流式进度、工具轨迹、安全事件和深浅色主题。模型平台默认 DeepSeek；在左下角选择其他平台并输入 API Key 后立即生效，密钥只保存在当前服务进程内，不写入磁盘。

界面预览：

![首页](docs/screenshots/ui-home.png)

![对话与工具轨迹](docs/screenshots/ui-chat.png)

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/config` | 当前模型、Prompt 版本、工具、Mock 与 Key 状态 |
| POST | `/api/chat` | 一次性 JSON 对话，便于脚本调用 |
| POST | `/api/chat/stream` | SSE 流式对话，前端使用此接口 |
| POST | `/api/set_prompt` | 切换 Prompt 版本，并清空全部会话 |
| POST | `/api/llm_config` | 切换模型平台；请求体传 `provider` 和可选的 `api_key` |
| POST | `/api/reset` | 清空指定会话，请求体传 `session_id` |

聊天请求需要 `message` 和可选的 `session_id`。同一会话串行处理，不同会话可以并行；前端每次打开或清空页面时会生成新的会话 ID。

## 测试与评测

```bash
# 单元测试与 Web 接口联调测试
python -m unittest discover -s tests -v

# RAG 检索评测（32 题）
python tests/eval_rag.py --top-k 3

# Prompt 版本对比，无 Key 时可加 --mock
python tests/eval_prompt_versions.py --versions v1 v2 v3
```

评测结果写入 `tests/`，其中 `tests/eval_outputs/` 已在 `.gitignore` 中忽略。

## 目录结构

```text
travel-planner-agent/
├── README.md
├── requirements.txt
├── .env.example
├── web_app.py                  # Web 入口：Flask 页面 + JSON/SSE 接口
├── static/
│   ├── index.html              # 页面结构
│   ├── style.css               # 纸面风格样式与响应式布局
│   └── app.js                  # 会话、SSE、Markdown 与工具轨迹渲染
├── src/
│   ├── agent.py                # 智能体主循环、会话历史与扩展钩子
│   ├── llm_client.py           # 模型客户端、Mock 与配置读取
│   ├── llm_providers.py        # DeepSeek 等 OpenAI 兼容平台目录
│   ├── prompts.py              # Prompt 版本与迭代记录
│   ├── tools.py                # 工具注册表与 5 个工具
│   ├── rag.py                  # 本地 TF-IDF 攻略检索
│   ├── safety.py               # 输入 / 工具 / 输出安全检查
│   ├── schemas.py              # 返回数据结构
│   └── __init__.py
├── data/
│   └── city_guides.json        # 15 座城市景点、交通、美食与避坑资料
├── tests/
│   ├── test_core.py            # 核心逻辑与工具测试
│   ├── test_rag.py             # 检索器测试
│   ├── test_web.py             # Web 接口测试
│   ├── questions_sample.json   # 30 道对话测试题
│   ├── eval_prompt_versions.py # Prompt 版本评测
│   ├── eval_rag.py             # RAG 检索评测
│   ├── rag_questions.json      # 32 道检索标注题
│   └── rag_eval_results.json
├── docs/
│   ├── ARCHITECTURE.md         # 模块划分、调用关系与本次整理说明
│   ├── INTERFACE_GUIDE.md      # Web 接口与扩展方式
│   ├── RAG_GUIDE.md            # RAG 实现与评测结果
│   ├── PROMPT_ITERATION_LOG.md
│   ├── STAGE_TESTING_REPORT.md # 历史阶段报告
│   └── screenshots/            # 当前界面预览
└── 图/                         # 阶段测试时保存的旧界面与过程截图
```

## 常见问题

**模型无法调用。** 在页面左下角选择平台并填写对应 API Key 后点击“切换”；也可以在 `.env` 中配置 `LLM_PROVIDER`、`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL` 后重启服务。

**切换模型后密钥会保存吗。** 页面输入的密钥只保存在当前服务进程内，不写入 `.env` 或磁盘；服务重启后需要重新填写。需要长期使用时写入 `.env`。

**天气查询失败。** 页面会中断实时天气数据并明确说明，不会编造温度。可检查网络，或在 `.env` 中配置 `AMAP_API_KEY`。

**页面刷新后对话不见了。** 页面不保存浏览器端聊天记录，每次加载都会使用新的会话；服务端历史不会在刷新后继续使用。

**需要接入其他前端。** 当前仓库只维护 Flask Web 版，但 `TravelAgent` 与 `/api/*` 接口可复用，字段说明见 [docs/INTERFACE_GUIDE.md](docs/INTERFACE_GUIDE.md)。
