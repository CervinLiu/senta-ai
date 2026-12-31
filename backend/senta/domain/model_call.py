"""模型调用审计记录。

只保存路由、模型版本、实际 usage、费用、延迟和安全脱敏后的错误。不得保存提示词、
响应正文、reasoning_content、请求头或任何密钥。
"""

from __future__ import annotations

from senta.domain.base import SdaEntity


class ModelCall(SdaEntity):
    call_id: str
    trace_id: str
    # 数据最小归属：用于项目级用量与费用查询，禁止做跨项目汇总暴露。
    tenant_id: str = ""
    project_id: str = ""
    capability: str           # fast_chat / structured_extract / vision / ...
    adapter: str              # deepseek | kimi | mock | local
    provider: str = ""        # 仅审计用；业务逻辑禁止依赖供应商名
    model: str = ""
    prompt_template_version: str = ""
    # 以下是供应商响应 usage 的实际值；reasoning_tokens 是 output_tokens 的子集，不重复求和。
    input_tokens: int = 0
    output_tokens: int = 0
    input_cached_tokens: int = 0
    input_cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    # 只有收到可用 usage 且部署侧费率完整时才写 CNY 值；未知必须为 None，不得伪造 0。
    cost_cny: float | None = None
    cost_source: str = "unavailable"  # provider_usage | router_estimate | unavailable
    latency_ms: int = 0
    cache_hit: bool = False
    status: str = "succeeded"  # succeeded | failed | invalid_response | degraded
    result_hash: str = ""
    error: str | None = None
