"""模型包：ModelGateway、适配器、能力标签、多维路由器。"""

from senta.models.base import ModelAdapter, ModelRequest, ModelResponse
from senta.models.capabilities import ALL_CAPABILITIES, Capability
from senta.models.gateway import ModelGateway
from senta.models.mock import MockAdapter
from senta.models.openai_compat import OpenAICompatAdapter
from senta.models.router import ModelRouter, RouteDecision, RoutingCandidate

__all__ = [
    "ModelAdapter", "ModelRequest", "ModelResponse",
    "Capability", "ALL_CAPABILITIES",
    "ModelGateway", "MockAdapter", "OpenAICompatAdapter",
    "ModelRouter", "RouteDecision", "RoutingCandidate",
]
