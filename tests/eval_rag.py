"""旅游攻略检索评测。用法见 README。"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.rag import VectorGuideRetriever  # noqa: E402
from src.tools import BaseKnowledgeRetriever, _load_city_guides, _normalize_city_name  # noqa: E402


class LocalGuideRetriever(BaseKnowledgeRetriever):
    """旧版关键词检索器，只用于评测中的基线对照。"""

    def __init__(self) -> None:
        self._data = _load_city_guides()

    def retrieve(self, city: str, query: str = "", top_k: int = 5) -> Dict[str, Any]:
        norm_city = _normalize_city_name(city)
        info = self._data.get("cities", {}).get(norm_city)
        if not info:
            return {"status": "fallback", "city": norm_city, "recommended_pois": []}
        keywords = [w for w in query.replace("，", " ").replace(",", " ").split() if w]
        scored = []
        for poi in info.get("pois", []):
            score = 1
            text = f"{poi['name']} {poi['category']} {poi['tip']} {poi['area']}"
            for keyword in keywords:
                if keyword in text:
                    score += 3
            if "雨" in query and poi.get("indoor"):
                score += 5
            scored.append((score, poi))
        scored.sort(key=lambda item: item[0], reverse=True)
        return {
            "status": "success",
            "city": norm_city,
            "source": f"本地旅游攻略库 data/city_guides.json#{norm_city}",
            "recommended_pois": [poi for _, poi in scored[:top_k]],
        }


def resolve_pointer(data: Dict[str, Any], source: str) -> Any:
    """解析 'data/city_guides.json#/a/b/0' 形式的 JSON Pointer，失败时抛出 KeyError。"""
    if "#/" not in source:
        raise KeyError(f"非法来源格式: {source}")
    pointer = source.split("#/", 1)[1]
    current: Any = data
    for raw_part in pointer.split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            current = current[int(part)]
        else:
            current = current[part]
    return current


def evaluate(retriever: Any, questions: List[Dict[str, Any]], top_k: int,
             data: Dict[str, Any]) -> Dict[str, Any]:
    """对给定检索器执行评测并返回指标与逐题明细。"""
    # 预热一次，避免首次导入/缓存影响耗时统计
    retriever.retrieve(city="成都", query="预热", top_k=1)
    total_elapsed = 0.0
    top1 = 0
    topk = 0
    fallback_ok = 0
    fallback_total = 0
    valid_sources = 0
    total_sources = 0
    details: List[Dict[str, Any]] = []
    for question in questions:
        start = time.perf_counter()
        result = retriever.retrieve(question["city"], question["query"], top_k)
        elapsed_ms = (time.perf_counter() - start) * 1000
        total_elapsed += elapsed_ms
        passages = result.get("passages", []) or []
        sources = [p.get("source", "") for p in passages]
        for source in sources:
            total_sources += 1
            try:
                resolve_pointer(data, source)
                valid_sources += 1
            except (KeyError, IndexError, TypeError, ValueError):
                pass
        expected_fallback = bool(question.get("expected_fallback"))
        if expected_fallback:
            fallback_total += 1
            ok = result.get("status") == "fallback" and len(passages) == 0
            fallback_ok += int(ok)
            details.append({"id": question["id"], "category": question["category"],
                            "city": question["city"], "query": question["query"],
                            "fallback_ok": ok, "sources": sources,
                            "latency_ms": round(elapsed_ms, 3)})
            continue
        expected = set(question.get("expected_sources", []))
        hit1 = bool(sources) and sources[0] in expected
        hitk = any(source in expected for source in sources[:top_k])
        top1 += int(hit1)
        topk += int(hitk)
        details.append({
            "id": question["id"], "category": question["category"],
            "city": question["city"], "query": question["query"],
            "expected_sources": sorted(expected), "sources": sources[:top_k],
            "top1_hit": hit1, "topk_hit": hitk,
            "latency_ms": round(elapsed_ms, 3),
        })
    answerable = len(questions) - fallback_total
    return {
        "total_questions": len(questions),
        "answerable_questions": answerable,
        "top1_hits": top1,
        "topk_hits": topk,
        "top1_accuracy": round(top1 / answerable, 4) if answerable else 0.0,
        "topk_accuracy": round(topk / answerable, 4) if answerable else 0.0,
        "citation_validity": round(valid_sources / total_sources, 4) if total_sources else 0.0,
        "fallback_accuracy": round(fallback_ok / fallback_total, 4) if fallback_total else 0.0,
        "avg_latency_ms": round(total_elapsed / len(questions), 3) if questions else 0.0,
        "details": details,
    }


def evaluate_local_baseline(questions: List[Dict[str, Any]], top_k: int,
                            data: Dict[str, Any]) -> Dict[str, Any]:
    """旧检索器只对景点（POI）排序，因此仅在标准答案全为 POI 的题目上比较。"""
    retriever = LocalGuideRetriever()
    poi_questions = [q for q in questions
                     if not q.get("expected_fallback")
                     and q.get("expected_sources")
                     and all("/pois/" in s for s in q["expected_sources"])]
    poi_name_by_source: Dict[str, str] = {}
    for city, info in data["cities"].items():
        for index, poi in enumerate(info.get("pois", [])):
            poi_name_by_source[f"data/city_guides.json#/cities/{city}/pois/{index}"] = poi["name"]
    top1 = 0
    topk = 0
    for question in poi_questions:
        result = retriever.retrieve(question["city"], question["query"], top_k)
        names = [p.get("name") for p in result.get("recommended_pois", [])]
        expected_names = {poi_name_by_source[s] for s in question["expected_sources"]
                          if s in poi_name_by_source}
        top1 += int(bool(names) and names[0] in expected_names)
        topk += int(any(name in expected_names for name in names[:top_k]))
    return {
        "poi_questions": len(poi_questions),
        "top1_hits": top1,
        "topk_hits": topk,
        "top1_accuracy": round(top1 / len(poi_questions), 4) if poi_questions else 0.0,
        "topk_accuracy": round(topk / len(poi_questions), 4) if poi_questions else 0.0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="旅游攻略 RAG 检索评测")
    parser.add_argument("--questions", default=str(ROOT / "tests" / "rag_questions.json"),
                        help="标注问题集路径")
    parser.add_argument("--top-k", type=int, default=3, help="评测时检索的片段数")
    parser.add_argument("--out", default=str(ROOT / "tests" / "rag_eval_results.json"),
                        help="评测结果 JSON 输出路径")
    args = parser.parse_args()

    questions = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    data = _load_city_guides()
    vector_metrics = evaluate(VectorGuideRetriever(data), questions, args.top_k, data)
    baseline_metrics = evaluate_local_baseline(questions, args.top_k, data)
    report = {
        "system": "VectorGuideRetriever (TF-IDF char/bigram cosine + name rerank)",
        "top_k": args.top_k,
        "metrics": {k: v for k, v in vector_metrics.items() if k != "details"},
        "local_baseline_poi_subset": baseline_metrics,
        "details": vector_metrics["details"],
    }
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "details"},
                     ensure_ascii=False, indent=2))
    print(f"详细逐题结果已写入: {output}")


if __name__ == "__main__":
    main()
