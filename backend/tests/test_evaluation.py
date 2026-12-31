"""评估案例集回归测试：全部案例必须通过（防止规则回归）。"""

from __future__ import annotations

from senta.evaluation import SUBSYSTEM_CASES, run_evaluation


def test_evaluation_cases_all_pass():
    report = run_evaluation()
    assert report["failures"] == [], f"未通过案例: {report['failures']}"
    assert report["pass_rate"] == 1.0


def test_evaluation_case_count():
    report = run_evaluation()
    assert report["total"] >= 20  # SDA-DEP-003 要求 20—50 个案例


def test_subsystem_cases_cover_new_capabilities():
    """子系统案例必须覆盖 1.0.11—1.0.13 新能力（微调/硬件/撤销复盘/连接器审计/租户）。"""
    categories = {c["category"] for c in SUBSYSTEM_CASES}
    assert {"微调", "硬件", "执行治理", "连接器", "租户隔离"} <= categories
    assert len(SUBSYSTEM_CASES) >= 20
    report = run_evaluation()
    assert report["categories"]["subsystems"]["total"] == len(SUBSYSTEM_CASES)
    assert report["categories"]["subsystems"]["failures"] == []
