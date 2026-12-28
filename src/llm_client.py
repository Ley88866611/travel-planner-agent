"""大模型调用封装。兼容 OpenAI 协议，统一返回文本、工具调用与 Token 统计。"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from src.llm_providers import (
    DEFAULT_PROVIDER_ID,
    get_provider,
    provider_id_for_base_url,
)


def load_env_file(env_path: Optional[str] = None) -> None:
    """加载项目根目录下的 .env，不覆盖已存在的系统环境变量。"""
    target = Path(env_path) if env_path else Path(__file__).resolve().parent.parent / ".env"
    if target.exists():
        load_dotenv(dotenv_path=target, override=False)


@dataclass
class LLMToolCall:
    """标准化后的大模型工具调用请求。"""

    id: str
    name: str
    arguments: str  # JSON 字符串


@dataclass
class LLMCompletion:
    """单次大模型调用的标准化返回对象。"""

    content: str = ""
    tool_calls: List[LLMToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model: str = ""


class LLMConfigError(RuntimeError):
    """大模型 API 配置缺失或无效时抛出的友好异常。"""


class LLMClient:
    """
    统一大模型客户端封装。
    支持 Function Calling（tools 参数）、失败重试及可观测统计。
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        timeout: Optional[float] = None,
        max_retries: int = 2,
        mock_mode: Optional[bool] = None,
        provider: Optional[str] = None,
    ) -> None:
        load_env_file()

        self._lock = threading.RLock()
        selected = (provider or os.environ.get("LLM_PROVIDER") or "").strip().lower()
        if not selected:
            base_hint = base_url if base_url is not None else os.environ.get("LLM_BASE_URL")
            selected = provider_id_for_base_url(base_hint) or DEFAULT_PROVIDER_ID
        provider_info = get_provider(selected)

        self.provider = provider_info.id
        self.api_key = (api_key if api_key is not None else os.environ.get("LLM_API_KEY", "")).strip()
        if provider is not None:
            resolved_base_url = base_url if base_url is not None else provider_info.base_url
            resolved_model = model if model is not None else provider_info.model
        else:
            resolved_base_url = base_url if base_url is not None else os.environ.get("LLM_BASE_URL", provider_info.base_url)
            resolved_model = model if model is not None else os.environ.get("LLM_MODEL", provider_info.model)
        self.base_url = resolved_base_url.strip()
        self.model = resolved_model.strip()
        self.temperature = (
            temperature if temperature is not None else float(os.environ.get("LLM_TEMPERATURE", "0.3"))
        )
        self.timeout = timeout if timeout is not None else float(os.environ.get("LLM_TIMEOUT", "60"))
        self.max_retries = max_retries

        if mock_mode is None:
            self.mock_mode = os.environ.get("LLM_MOCK_MODE", "false").lower() in ("1", "true", "yes")
        else:
            self.mock_mode = mock_mode

        self._client = None
        self._provider_keys: Dict[str, str] = {self.provider: self.api_key} if self.api_key else {}

    def _ensure_client_locked(self) -> Any:
        """在持有 self._lock 时延迟初始化客户端。"""
        if self._client is not None:
            return self._client

        if not self.api_key or self.api_key == "your_api_key_here":
            label = get_provider(self.provider).label
            raise LLMConfigError(
                f"未检测到有效的 {label} API Key，请在页面左下角的模型设置中填写后重试。"
            )

        try:
            from openai import OpenAI  # type: ignore
        except ImportError as exc:
            raise LLMConfigError(
                "未安装 openai 依赖库，请先运行：pip install -r requirements.txt"
            ) from exc

        self._client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
        )
        return self._client

    @property
    def is_configured(self) -> bool:
        """是否具备发起真实请求所需的 API Key。"""
        with self._lock:
            return bool(self.api_key) and self.api_key != "your_api_key_here"

    def switch_provider(self, provider_id: str, api_key: Optional[str] = None) -> None:
        """切换到指定平台。密钥只保存在当前进程内，不写入文件。"""
        provider = get_provider(provider_id)
        key = (api_key or "").strip()
        with self._lock:
            if key:
                self._provider_keys[provider.id] = key
            else:
                key = self._provider_keys.get(provider.id, "")
            if not key or key == "your_api_key_here":
                raise LLMConfigError(f"请输入 {provider.label} 的 API Key。")
            self.provider = provider.id
            self.api_key = key
            self.base_url = provider.base_url
            self.model = provider.model
            self.mock_mode = False
            self._client = None

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: Optional[float] = None,
    ) -> LLMCompletion:
        """执行一次对话补全请求，处理工具调用返回与简单网络重试。"""
        with self._lock:
            mock_mode = self.mock_mode
            if not mock_mode:
                client = self._ensure_client_locked()
                model = self.model
                default_temperature = self.temperature

        if mock_mode:
            return self._mock_chat(messages=messages, tools=tools)

        temp = default_temperature if temperature is None else temperature

        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temp,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = client.chat.completions.create(**kwargs)

                choice = resp.choices[0]
                msg = choice.message
                parsed_calls: List[LLMToolCall] = []
                if getattr(msg, "tool_calls", None):
                    for tc in msg.tool_calls:
                        parsed_calls.append(
                            LLMToolCall(
                                id=tc.id,
                                name=tc.function.name,
                                arguments=tc.function.arguments or "{}",
                            )
                        )

                usage = getattr(resp, "usage", None)
                return LLMCompletion(
                    content=(msg.content or "").strip(),
                    tool_calls=parsed_calls,
                    prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                    completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
                    total_tokens=getattr(usage, "total_tokens", 0) or 0,
                    model=getattr(resp, "model", model) or model,
                )
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                # 部分旧模型不支持 tools 参数时，自动降级为纯文本对话一次
                if tools and "tool" in str(exc).lower() and attempt == 0:
                    kwargs.pop("tools", None)
                    kwargs.pop("tool_choice", None)
                    continue
                if attempt < self.max_retries:
                    time.sleep(0.8 * (attempt + 1))

        raise RuntimeError(f"调用大模型接口失败（已重试 {self.max_retries} 次）：{last_err}") from last_err

    def _mock_chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> LLMCompletion:
        """
        本地模拟模式，用于无 Key 时的测试与演示。
        模拟“识别需求 -> 调用工具 -> 整理回复”的多步 Function Calling。
        """
        user_messages = [m.get("content", "") for m in messages if m.get("role") == "user"]
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        latest_user = user_messages[-1] if user_messages else ""
        full_user_text = " ".join(user_messages)

        known_cities = [
            "成都", "杭州", "西安", "北京", "上海", "重庆",
            "厦门", "苏州", "南京", "长沙", "青岛", "三亚", "哈尔滨", "大理", "广州",
        ]
        # 多轮修改时优先采用最新一轮给出城市、天数与预算。
        city = (
            next((c for c in known_cities if c in latest_user), "")
            or next((c for c in known_cities if c in full_user_text), "")
        )
        days_match = re.search(r"(\d+)\s*[天日]", latest_user) or re.search(r"(\d+)\s*[天日]", full_user_text)
        days = int(days_match.group(1)) if days_match else 0
        budget_match = re.search(r"(?:预算|大概|共|花)\s*(\d{3,6})", latest_user) or re.search(
            r"(\d{3,6})\s*(?:元|块|RMB|rmb)", latest_user
        )
        if budget_match is None:
            budget_match = re.search(r"(?:预算|大概|共|花)\s*(\d{3,6})", full_user_text) or re.search(
                r"(\d{3,6})\s*(?:元|块|RMB|rmb)", full_user_text
            )
        budget = int(budget_match.group(1)) if budget_match else 0

        # 缺少目的地，或首轮同时缺少天数和预算时，先追问。
        if not city or (days == 0 and budget == 0 and len(user_messages) == 1):
            reply = (
                "为了帮你定制更贴合实际的出行方案，还需要确认几个关键信息：\n"
                "1. **目的地与天数**：你计划去哪座城市、玩几天（以及大致出发日期）？\n"
                "2. **预算范围**：本次旅行的总预算或人均预算大约是多少元？\n"
                "3. **同行人与偏好**：几人同行？更偏爱自然风光、历史人文、地道美食还是轻松休闲？"
            )
            return LLMCompletion(
                content=reply,
                model="mock-travel-llm",
            )

        days = days or 3
        budget = budget or 2000

        # 第一步：尚未调用工具时，模拟模型发起并行工具调用
        if tools and not tool_messages:
            calls = [
                LLMToolCall(
                    id="mock_call_date",
                    name="get_date_info",
                    arguments=json.dumps({"start_date": "today", "days": days}, ensure_ascii=False),
                ),
                LLMToolCall(
                    id="mock_call_weather",
                    name="get_weather",
                    arguments=json.dumps({"city": city, "days": days}, ensure_ascii=False),
                ),
                LLMToolCall(
                    id="mock_call_poi",
                    name="search_places_and_distance",
                    arguments=json.dumps({"city": city, "preference": latest_user}, ensure_ascii=False),
                ),
                LLMToolCall(
                    id="mock_call_budget",
                    name="calculate_budget",
                    arguments=json.dumps(
                        {
                            "total_budget": budget,
                            "days": days,
                            "travelers": 1,
                            "transport_cost": min(int(budget * 0.25), 600),
                            "accommodation_per_night": min(int(budget * 0.35 / max(days - 1, 1)), 350),
                            "food_per_day": 120,
                            "ticket_total": 150,
                            "misc_cost": 100,
                        },
                        ensure_ascii=False,
                    ),
                ),
                LLMToolCall(
                    id="mock_call_tips",
                    name="search_travel_tips",
                    arguments=json.dumps({"city": city, "query": latest_user}, ensure_ascii=False),
                ),
            ]
            return LLMCompletion(
                content="",
                tool_calls=calls,
                model="mock-travel-llm",
            )

        # 第二步：读取工具真实返回结果，拼装结构化行程回复
        parsed_tools: Dict[str, Any] = {}
        for tm in tool_messages:
            try:
                parsed_tools[tm.get("name", "unknown")] = json.loads(tm.get("content", "{}"))
            except json.JSONDecodeError:
                parsed_tools[tm.get("name", "unknown")] = {}

        weather_data = parsed_tools.get("get_weather", {})
        poi_data = parsed_tools.get("search_places_and_distance", {})
        budget_data = parsed_tools.get("calculate_budget", {})
        date_data = parsed_tools.get("get_date_info", {})
        tips_data = parsed_tools.get("search_travel_tips", {})
        monday_note = "- 行程包含周一，已避开资料库中标注为周一闭馆的景点。\n" if date_data.get("has_monday") else ""

        pois = poi_data.get("pois", [])
        weather_note = weather_data.get("summary", "未获取到实时天气，请出发前查看当地气象预报。")
        weather_source = weather_data.get("source", "工具返回")
        budget_summary = budget_data.get("summary", f"参考预算 {budget} 元")
        dates_list = date_data.get("schedule_dates", [])
        passages = tips_data.get("passages", [])
        tip_line = (
            f"- 本地攻略参考：{passages[0]['text']}（来源：{passages[0]['source']}）"
            if passages
            else "- 本地攻略库暂无可用条目，出发前请再查官方信息。"
        )

        day_lines = []
        for idx in range(days):
            day_pois = pois
            if idx < len(dates_list) and dates_list[idx].get("is_monday"):
                open_pois = [p for p in pois if not p.get("monday_closed")]
                if open_pois:
                    day_pois = open_pois
            day_names = [p["name"] for p in day_pois[: max(days * 2, 4)]]
            d_label = (
                f"{dates_list[idx]['date']}（{dates_list[idx]['weekday']}）"
                if idx < len(dates_list)
                else f"第 {idx + 1} 天"
            )
            spot_a = day_names[(idx * 2) % len(day_names)] if day_names else f"{city}核心景点A"
            spot_b = day_names[(idx * 2 + 1) % len(day_names)] if len(day_names) > 1 else f"{city}特色街区B"
            day_lines.append(
                f"### Day {idx + 1}：{d_label}\n"
                f"- **上午**：游览 {spot_a}\n"
                f"- **下午**：前往 {spot_b}，顺路体验当地特色美食\n"
                f"- **雨天/备选方案**：若遇降雨可优先调整至室内博物馆或商业街区"
            )

        reply = (
            f"## {city} {days}日智能出行规划（预算 ¥{budget}）\n\n"
            f"### 1. 天气与出行提示（数据来源：{weather_source}）\n"
            f"- {weather_note}\n{monday_note}\n"
            f"### 2. 每日行程安排\n" + "\n\n".join(day_lines) + "\n\n"
            f"### 3. 预算核验（由 `calculate_budget` 工具精确计算）\n"
            f"- {budget_summary}\n\n"
            f"### 4. 本地攻略\n{tip_line}"
        )
        return LLMCompletion(
            content=reply,
            model="mock-travel-llm",
        )
