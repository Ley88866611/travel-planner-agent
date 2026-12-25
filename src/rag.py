"""本地旅游攻略 RAG：条目切分、稀疏向量召回、重排与来源引用。

检索流程：
1. 把城市攻略中的交通、每条美食、每条避坑、每个景点拆成独立文档；
2. 提取中文单字/双字特征与英文、数字词，计算 TF-IDF 权重并做 L2 归一化；
3. 查询时先限定城市，计算余弦相似度，再叠加景点名称匹配加分进行重排；
4. 返回带 JSON Pointer 来源定位的 passages，供大模型引用与人工核对。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Dict, List

from src.tools import BaseKnowledgeRetriever, _load_city_guides, _normalize_city_name

# 查询中的常见虚词/请求词不携带检索信息，过滤后避免"有""的"等高频字污染排序。
_STOPWORDS = {
    "的", "了", "吗", "呢", "吧", "啊", "和", "与", "及", "在", "去", "到", "有", "是",
    "我", "你", "他", "她", "它", "这", "那", "哪", "个", "几", "什么", "怎么", "如何",
    "可以", "一下", "推荐", "请问", "告诉", "我想", "需要", "怎么走", "多少钱",
}
# 口语同义改写：把用户常用说法补成库中使用的规范词，缓解字面不匹配。
_QUERY_EXPANSIONS = {
    "下雨": "雨天",
    "降雨": "雨天",
    "小雨": "雨天",
    "中雨": "雨天",
    "大雨": "雨天",
    "阵雨": "雨天",
    "避坑": "避坑 注意 预约",
    "门票": "门票 免费 抢票",
}


def _features(text: str, drop_stopwords: bool = False) -> Counter:
    """提取中文字符与双字特征，兼容英文和数字；查询侧可过滤虚词。"""
    words = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text.lower())
    features = []
    for word in words:
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            features.extend(word)
            features.extend(word[index:index + 2] for index in range(len(word) - 1))
        else:
            features.append(word)
    if drop_stopwords:
        features = [feature for feature in features if feature not in _STOPWORDS]
    return Counter(features)


def _expand_query(query: str) -> str:
    """对查询做轻量的同义词扩展，不改动原始语义。"""
    expanded = [query]
    for colloquial, canonical in _QUERY_EXPANSIONS.items():
        if colloquial in query:
            expanded.append(canonical)
    return " ".join(part for part in expanded if part.strip())


def _normalize_name(text: str) -> str:
    """只保留中文、字母和数字，便于景点名做去标点后的连续匹配。"""
    return "".join(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+", text.lower()))


def _longest_common_substring(a: str, b: str) -> int:
    """动态规划求两个字符串的最长公共子串长度（景点名很短，开销可忽略）。"""
    if not a or not b:
        return 0
    previous = [0] * (len(b) + 1)
    best = 0
    for char_a in a:
        current = [0] * (len(b) + 1)
        for index, char_b in enumerate(b, start=1):
            if char_a == char_b:
                current[index] = previous[index - 1] + 1
                best = max(best, current[index])
        previous = current
    return best


class VectorGuideRetriever(BaseKnowledgeRetriever):
    """使用本地 TF-IDF 向量与余弦相似度检索城市攻略。"""

    def __init__(self, guides: Dict[str, Any] | None = None) -> None:
        self.guides = guides if guides is not None else _load_city_guides()
        self.documents: List[Dict[str, Any]] = []
        for city, info in self.guides.get("cities", {}).items():
            def add(kind: str, text: str, pointer: str, payload: Any) -> None:
                self.documents.append({"city": city, "kind": kind, "text": text,
                                       "source": f"data/city_guides.json#/cities/{city}/{pointer}",
                                       "payload": payload})

            if info.get("transport_tips"):
                add("transport", "交通 出行 " + info["transport_tips"], "transport_tips", info["transport_tips"])
            for index, food in enumerate(info.get("food_highlights", [])):
                add("food", "美食 小吃 " + food, f"food_highlights/{index}", food)
            for index, tip in enumerate(info.get("pitfalls", [])):
                add("pitfall", "避坑 注意 预约 " + tip, f"pitfalls/{index}", tip)
            for index, poi in enumerate(info.get("pois", [])):
                text = " ".join(str(poi.get(key, "")) for key in ("name", "category", "area", "tip"))
                ticket = poi.get("ticket_cny")
                if ticket is not None:
                    text += " 门票 免费" if float(ticket) == 0 else f" 门票 {ticket}元"
                if poi.get("duration_h"):
                    text += f" 游玩时长 {poi['duration_h']}小时"
                if poi.get("indoor"):
                    text += " 室内 雨天"
                if poi.get("monday_closed"):
                    text += " 周一 闭馆"
                add("poi", text, f"pois/{index}", poi)

        counts = [_features(document["text"]) for document in self.documents]
        frequencies = Counter(feature for count in counts for feature in count)
        self.idf = {feature: math.log((1 + len(counts)) / (1 + frequency)) + 1
                    for feature, frequency in frequencies.items()}
        self.vectors = [self._vector(count) for count in counts]

    def _vector(self, counts: Counter) -> Dict[str, float]:
        weights = {feature: (1 + math.log(count)) * self.idf[feature]
                   for feature, count in counts.items() if feature in self.idf}
        norm = math.sqrt(sum(weight * weight for weight in weights.values()))
        return {feature: weight / norm for feature, weight in weights.items()} if norm else {}

    def retrieve(self, city: str, query: str = "", top_k: int = 5) -> Dict[str, Any]:
        city = _normalize_city_name(city)
        info = self.guides.get("cities", {}).get(city)
        if info is None:
            return {"status": "fallback", "city": city, "source": "本地攻略库未收录",
                    "message": "该城市暂无本地资料，请勿将通用建议当作已核实信息。", "tips": [], "passages": []}
        expanded_query = _expand_query(query)
        query_vector = self._vector(_features(expanded_query, drop_stopwords=True))
        normalized_query = _normalize_name(expanded_query)
        # 城市名已在检索时限定范围，若仍参与景点名匹配，会让所有以城市开头的景点都加分。
        normalized_city = _normalize_name(city)
        name_query = normalized_query.replace(normalized_city, "", 1) if normalized_city else normalized_query
        ranked = []
        for index, document in enumerate(self.documents):
            if document["city"] != city:
                continue
            similarity = sum(weight * self.vectors[index].get(feature, 0.0)
                             for feature, weight in query_vector.items())
            # 重排：景点全名命中给最高加分；部分名称命中按最长公共子串加分，
            # 使"故宫门票""熊猫基地"这类简称也能排到对应景点条目前面。
            name = document["payload"].get("name", "") if document["kind"] == "poi" else ""
            normalized_name = _normalize_name(name) if name else ""
            if normalized_name and normalized_name in name_query:
                bonus = 0.35
            elif normalized_name:
                common = _longest_common_substring(normalized_name, name_query)
                bonus = 0.08 * min(common, 4) if common >= 2 else 0.0
            else:
                bonus = 0.0
            score = similarity + bonus
            if not query.strip() or score > 0:
                ranked.append((score, index, document))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        if not query.strip() or not ranked:
            # 无偏好或没有字面命中时，混合不同类型返回该城市的默认条目，
            # 避免用户只输入城市名时返回空结果；未收录城市仍在上方直接 fallback。
            if not ranked:
                ranked = [(0.0, index, document) for index, document in enumerate(self.documents)
                          if document["city"] == city]
            priority = {"poi": 0, "transport": 1, "pitfall": 2, "food": 3}
            ranked.sort(key=lambda item: (priority[item[2]["kind"]], item[1]))
            groups = {kind: [item for item in ranked if item[2]["kind"] == kind] for kind in priority}
            ranked = [groups[kind][offset] for offset in range(max(map(len, groups.values()), default=0))
                      for kind in priority if offset < len(groups[kind])]
        selected = ranked[:max(0, top_k)]
        passages = [{"id": f"S{position}", "text": document["text"],
                     "source": document["source"], "score": round(score, 4)}
                    for position, (score, _, document) in enumerate(selected, 1)]
        return {"status": "success" if selected else "fallback", "city": city,
                "source": f"本地 TF-IDF 攻略检索 data/city_guides.json#{city}",
                "retrieval_method": "tfidf_cosine_name_rerank_v2", "passages": passages,
                "recommended_pois": [doc["payload"] for _, _, doc in selected if doc["kind"] == "poi"],
                "transport_tips": " ".join(doc["payload"] for _, _, doc in selected if doc["kind"] == "transport"),
                "food_highlights": [doc["payload"] for _, _, doc in selected if doc["kind"] == "food"],
                "pitfalls": [doc["payload"] for _, _, doc in selected if doc["kind"] == "pitfall"],
                "avg_daily_budget_cny": info.get("avg_daily_budget_cny", {}),
                "disclaimer": self.guides.get("metadata", {}).get("disclaimer", "")}
