"""共享 fixtures：一个三方案决策上下文（无模型/网络依赖）。"""

from __future__ import annotations

import pytest

from senta.domain.context import (
    Constraint,
    ConstraintKind,
    DecisionContext,
    Goal,
    Option,
    Preference,
    PreferenceKind,
    Unknown,
)


@pytest.fixture
def sample_context() -> DecisionContext:
    return DecisionContext(
        decision_id="D-P-2026-000001-0001",
        project_id="P-2026-000001",
        problem="社团活动预算 1 万元，三个备选方案选一个",
        goals=[
            Goal(goal_id="G1", statement="最大化参与人数", priority=1),
            Goal(goal_id="G2", statement="控制风险", priority=2),
        ],
        preferences=[
            Preference(preference_id="PR1", dimension="value", weight=0.3, direction="max"),
            Preference(preference_id="PR2", dimension="cost", weight=0.2, direction="min"),
            Preference(preference_id="PR3", dimension="risk", weight=0.2, direction="min"),
            Preference(preference_id="PR4", dimension="feasibility", weight=0.2, direction="max"),
            Preference(preference_id="PR5", dimension="time", weight=0.1, direction="min"),
        ],
        constraints=[
            Constraint(
                constraint_id="C1",
                kind=ConstraintKind.HARD,
                statement="总预算不得超过 10000 元",
                check={"attribute": "budget", "op": "<=", "value": 10000},
            ),
            Constraint(
                constraint_id="C2",
                kind=ConstraintKind.SOFT,
                statement="周期越短越好",
                check={"attribute": "weeks", "op": "<=", "value": 4},
            ),
        ],
        options=[
            Option(
                option_id="O1",
                name="方案A：室内讲座",
                description="邀请讲师办三场讲座",
                attributes={"budget": 4000, "weeks": 2, "value": 60, "risk": 20, "feasibility": 90},
                source="user",
            ),
            Option(
                option_id="O2",
                name="方案B：户外拓展",
                description="一天户外素质拓展",
                attributes={"budget": 12000, "weeks": 1, "value": 80, "risk": 60, "feasibility": 70},
                source="user",
            ),
            Option(
                option_id="O3",
                name="方案C：公益市集",
                description="校园公益市集",
                attributes={"budget": 8000, "weeks": 3, "value": 90, "risk": 40, "feasibility": 80},
                source="user",
            ),
        ],
        unknowns=[
            Unknown(unknown_id="U1", question="户外拓展的保险费用是否包含在报价内", blocking=False),
        ],
    )
