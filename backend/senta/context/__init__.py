"""上下文包：分层、组装、检索、压缩、快照、回滚。"""

from senta.context.layers import LAYER_DESCRIPTIONS, ContextLayer
from senta.context.manager import AssembledContext, ContextManager
from senta.context.retrieval import (
    HybridRetriever,
    RetrievalResult,
    VectorIndex,
    bigram_jaccard,
    cosine,
    default_retriever,
)
from senta.context.tokens import estimate_tokens, fits_budget

__all__ = [
    "ContextLayer", "LAYER_DESCRIPTIONS",
    "ContextManager", "AssembledContext",
    "estimate_tokens", "fits_budget",
    "HybridRetriever", "RetrievalResult", "VectorIndex",
    "bigram_jaccard", "cosine", "default_retriever",
]
