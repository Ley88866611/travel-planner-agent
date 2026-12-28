"""智能体核心：安全校验、工具调用循环、多轮会话与输出整理。"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from src.llm_client import LLMClient, load_env_file
from src.prompts import get_system_prompt
from src.safety import SafetyGuard
from src.schemas import AgentMetadata, AgentResponse, SafetyEvent, ToolCallRecord
from src.tools import BaseKnowledgeRetriever, ToolRegistry


PostHookFn = Callable[[str, AgentResponse, List[Dict[str, str]]], AgentResponse]
StepCallbackFn = Callable[[Dict[str, Any]], None]


def _summarize_tool_result(tool_name: str, result: Dict[str, Any]) -> str:
    """把工具返回的 JSON 压成一行摘要，供前端展示工具轨迹。"""
    status = result.get("status", "success")
    if status == "error":
        return f"调用失败：{result.get('error', '未知错误')}"
    if "summary" in result and result["summary"]:
        return str(result["summary"])
    if tool_name == "get_date_info":
        dates = result.get("schedule_dates", [])
        if dates:
            return f"已推算 {dates[0]['date']}({dates[0]['weekday']}) 起共 {len(dates)} 天；{result.get('monday_warning', '')}"
    if tool_name == "search_places_and_distance":
        count = result.get("poi_count", len(result.get("pois", [])))
        dist = result.get("distance_estimate")
        dist_str = (
            f"，两地路网估算约 {dist['estimated_road_km']} km（公共交通约 {dist['estimated_transit_min']} 分钟）"
            if isinstance(dist, dict) and "estimated_road_km" in dist
            else ""
        )
        return f"检索到 {count} 个景点/地点{dist_str}"
    if tool_name == "search_travel_tips":
        city = result.get("city", "")
        pitfalls = len(result.get("pitfalls", []))
        return f"已检索「{city}」交通/美食与 {pitfalls} 条避坑攻略"
    return f"执行完成（status={status}）"


class TravelAgent:
    """旅行规划智能体。工具与 LLM 均可替换，便于测试和扩展。"""

    def __init__(
        self,
        llm_client: Optional[LLMClient] = None,
        tool_registry: Optional[ToolRegistry] = None,
        safety_guard: Optional[SafetyGuard] = None,
        prompt_version: Optional[str] = None,
        max_steps: Optional[int] = None,
        enable_tools: bool = True,
        enable_safety: bool = True,
        mock_mode: Optional[bool] = None,
    ) -> None:
        load_env_file()
        self.llm = llm_client or LLMClient(mock_mode=mock_mode)
        self.tool_registry = tool_registry or ToolRegistry()
        self.safety = safety_guard or SafetyGuard()

        self.prompt_version = (
            prompt_version or os.environ.get("AGENT_PROMPT_VERSION", "v3")
        ).strip().lower()
        self.max_steps = max_steps or int(os.environ.get("AGENT_MAX_STEPS", "6"))
        self.enable_tools = enable_tools
        self.enable_safety = enable_safety

        # 会话历史与单会话锁：同一会话串行处理，不同会话可以并行。
        self._sessions: Dict[str, List[Dict[str, str]]] = {}
        self._session_locks: Dict[str, threading.Lock] = {}
        self._sessions_guard = threading.Lock()
        self._post_hooks: List[PostHookFn] = []

    # --------------------------------------------------------------------------
    # 扩展与配置接口
    # --------------------------------------------------------------------------
    def set_prompt_version(self, version: str) -> None:
        """动态切换 Prompt 版本（v1 / v2 / v2_5_failed / v3），便于对比实验。"""
        # 校验版本号有效性
        get_system_prompt(version)
        self.prompt_version = version.lower().strip()

    def set_llm_provider(self, provider: str, api_key: Optional[str] = None) -> None:
        """切换模型平台；api_key 省略时沿用该平台已保存在内存中的密钥。"""
        self.llm.switch_provider(provider, api_key)

    def register_tool(
        self,
        name: str,
        description: str,
        parameters: Dict[str, Any],
        handler: Callable[..., Dict[str, Any]],
    ) -> None:
        """注册自定义工具，后续对话会把它加入模型的 tools 列表。"""
        self.tool_registry.register(name, description, parameters, handler)

    def set_knowledge_retriever(self, retriever: BaseKnowledgeRetriever) -> None:
        """替换底层攻略检索器（例如升级为向量 RAG 检索）。"""
        self.tool_registry.set_retriever(retriever)

    def add_post_hook(self, hook: PostHookFn) -> None:
        """添加后置处理钩子，可用于行程评审、结构化数据提取等。"""
        self._post_hooks.append(hook)

    def reset_session(self, session_id: str = "default") -> None:
        """清空指定会话的历史记录。"""
        with self._session_lock(session_id):
            with self._sessions_guard:
                self._sessions.pop(session_id, None)

    def reset_all_sessions(self) -> None:
        """清空全部会话，用于切换 Prompt 版本后避免上下文混用。"""
        with self._sessions_guard:
            session_ids = list(self._sessions)
        for session_id in session_ids:
            self.reset_session(session_id)

    # --------------------------------------------------------------------------
    # 主对话入口（无状态 + 有状态双接口）
    # --------------------------------------------------------------------------
    def chat_with_session(
        self,
        user_message: str,
        session_id: str = "default",
        on_step: Optional[StepCallbackFn] = None,
    ) -> AgentResponse:
        """有状态多轮对话入口：自动维护 session_id 对应的历史上下文。"""
        with self._session_lock(session_id):
            history = self._sessions.setdefault(session_id, [])
            resp = self.chat(user_message=user_message, history=history, on_step=on_step)
            if not resp.blocked:
                history.append({"role": "user", "content": user_message})
                history.append({"role": "assistant", "content": resp.reply})
                # 只保留最近 12 轮（24 条消息），避免上下文无限增长。
                if len(history) > 24:
                    del history[:-24]
            return resp

    def chat(
        self,
        user_message: str,
        history: Optional[List[Dict[str, str]]] = None,
        on_step: Optional[StepCallbackFn] = None,
    ) -> AgentResponse:
        """单次推理入口。不修改传入的 history，返回统一的 AgentResponse。"""
        t0 = time.perf_counter()
        safety_events: List[SafetyEvent] = []
        tool_records: List[ToolCallRecord] = []
        clean_history = self._normalize_history(history)
        prompt_version = self.prompt_version

        # 阶段 1：输入前置安全与边界护栏
        if self.enable_safety:
            allowed, refused_reply, in_events = self.safety.check_input(user_message)
            safety_events.extend(in_events)
            if not allowed and refused_reply is not None:
                blocked_response = AgentResponse(
                    reply=refused_reply,
                    tool_calls=[],
                    safety_events=safety_events,
                    blocked=True,
                    metadata=AgentMetadata(
                        prompt_version=prompt_version,
                        model=self.llm.model,
                        total_steps=0,
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                        mock_mode=self.llm.mock_mode,
                    ),
                )
                self._emit(
                    on_step,
                    {"type": "done", "latency_ms": blocked_response.metadata.latency_ms if blocked_response.metadata else 0},
                )
                return blocked_response

        # 阶段 2：组装 System Prompt 与多轮上下文
        system_prompt = get_system_prompt(prompt_version)
        messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        messages.extend(clean_history)
        messages.append({"role": "user", "content": user_message})

        tools_schema = self.tool_registry.get_openai_tools() if self.enable_tools else None

        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_tokens = 0
        final_reply = ""
        used_model = self.llm.model
        steps_taken = 0

        # 阶段 3：手写原生 Function Calling 多步推理循环
        for step in range(1, self.max_steps + 1):
            steps_taken = step
            self._emit(on_step, {"type": "llm_thinking", "step": step})

            completion = self.llm.chat(messages=messages, tools=tools_schema)
            used_model = completion.model or used_model
            total_prompt_tokens += completion.prompt_tokens
            total_completion_tokens += completion.completion_tokens
            total_tokens += completion.total_tokens

            # 若模型未请求调用工具，则本轮内容即为最终回复，退出循环
            if not completion.tool_calls:
                final_reply = completion.content
                break

            # 模型请求了 1 个或多个工具：先将 assistant 的 tool_calls 消息写入上下文
            messages.append(
                {
                    "role": "assistant",
                    "content": completion.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        }
                        for tc in completion.tool_calls
                    ],
                }
            )

            # 逐个执行工具并把真实结果回灌给模型
            for tc in completion.tool_calls:
                parsed_args = self._safe_parse_json(tc.arguments)
                self._emit(
                    on_step,
                    {
                        "type": "tool_start",
                        "step": step,
                        "tool_name": tc.name,
                        "arguments": parsed_args,
                    },
                )

                raw_result, tool_ms = self.tool_registry.execute(tc.name, parsed_args)

                if self.enable_safety:
                    raw_result, tool_safety_events = self.safety.inspect_tool_result(tc.name, raw_result)
                    safety_events.extend(tool_safety_events)

                record = ToolCallRecord(
                    step=step,
                    tool_name=tc.name,
                    arguments=parsed_args,
                    status=str(raw_result.get("status", "success")),
                    result_summary=_summarize_tool_result(tc.name, raw_result),
                    raw_result=raw_result,
                    source=str(raw_result.get("source", "")),
                    latency_ms=tool_ms,
                )
                tool_records.append(record)

                self._emit(
                    on_step,
                    {
                        "type": "tool_end",
                        "step": step,
                        "tool_name": tc.name,
                        "status": record.status,
                        "summary": record.result_summary,
                        "latency_ms": tool_ms,
                    },
                )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(raw_result, ensure_ascii=False),
                    }
                )
        else:
            # 达到最大步数仍未给出文本结论：强制不带 tools 汇总一次，防止死循环或返回空串
            self._emit(on_step, {"type": "llm_force_finalize", "step": self.max_steps + 1})
            messages.append(
                {
                    "role": "user",
                    "content": "请基于以上已经获取到的全部工具信息，直接整理并输出最终的完整旅行规划方案，不要再继续调用工具。",
                }
            )
            final_comp = self.llm.chat(messages=messages, tools=None)
            used_model = final_comp.model or used_model
            final_reply = final_comp.content
            total_prompt_tokens += final_comp.prompt_tokens
            total_completion_tokens += final_comp.completion_tokens
            total_tokens += final_comp.total_tokens

        if not final_reply.strip():
            final_reply = "这次没有生成有效回复。请换一种说法，或补充目的地、天数和预算后再试。"

        # 阶段 4：输出后置安全与边界声明校验
        if self.enable_safety:
            final_reply, out_events = self.safety.check_output(
                reply=final_reply,
            )
            safety_events.extend(out_events)

        needs_clarification = (
            not tool_records
            and len(final_reply) < 350
            and ("？" in final_reply or "?" in final_reply)
        )

        response = AgentResponse(
            reply=final_reply,
            tool_calls=tool_records,
            safety_events=safety_events,
            blocked=False,
            needs_clarification=needs_clarification,
            metadata=AgentMetadata(
                prompt_version=prompt_version,
                model=used_model,
                total_steps=steps_taken,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                prompt_tokens=total_prompt_tokens,
                completion_tokens=total_completion_tokens,
                total_tokens=total_tokens,
                mock_mode=self.llm.mock_mode,
            ),
        )

        # 阶段 5：执行后置处理钩子
        for hook in self._post_hooks:
            response = hook(user_message, response, clean_history)

        self._emit(on_step, {"type": "done", "latency_ms": response.metadata.latency_ms if response.metadata else 0})
        return response

    @staticmethod
    def _normalize_history(history: Optional[List[Dict[str, Any]]]) -> List[Dict[str, str]]:
        """只保留合法的 user/assistant 历史消息。"""
        if not history:
            return []
        normalized: List[Dict[str, str]] = []
        for item in history:
            if isinstance(item, dict) and "role" in item and "content" in item:
                role = str(item["role"])
                if role in ("user", "assistant"):
                    normalized.append({"role": role, "content": str(item["content"])})
        return normalized

    def _session_lock(self, session_id: str) -> threading.Lock:
        with self._sessions_guard:
            return self._session_locks.setdefault(session_id, threading.Lock())

    @staticmethod
    def _safe_parse_json(raw: str) -> Dict[str, Any]:
        if not raw:
            return {}
        try:
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else {"value": obj}
        except json.JSONDecodeError:
            return {"raw_arguments": raw}

    @staticmethod
    def _emit(callback: Optional[StepCallbackFn], event: Dict[str, Any]) -> None:
        if callback is not None:
            try:
                callback(event)
            except Exception:  # noqa: BLE001
                pass
