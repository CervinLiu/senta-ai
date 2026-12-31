"""评估包。

两套案例：
- `cases.py` 决策引擎案例（评分/约束/第三方案/情景/自决分支质量）；
- `subsystem_cases.py` 子系统回归案例（微调/硬件/撤销复盘/连接器审计/租户隔离的治理契约）。

`run_evaluation()` 合并输出统一报告（total/passed/pass_rate/failures/categories）。
"""

from senta.evaluation.cases import CASES, run_evaluation as _run_engine
from senta.evaluation.subsystem_cases import (
    SUBSYSTEM_CASES,
    run_subsystem_evaluation,
)

__all__ = ["CASES", "SUBSYSTEM_CASES", "run_evaluation", "run_subsystem_evaluation"]


def _make_ctx() -> dict:
    """每个案例一套全新隔离环境（memory 存储，互不污染）。"""
    from fastapi.testclient import TestClient

    from senta.api.app import create_app
    from senta.connectors.hardware import (
        HardwareBridge,
        MockHardwareConnector,
        default_mock_devices,
    )
    from senta.core.config import load_config
    from senta.kernel import SdaKernel
    from senta.storage.base import MemoryStorageAdapter

    def make_kernel() -> SdaKernel:
        return SdaKernel(
            config={"profile": "test", "storage": {"backend": "memory"},
                    "decision": {"hard_constraint_action": "eliminate"},
                    "api": {}, "logging": {}, "governance": {}},
            storage=MemoryStorageAdapter(),
        )

    def make_client() -> TestClient:
        config = load_config("test", apply_env=False)
        config["storage"] = {"backend": "memory"}
        config["api"]["api_key"] = "eval-key"
        return TestClient(create_app(config))

    def make_hardware(kernel: SdaKernel) -> HardwareBridge:
        connector = MockHardwareConnector()
        for device in default_mock_devices():
            connector.add_device(device)
        return HardwareBridge(kernel, connector=connector)

    return {
        "make_kernel": make_kernel,
        "make_client": make_client,
        "make_hardware": make_hardware,
        "auth": {"X-API-Key": "eval-key"},
    }


def run_evaluation() -> dict:
    """运行全部案例（引擎 + 子系统），返回统一报告。"""
    engine = _run_engine()
    subsystem = run_subsystem_evaluation(_make_ctx)
    failures = engine["failures"] + subsystem["failures"]
    total = engine["total"] + subsystem["total"]
    passed = engine["passed"] + subsystem["passed"]
    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / max(1, total), 4),
        "failures": failures,
        "categories": {
            "decision_engine": engine,
            "subsystems": subsystem,
        },
    }
