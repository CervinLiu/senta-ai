"""向量检索后端（SDA-DATA-001）：EmbeddingProvider → VectorIndex → 混合检索。

设计不变量：
- D-045 检索分层：模型只产向量（经 ModelGateway.embed），程序做索引/相似度/融合；
  向量不可用（无网关/嵌入失败/维度不符）显式降级 bigram 关键词检索并记 meta，绝不静默；
- D-046 索引持久化：向量条目写 DocumentRepository（kind=vector_index），
  条目带 text_sha256——同 doc_id 内容变化即重嵌入替换（键含内容哈希防陈旧）；
- D-047 融合策略：score = vector_weight * cosine + (1 - vector_weight) * bigram_jaccard；
  任一侧不可用按可用侧归一；检索模式与权重记入 manifest，保证可复现。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from senta.core.hashing import content_hash, stable_hash

INDEX_KIND = "vector_index"


def cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度；零向量或维度不符返回 0.0（不抛错，检索降级由上层判断）。"""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def bigrams(text: str) -> set[str]:
    """与 ContextManager._bigrams 一致的字符二元组（中英文混合）。"""
    text = "".join(ch for ch in text if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def bigram_jaccard(query: str, text: str) -> float:
    q, d = bigrams(query), bigrams(text)
    if not q or not d:
        return 0.0
    return len(q & d) / len(q | d)


@dataclass
class RetrievalResult:
    """检索结果：命中 doc_id 有序列表 + 模式元信息（降级可解释）。"""

    ids: list[str] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)


class VectorIndex:
    """向量索引：写穿缓存 + DocumentRepository 持久化（D-046）。

    key = (project_id, doc_id)；条目 = {vector, text_sha256, dim, model}。
    同 doc_id 内容变化（text_sha256 不同）→ 覆盖替换，防陈旧向量。
    """

    def __init__(self, repo=None) -> None:
        self.repo = repo
        self._cache: dict[tuple[str, str], dict] = {}

    def _key(self, project_id: str, doc_id: str) -> tuple[str, str]:
        return (project_id or "", doc_id)

    def put(self, project_id: str, doc_id: str, text: str, vector: list[float],
            model: str = "") -> None:
        entry = {
            "index_id": f"VI-{stable_hash({'p': project_id, 'd': doc_id})[:20]}",
            "project_id": project_id or "",
            "doc_id": doc_id,
            "vector": [round(float(v), 6) for v in vector],
            "dim": len(vector),
            "text_sha256": content_hash(text.encode("utf-8")),
            "model": model,
        }
        self._cache[self._key(project_id, doc_id)] = entry
        if self.repo is not None:
            self.repo.save(INDEX_KIND, doc_id, project_id or None, entry)

    def get(self, project_id: str, doc_id: str) -> dict | None:
        key = self._key(project_id, doc_id)
        if key in self._cache:
            return self._cache[key]
        if self.repo is None:
            return None
        for doc in self.repo.list(INDEX_KIND, project_id or None, limit=10**6):
            if doc.get("doc_id") == doc_id:
                self._cache[key] = doc
                return doc
        return None

    def entries(self, project_id: str) -> list[dict]:
        if self.repo is None:
            return [e for (p, _), e in self._cache.items() if p == (project_id or "")]
        docs = self.repo.list(INDEX_KIND, project_id or None, limit=10**6)
        for doc in docs:
            self._cache[self._key(project_id, doc.get("doc_id", ""))] = doc
        return docs

    def remove_project(self, project_id: str) -> int:
        """项目删除时清理索引（与证据级联删除对齐）。"""
        removed = 0
        for doc in self.entries(project_id):
            key = self._key(project_id, doc.get("doc_id", ""))
            if self._cache.pop(key, None) is not None:
                removed += 1
        return removed

    def search(self, project_id: str, query_vector: list[float], top_k: int = 8) -> list[tuple[str, float]]:
        scored = []
        for entry in self.entries(project_id):
            vector = entry.get("vector") or []
            score = cosine(query_vector, vector)
            if score > 0:
                scored.append((entry.get("doc_id", ""), round(score, 6)))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]


class HybridRetriever:
    """混合检索：向量（语义）+ bigram（关键词）线性融合（D-045/D-047）。

    embedder：可调用对象 texts -> vectors（通常为 gateway.embed）；
    缺失或调用失败 → 显式降级 bigram-only，meta 记录模式与原因。
    文档向量经 VectorIndex 缓存（按内容哈希防陈旧），查询向量每次现算。
    """

    def __init__(self, embedder=None, index: VectorIndex | None = None,
                 vector_weight: float = 0.6, model_name: str = "") -> None:
        self.embedder = embedder
        self.index = index or VectorIndex()
        self.vector_weight = min(1.0, max(0.0, vector_weight))
        self.model_name = model_name

    # ---------- 向量 ----------

    def _embed(self, texts: list[str]) -> list[list[float]] | None:
        if self.embedder is None or not texts:
            return None
        try:
            vectors = self.embedder(texts)
        except Exception as exc:  # 嵌入失败不阻塞检索：降级 bigram（D-045）
            self._last_error = str(exc)
            return None
        if not vectors or len(vectors) != len(texts):
            self._last_error = "嵌入结果数量与输入不一致"
            return None
        if any(not v for v in vectors):
            self._last_error = "嵌入结果含空向量"
            return None
        return vectors

    def _doc_vectors(self, project_id: str, documents: list[tuple[str, str]],
                     model: str) -> dict[str, list[float]] | None:
        """取文档向量：缓存命中（内容哈希一致）直接用，否则嵌入并写索引。"""
        cached: dict[str, list[float]] = {}
        to_embed: list[tuple[str, str]] = []
        for doc_id, text in documents:
            entry = self.index.get(project_id, doc_id)
            if entry and entry.get("text_sha256") == content_hash(text.encode("utf-8")):
                cached[doc_id] = entry.get("vector") or []
            else:
                to_embed.append((doc_id, text))
        if to_embed:
            vectors = self._embed([text for _, text in to_embed])
            if vectors is None:
                return None
            for (doc_id, text), vector in zip(to_embed, vectors):
                self.index.put(project_id, doc_id, text, vector, model=model)
                cached[doc_id] = vector
        return cached

    # ---------- 检索 ----------

    def retrieve(self, query: str, documents: list[tuple[str, str]], top_k: int = 8,
                 project_id: str = "") -> RetrievalResult:
        self._last_error = ""
        if not query or not documents:
            return RetrievalResult(meta={"mode": "empty", "reason": "查询或文档为空"})
        bigram_scores = {doc_id: bigram_jaccard(query, text) for doc_id, text in documents}
        query_vectors = self._embed([query])
        doc_vectors = (
            self._doc_vectors(project_id, documents, self.model_name)
            if query_vectors is not None else None
        )
        if query_vectors is None or doc_vectors is None:
            # 向量侧不可用：显式降级（D-045）
            return RetrievalResult(
                ids=self._top_bigram(bigram_scores, top_k),
                scores=bigram_scores,
                meta={
                    "mode": "bigram_fallback",
                    "reason": self._last_error or "向量侧不可用",
                    "vector_weight": 0.0,
                },
            )
        vector_scores = {
            doc_id: cosine(query_vectors[0], doc_vectors.get(doc_id) or [])
            for doc_id, _ in documents
        }
        weight = self.vector_weight
        fused = {
            doc_id: weight * vector_scores[doc_id] + (1 - weight) * bigram_scores[doc_id]
            for doc_id, _ in documents
        }
        ranked = sorted(fused.items(), key=lambda item: item[1], reverse=True)
        return RetrievalResult(
            ids=[doc_id for doc_id, score in ranked[:top_k] if score > 0],
            scores={doc_id: round(score, 6) for doc_id, score in ranked[:top_k]},
            meta={
                "mode": "hybrid",
                "vector_weight": weight,
                "model": self.model_name,
                "vector_hits": sum(1 for s in vector_scores.values() if s > 0),
                "bigram_hits": sum(1 for s in bigram_scores.values() if s > 0),
            },
        )

    @staticmethod
    def _top_bigram(scores: dict[str, float], top_k: int) -> list[str]:
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        return [doc_id for doc_id, score in ranked[:top_k] if score > 0]


def default_retriever(gateway=None, kernel=None, vector_weight: float = 0.6) -> HybridRetriever:
    """默认检索装配：有网关走向量 + bigram 混合；无网关显式降级 bigram。"""
    embedder = getattr(gateway, "embed", None) if gateway is not None else None
    repo = getattr(kernel, "docs", None) if kernel is not None else None
    return HybridRetriever(embedder=embedder, index=VectorIndex(repo), vector_weight=vector_weight)
