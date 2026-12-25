"""
旅游攻略 RAG 检索器单元测试（Python 内置 unittest，零额外依赖即可运行）。

运行方式：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from src.rag import VectorGuideRetriever, _longest_common_substring, _normalize_name
from src.tools import ToolRegistry

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "city_guides.json"


def _resolve_pointer(document, pointer: str):
    """按 RFC 6901 解析 JSON Pointer，测试引用来源能否回查到原始数据。"""
    current = document
    for raw_part in pointer.split("/"):
        if raw_part == "":
            continue
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            current = current[int(part)]
        else:
            current = current[part]
    return current


class TestVectorGuideRetriever(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.guides = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        cls.retriever = VectorGuideRetriever()
        cls.raw_passages = cls.retriever.documents

    def test_index_covers_every_city_field(self) -> None:
        cities = self.guides["cities"]
        self.assertGreaterEqual(len(cities), 10)
        expected = 0
        for info in cities.values():
            expected += 1
            expected += len(info.get("food_highlights", []))
            expected += len(info.get("pitfalls", []))
            expected += len(info.get("pois", []))
        self.assertEqual(len(self.raw_passages), expected)
        self.assertGreaterEqual(len(self.raw_passages), 200)

    def test_exact_and_partial_poi_names_rank_first(self) -> None:
        cases = [
            ("北京", "故宫门票怎么预约", "/pois/0"),
            ("成都", "熊猫基地早上几点去", "/pois/0"),
            ("成都", "宽窄巷子", "/pois/1"),
            ("西安", "兵马俑门票", "/pois/0"),
        ]
        for city, query, suffix in cases:
            with self.subTest(city=city, query=query):
                result = self.retriever.retrieve(city, query, top_k=3)
                self.assertEqual(result["status"], "success")
                self.assertTrue(result["passages"][0]["source"].endswith(suffix))

    def test_rain_query_prefers_indoor_pois(self) -> None:
        result = self.retriever.retrieve("成都", "下雨天去哪里", top_k=3)
        self.assertEqual(result["status"], "success")
        top = result["recommended_pois"][0]
        self.assertTrue(top["indoor"])

    def test_transport_and_pitfall_intents(self) -> None:
        transport = self.retriever.retrieve("成都", "从成都市区怎么坐地铁去都江堰", top_k=3)
        self.assertIn("transport_tips", transport["passages"][0]["source"])
        pitfall = self.retriever.retrieve("成都", "有什么避坑的地方", top_k=3)
        self.assertIn("pitfalls/", pitfall["passages"][0]["source"])

    def test_unknown_city_returns_fallback_without_passages(self) -> None:
        result = self.retriever.retrieve("火星", "天气", top_k=3)
        self.assertEqual(result["status"], "fallback")
        self.assertEqual(result["passages"], [])
        self.assertIn("暂无本地资料", result["message"])

    def test_empty_or_no_keyword_query_returns_city_defaults(self) -> None:
        empty = self.retriever.retrieve("北京", "", top_k=3)
        self.assertEqual(empty["status"], "success")
        self.assertEqual(len(empty["passages"]), 3)
        self.assertEqual(len({p["source"].split("/")[-2] for p in empty["passages"]}), 3)

        no_keyword = self.retriever.retrieve("成都", "zzzz", top_k=3)
        self.assertEqual(no_keyword["status"], "success")
        self.assertEqual(len(no_keyword["passages"]), 3)
        self.assertTrue(all(p["score"] == 0.0 for p in no_keyword["passages"]))

    def test_top_k_and_score_order(self) -> None:
        result = self.retriever.retrieve("成都", "火锅 美食", top_k=2)
        self.assertEqual(len(result["passages"]), 2)
        scores = [p["score"] for p in result["passages"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_citation_pointers_resolve_back_to_source_data(self) -> None:
        queries = [
            ("北京", "故宫门票怎么预约"),
            ("成都", "熊猫基地 避坑 下雨"),
            ("哈尔滨", "冰雪大世界门票 冬季"),
            ("上海", "外滩夜景"),
        ]
        for city, query in queries:
            result = self.retriever.retrieve(city, query, top_k=5)
            for passage in result["passages"]:
                with self.subTest(city=city, query=query, source=passage["source"]):
                    prefix = "data/city_guides.json#/"
                    self.assertTrue(passage["source"].startswith(prefix))
                    pointer = passage["source"][len(prefix):]
                    resolved = _resolve_pointer(self.guides, pointer)
                    self.assertIsNotNone(resolved)

    def test_name_matching_helpers(self) -> None:
        self.assertEqual(_normalize_name("成都·大熊猫繁育研究基地"), "成都大熊猫繁育研究基地")
        self.assertEqual(_longest_common_substring("故宫博物院", "故宫门票"), 2)
        self.assertEqual(_longest_common_substring("", "故宫"), 0)

    def test_registry_uses_vector_retriever_and_returns_citations(self) -> None:
        registry = ToolRegistry()
        self.assertIsInstance(registry._retriever, VectorGuideRetriever)
        result, milliseconds = registry.execute(
            "search_travel_tips", {"city": "成都", "query": "熊猫基地"}
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["retrieval_method"], "tfidf_cosine_name_rerank_v2")
        self.assertGreaterEqual(milliseconds, 0)
        self.assertTrue(result["passages"][0]["source"].startswith("data/city_guides.json#/"))


if __name__ == "__main__":
    unittest.main()
