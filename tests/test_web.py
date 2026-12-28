"""Web 接口联调测试：会话、流式返回与参数校验。"""

from __future__ import annotations

import json
import unittest

import web_app
from src.agent import TravelAgent
from src.llm_client import LLMClient


class TestWebApi(unittest.TestCase):
    def setUp(self) -> None:
        self.original_agent = web_app.agent
        web_app.agent = TravelAgent(
            prompt_version="v3",
            llm_client=LLMClient(api_key="", mock_mode=True),
        )
        self.client = web_app.app.test_client()

    def tearDown(self) -> None:
        web_app.agent = self.original_agent

    @staticmethod
    def _events(response) -> list[dict]:
        text = response.get_data(as_text=True)
        return [
            json.loads(line[5:].strip())
            for line in text.splitlines()
            if line.startswith("data:") and line[5:].strip()
        ]

    def test_config_reports_mock_mode_and_tools(self) -> None:
        payload = self.client.get("/api/config").get_json()
        self.assertTrue(payload["mock_mode"])
        self.assertTrue(payload["llm_configured"])
        self.assertIn("get_weather", payload["tools"])
        self.assertEqual(payload["current_provider"], "deepseek")
        self.assertIn("qwen", [provider["id"] for provider in payload["providers"]])

    def test_config_reports_missing_key(self) -> None:
        web_app.agent = TravelAgent(llm_client=LLMClient(api_key="", mock_mode=False))
        payload = self.client.get("/api/config").get_json()
        self.assertFalse(payload["mock_mode"])
        self.assertFalse(payload["llm_configured"])

    def test_chat_uses_the_given_session(self) -> None:
        response = self.client.post(
            "/api/chat",
            json={"message": "我想出去旅游散散心", "session_id": "unit_a"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ok"])
        self.assertEqual(len(web_app.agent._sessions["unit_a"]), 2)

        self.client.post("/api/chat", json={"message": "我想出去旅游散散心", "session_id": "unit_b"})
        self.client.post("/api/reset", json={"session_id": "unit_a"})
        self.assertNotIn("unit_a", web_app.agent._sessions)
        self.assertEqual(len(web_app.agent._sessions["unit_b"]), 2)

    def test_stream_returns_result_event(self) -> None:
        response = self.client.post(
            "/api/chat/stream",
            json={"message": "我想出去旅游散散心", "session_id": "unit_stream"},
        )
        self.assertEqual(response.status_code, 200)
        events = self._events(response)
        self.assertTrue(any(event["type"] == "result" for event in events))
        result = next(event for event in events if event["type"] == "result")
        self.assertFalse(result["data"]["blocked"])

    def test_validation_errors(self) -> None:
        empty = self.client.post("/api/chat", json={"message": "   "})
        self.assertEqual(empty.status_code, 400)

        too_long = self.client.post("/api/chat", json={"message": "a" * 5000})
        self.assertEqual(too_long.status_code, 400)

        invalid_prompt = self.client.post("/api/set_prompt", json={"prompt_version": "v999"})
        self.assertEqual(invalid_prompt.status_code, 400)

    def test_set_prompt_clears_sessions(self) -> None:
        self.client.post("/api/chat", json={"message": "我想出去旅游散散心", "session_id": "unit_prompt"})
        response = self.client.post("/api/set_prompt", json={"prompt_version": "v2"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["prompt_version"], "v2")
        self.assertNotIn("unit_prompt", web_app.agent._sessions)

    def test_llm_provider_switch_requires_key_then_switches(self) -> None:
        missing = self.client.post("/api/llm_config", json={"provider": "qwen"})
        self.assertEqual(missing.status_code, 400)
        self.assertIn("API Key", missing.get_json()["error"])

        response = self.client.post(
            "/api/llm_config",
            json={"provider": "qwen", "api_key": "sk-unit-test"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["current_provider"], "qwen")
        self.assertEqual(web_app.agent.llm.model, "qwen-plus")
        self.assertFalse(web_app.agent.llm.mock_mode)
        self.assertNotIn("sk-unit-test", response.get_data(as_text=True))

        # 同一平台再次切换时可以复用进程内密钥（请求体不需要重复携带）。
        again = self.client.post("/api/llm_config", json={"provider": "qwen"})
        self.assertEqual(again.status_code, 200)

        config = self.client.get("/api/config").get_json()
        self.assertEqual(config["current_provider"], "qwen")
        self.assertNotIn("sk-unit-test", json.dumps(config, ensure_ascii=False))

    def test_llm_provider_rejects_unknown_provider(self) -> None:
        response = self.client.post(
            "/api/llm_config",
            json={"provider": "unknown", "api_key": "sk-unit-test"},
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
