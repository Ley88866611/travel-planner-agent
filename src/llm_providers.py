"""可在页面中切换的 OpenAI 兼容模型平台。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass(frozen=True)
class LLMProvider:
    id: str
    label: str
    base_url: str
    model: str


DEFAULT_PROVIDER_ID = "deepseek"

PROVIDERS: Dict[str, LLMProvider] = {
    "deepseek": LLMProvider(
        id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        model="deepseek-chat",
    ),
    "qwen": LLMProvider(
        id="qwen",
        label="通义千问",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model="qwen-plus",
    ),
    "zhipu": LLMProvider(
        id="zhipu",
        label="智谱 GLM",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        model="glm-4-flash",
    ),
    "kimi": LLMProvider(
        id="kimi",
        label="Kimi",
        base_url="https://api.moonshot.cn/v1",
        model="moonshot-v1-8k",
    ),
    "openai": LLMProvider(
        id="openai",
        label="OpenAI",
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
    ),
}


def get_provider(provider_id: str) -> LLMProvider:
    key = (provider_id or "").strip().lower()
    try:
        return PROVIDERS[key]
    except KeyError as exc:
        supported = ", ".join(PROVIDERS)
        raise ValueError(f"不支持的模型平台 '{provider_id}'，可选值：{supported}") from exc


def list_providers() -> List[LLMProvider]:
    return list(PROVIDERS.values())


def provider_id_for_base_url(base_url: Optional[str]) -> Optional[str]:
    target = (base_url or "").strip().rstrip("/")
    if not target:
        return None
    for provider in PROVIDERS.values():
        if provider.base_url.rstrip("/") == target:
            return provider.id
    return None
