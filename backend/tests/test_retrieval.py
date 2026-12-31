"""向量检索测试（SDA-DATA-001）：余弦/融合/持久化/降级/上下文装配。

覆盖清单：
 1 余弦相似度与边界       2 索引 put/get/持久化      3 内容变化防陈旧
 4 混合融合排序           5 向量语义胜出（零词汇重叠）6 无 embedder 显式降级
 7 嵌入失败降级           8 ContextManager 检索装配  9 assemble manifest 记录
10 项目删除级联清理索引   11 SQLite 索引 roundtrip   12 API 上下文端点检索模式
"""

from __future__ import annotations

import pytest

from senta.context import ContextManager
from senta.context.retrieval import (
    HybridRetriever,
    VectorIndex,
    bigram_jaccard,
    cosine,
    default_retriever,
)
from senta.kernel import SdaKernel
from senta.models.gateway import ModelGateway
from senta.models.mock import MockAdapter

# ---------- 夹具 ----------


@pytest.fixture()
def kernel() -> SdaKernel:
    return SdaKernel(config={"storage": {"backend": "memory"}})


@pytest.fixture()
def project(kernel):
    return kernel.create_project("检索测试项目", "SDA-DATA-001")


def _vocab_embedder(vocab: dict[str, int], dim: int = 4):
    """确定性假嵌入：文本 → 词表 one-hot 求和（可构造语义胜出场景）。"""

    def embed(texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vec = [0.0] * dim
            for word, index in vocab.items():
                if word in text and index < dim:
                    vec[index] = 1.0
            vectors.append(vec)
        return vectors

    return embed


# ---------- 1 基础 ----------

def test_cosine_and_edges():
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine([0.0, 0.0], [1.0, 1.0]) == 0.0
    assert cosine([1.0, 2.0], [1.0]) == 0.0  # 维度不符返回 0，不抛错


def test_bigram_jaccard():
    assert bigram_jaccard("预算费用", "预算费用") == pytest.approx(1.0)
    assert 0 < bigram_jaccard("预算一万二", "费用预算") < 1
    assert bigram_jaccard("", "abc") == 0.0


# ---------- 2 索引 ----------

def test_index_put_get_search(kernel):
    index = VectorIndex(kernel.docs)
    index.put("p1", "d1", "预算一万二", [1.0, 0.0, 0.0, 0.0])
    index.put("p1", "d2", "场地周五", [0.7, 0.7, 0.0, 0.0])
    index.put("p1", "d3", "正交文档", [0.0, 0.0, 1.0, 0.0])
    hits = index.search("p1", [1.0, 0.0, 0.0, 0.0], top_k=3)
    assert [doc_id for doc_id, _ in hits] == ["d1", "d2"]  # 正交文档 score=0 不入结果
    assert hits[0][1] == pytest.approx(1.0)
    entry = index.get("p1", "d1")
    assert entry is not None and entry["dim"] == 4


def test_index_persists_across_instances(kernel):
    index = VectorIndex(kernel.docs)
    index.put("p1", "d1", "预算一万二", [1.0, 0.0, 0.0, 0.0])
    reloaded = VectorIndex(kernel.docs)
    hits = reloaded.search("p1", [0.9, 0.1, 0.0, 0.0])
    assert hits and hits[0][0] == "d1"


def test_index_stale_entry_replaced(kernel):
    index = VectorIndex(kernel.docs)
    index.put("p1", "d1", "预算一万二", [1.0, 0.0, 0.0, 0.0])
    # 同 doc_id 内容变化：检索路径按 text_sha256 判定需重嵌入
    retriever = HybridRetriever(embedder=_vocab_embedder({"预算": 0}), index=index)
    result = retriever.retrieve("预算", [("d1", "场地费另算")], project_id="p1")
    entry = index.get("p1", "d1")
    assert entry["vector"][0] == 0.0  # 新文本不含"预算"，向量被替换
    assert result.meta["mode"] == "hybrid"


# ---------- 3 混合检索 ----------

def test_hybrid_vector_beats_zero_lexical_overlap():
    retriever = HybridRetriever(
        embedder=_vocab_embedder({"预算": 0, "费用": 0, "场地": 1}),
        vector_weight=0.9,
    )
    result = retriever.retrieve(
        "预算",
        [("d1", "费用总计一万二"), ("d2", "场地在周五")],
        project_id="p1",
    )
    assert result.ids[0] == "d1"  # 零 bigram 重叠，纯向量胜出
    assert result.meta["mode"] == "hybrid"
    assert result.meta["vector_weight"] == 0.9


def test_fallback_without_embedder():
    retriever = HybridRetriever(embedder=None)
    result = retriever.retrieve("预算费用", [("d1", "预算费用明细"), ("d2", "无关内容")], project_id="p1")
    assert result.meta["mode"] == "bigram_fallback"
    assert result.ids == ["d1"]


def test_fallback_when_embedder_raises():
    def broken(texts):
        raise RuntimeError("嵌入服务不可用")

    retriever = HybridRetriever(embedder=broken)
    result = retriever.retrieve("预算", [("d1", "预算一万二")], project_id="p1")
    assert result.meta["mode"] == "bigram_fallback"
    assert "嵌入服务不可用" in result.meta["reason"]
    assert result.ids == ["d1"]


def test_empty_query_or_docs():
    retriever = HybridRetriever(embedder=_vocab_embedder({"a": 0}))
    assert retriever.retrieve("", [("d1", "abc")]).meta["mode"] == "empty"
    assert retriever.retrieve("abc", []).meta["mode"] == "empty"


# ---------- 4 ContextManager 装配 ----------

def test_context_manager_hybrid(kernel, project):
    kernel.register_evidence(project.project_id, "text", "预算一万二含保险".encode(), title="报价")
    kernel.register_evidence(project.project_id, "text", "场地周五可用".encode(), title="场地")
    manager = ContextManager(
        kernel, retriever=HybridRetriever(embedder=_vocab_embedder({"预算": 0, "费用": 0}))
    )
    result = manager.retrieve_detailed("预算", [("e1", "预算一万二含保险"), ("e2", "场地周五可用")])
    assert result.ids[0] == "e1"
    assert manager.last_retrieval_meta["mode"] == "hybrid"


def test_assemble_records_retrieval_mode(kernel, project):
    from senta.evidence import EvidenceIngestor

    EvidenceIngestor(kernel).ingest(
        project.project_id, "预算一万二含保险".encode(), "quote.txt", "text/plain", title="报价"
    )
    manager = ContextManager(kernel, retriever=HybridRetriever(embedder=None))
    assembled = manager.assemble(project.project_id, query="预算")
    assert assembled.manifest["retrieval"]["mode"] == "bigram_fallback"
    assert "相关证据" in assembled.sections


def test_default_retriever_with_mock_gateway(kernel, project):
    gateway = ModelGateway({"mock": MockAdapter()}, {"embedding": "mock"})
    retriever = default_retriever(gateway, kernel)
    result = retriever.retrieve("预算", [("d1", "预算一万二"), ("d2", "场地周五")],
                                project_id=project.project_id)
    assert result.meta["mode"] == "hybrid"
    # mock 嵌入为确定性哈希伪向量：相同文本得相同向量
    assert result.scores["d1"] > 0


def test_default_retriever_without_gateway(kernel):
    retriever = default_retriever(None, kernel)
    result = retriever.retrieve("预算", [("d1", "预算一万二")], project_id="p1")
    assert result.meta["mode"] == "bigram_fallback"
    assert result.ids == ["d1"]


# ---------- 5 级联与持久化 ----------

def test_project_delete_clears_index(kernel, project):
    index = VectorIndex(kernel.docs)
    index.put(project.project_id, "d1", "预算一万二", [1.0, 0.0])
    kernel.delete_project(project.project_id)
    assert index.entries(project.project_id) == []


def test_sqlite_index_roundtrip(tmp_path):
    config = {
        "storage": {
            "backend": "sqlite",
            "db_url": f"sqlite:///{tmp_path / 'retrieval.db'}",
            "object_dir": str(tmp_path / "objects"),
        }
    }
    kernel = SdaKernel(config=config)
    project = kernel.create_project("检索 SQLite 项目")
    index = VectorIndex(kernel.docs)
    index.put(project.project_id, "d1", "预算一万二", [1.0, 0.0, 0.0, 0.0])
    assert len(kernel.docs.list("vector_index", project_id=project.project_id)) == 1
    kernel.delete_project(project.project_id)
    assert kernel.docs.list("vector_index", project_id=project.project_id) == []


# ---------- 6 API ----------

def test_api_context_retrieval_mode(kernel, project):
    from fastapi.testclient import TestClient

    from senta.api.app import create_app
    from senta.core.config import load_config

    kernel.register_evidence(project.project_id, "text", "预算一万二含保险".encode(), title="报价")
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    client = TestClient(create_app(config))
    auth = {"X-API-Key": "test-key"}
    created = client.post("/v1/projects", json={"name": "检索 API 项目"}, headers=auth)
    project_id = created.json()["data"]["project_id"]
    client.post(
        f"/v1/projects/{project_id}/evidence",
        files={"file": ("quote.txt", "预算一万二含保险".encode(), "text/plain")},
        headers=auth,
    )
    resp = client.get(f"/v1/projects/{project_id}/context", params={"query": "预算"}, headers=auth)
    assert resp.status_code == 200, resp.text
    manifest = resp.json()["data"]["manifest"]
    assert manifest["retrieval"]["mode"] in ("hybrid", "bigram_fallback")
    assert "相关证据" in resp.json()["data"]["sections"]
