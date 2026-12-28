"""Web 服务入口。
只暴露 Flask 页面与 JSON/SSE 接口，智能体逻辑全部位于 src。
启动：python web_app.py [--mock] [--prompt v3] [--port 8000]
"""

from __future__ import annotations

import argparse
import json
import queue
import re
import sys
import threading
from typing import Any, Dict, Generator

from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context

from src.agent import TravelAgent
from src.llm_client import LLMConfigError
from src.llm_providers import list_providers
from src.prompts import PROMPT_VERSIONS

DEFAULT_SESSION_ID = "web"
MAX_MESSAGE_LENGTH = 4000
STREAM_IDLE_TIMEOUT_SECONDS = 300

app = Flask(__name__, static_folder="static", static_url_path="/static")
agent = TravelAgent()

# 前端迭代较快，静态资源禁用缓存，刷新即可看到新版本。
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.after_request
def _disable_cache(response: Response) -> Response:
    if request.path == "/" or request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


def _sse(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _json_body() -> Dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _session_id(data: Dict[str, Any]) -> str:
    raw = str(data.get("session_id", DEFAULT_SESSION_ID))
    cleaned = re.sub(r"[^0-9A-Za-z_-]", "", raw)[:64]
    return cleaned or DEFAULT_SESSION_ID


def _message(data: Dict[str, Any]) -> str:
    raw = data.get("message", "")
    return raw.strip() if isinstance(raw, str) else ""


@app.get("/")
def index() -> Response:
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/config")
def api_config() -> Response:
    return jsonify(
        {
            "prompt_versions": list(PROMPT_VERSIONS.keys()),
            "current_prompt": agent.prompt_version,
            "tools": agent.tool_registry.list_tools(),
            "model": agent.llm.model,
            "current_provider": agent.llm.provider,
            "providers": [
                {"id": provider.id, "label": provider.label, "model": provider.model}
                for provider in list_providers()
            ],
            "mock_mode": agent.llm.mock_mode,
            "llm_configured": bool(agent.llm.mock_mode or agent.llm.is_configured),
        }
    )


@app.post("/api/reset")
def api_reset() -> Response:
    agent.reset_session(_session_id(_json_body()))
    return jsonify({"ok": True})


@app.post("/api/set_prompt")
def api_set_prompt() -> Response:
    data = _json_body()
    version = str(data.get("prompt_version", "")).strip()
    try:
        agent.set_prompt_version(version)
    except ValueError as err:
        return jsonify({"ok": False, "error": str(err)}), 400
    agent.reset_all_sessions()
    return jsonify({"ok": True, "prompt_version": agent.prompt_version})


@app.post("/api/llm_config")
def api_llm_config() -> Response:
    data = _json_body()
    provider = str(data.get("provider", "")).strip()
    api_key = data.get("api_key", "")
    if not isinstance(api_key, str):
        api_key = ""
    try:
        agent.set_llm_provider(provider, api_key or None)
    except (ValueError, LLMConfigError) as err:
        return jsonify({"ok": False, "error": str(err)}), 400
    return jsonify(
        {
            "ok": True,
            "current_provider": agent.llm.provider,
            "model": agent.llm.model,
        }
    )


@app.post("/api/chat")
def api_chat() -> Response:
    data = _json_body()
    message = _message(data)
    if not message:
        return jsonify({"ok": False, "error": "message 不能为空"}), 400
    if len(message) > MAX_MESSAGE_LENGTH:
        return jsonify({"ok": False, "error": f"单条消息不超过 {MAX_MESSAGE_LENGTH} 字"}), 400

    try:
        resp = agent.chat_with_session(
            user_message=message,
            session_id=_session_id(data),
        )
    except LLMConfigError as err:
        return jsonify({"ok": False, "config_error": str(err)}), 400
    except Exception as err:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(err)}), 500

    payload = resp.to_dict()
    payload["ok"] = True
    return jsonify(payload)


@app.post("/api/chat/stream")
def api_chat_stream() -> Response:
    data = _json_body()
    message = _message(data)
    session_id = _session_id(data)

    def generate() -> Generator[str, None, None]:
        if not message:
            yield _sse({"type": "error", "message": "消息不能为空。"})
            return
        if len(message) > MAX_MESSAGE_LENGTH:
            yield _sse({"type": "error", "message": f"单条消息不超过 {MAX_MESSAGE_LENGTH} 字。"})
            return

        event_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        holder: Dict[str, Any] = {}

        def worker() -> None:
            try:
                holder["resp"] = agent.chat_with_session(
                    user_message=message,
                    session_id=session_id,
                    on_step=event_queue.put,
                )
            except LLMConfigError as err:
                holder["config_error"] = str(err)
            except Exception as err:  # noqa: BLE001
                holder["error"] = str(err)
            finally:
                event_queue.put({"type": "__done__"})

        threading.Thread(target=worker, daemon=True).start()

        while True:
            try:
                event = event_queue.get(timeout=STREAM_IDLE_TIMEOUT_SECONDS)
            except queue.Empty:
                yield _sse({"type": "error", "message": "请求超时，请稍后重试。"})
                return

            if event.get("type") == "__done__":
                if "config_error" in holder:
                    yield _sse({"type": "config_error", "message": holder["config_error"]})
                elif "error" in holder:
                    yield _sse({"type": "error", "message": holder["error"]})
                elif "resp" in holder:
                    yield _sse({"type": "result", "data": holder["resp"].to_dict()})
                else:
                    yield _sse({"type": "error", "message": "未生成有效回复，请重试。"})
                return

            yield _sse(event)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="智能旅行规划助手 Web 服务")
    parser.add_argument(
        "--prompt",
        default="v3",
        choices=list(PROMPT_VERSIONS.keys()),
        help="选择 System Prompt 版本（默认 v3）",
    )
    parser.add_argument("--mock", action="store_true", help="启用本地 Mock 模式（无需 LLM_API_KEY）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument("--no-tools", action="store_true", help="关闭外部工具调用")
    args = parser.parse_args()

    global agent
    agent = TravelAgent(
        prompt_version=args.prompt,
        enable_tools=not args.no_tools,
        mock_mode=True if args.mock else None,
    )

    mode_label = "Mock 演示" if agent.llm.mock_mode else f"真实模型（{agent.llm.model}）"
    print("=" * 62)
    print("  智能旅行规划助手 / Web 版")
    print(f"  运行模式：{mode_label}")
    print(f"  Prompt 版本：{agent.prompt_version}")
    print(f"  已注册工具：{', '.join(agent.tool_registry.list_tools())}")
    print(f"  访问地址：http://{args.host}:{args.port}")
    print("=" * 62)

    app.run(host=args.host, port=args.port, threaded=True, debug=False)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
