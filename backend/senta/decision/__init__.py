"""决策包：纯规则决策引擎（无模型/网络依赖）。"""

from senta.decision.chain import DecisionEngine, ENGINE_VERSION
from senta.decision.constraints import check_constraint, evaluate_hard_constraints
from senta.decision.scoring import normalize_weights, score_options
from senta.decision.scenarios import apply_changes, compare_with_baseline, run_scenario
from senta.decision.self_decide import run_branch, run_self_decide, synthesize
from senta.decision.third_option import build_third_option

__all__ = [
    "DecisionEngine", "ENGINE_VERSION",
    "check_constraint", "evaluate_hard_constraints",
    "normalize_weights", "score_options",
    "apply_changes", "compare_with_baseline", "run_scenario",
    "run_branch", "run_self_decide", "synthesize",
    "build_third_option",
]
