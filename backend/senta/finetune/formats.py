"""微调数据格式与校验（SDA-MOD-004，D-062）。

三种任务格式：
- dialogue：多轮对话（messages，末条须 assistant）——对话风格/格式微调；
- preference：偏好对（chosen/rejected）——DPO 类偏好优化；
- classification：单标签分类（input/label）——意图/风险分级等局部任务。

铁律：脏数据**整体拒绝**并带行号/原因——静默跳过坏行等于给训练投毒。
JSONL 为唯一交换格式（与主流训练框架一致）。
"""

from __future__ import annotations

import json

from senta.core.errors import ValidationError
from senta.domain.finetune import (
    CHAT_ROLES,
    FINETUNE_TASKS,
    FinetuneSample,
    Message,
)

# token 粗估：中文按字、其余按 4 字符 ≈ 1 token（与主流 tokenizer 量级一致，
# 仅用于统计与预算，不参与训练本身）


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return cjk + max(1, other // 4)


def estimate_tokens(sample: FinetuneSample) -> int:
    total = 0
    for msg in list(sample.messages) + list(sample.chosen) + list(sample.rejected):
        total += estimate_text_tokens(msg.content) + 4  # 角色等结构开销
    if sample.input:
        total += estimate_text_tokens(sample.input)
    return total


def _validate_messages(messages: list[Message], field: str, where: str) -> None:
    if not messages:
        raise ValidationError(f"{where}: {field} 不能为空")
    for i, msg in enumerate(messages):
        if msg.role not in CHAT_ROLES:
            raise ValidationError(
                f"{where}: {field}[{i}].role 非法: {msg.role!r}，可选 {list(CHAT_ROLES)}"
            )
        if not msg.content.strip():
            raise ValidationError(f"{where}: {field}[{i}].content 不能为空")


def validate_sample(sample: FinetuneSample, where: str = "sample") -> None:
    """按 task 校验样本结构；不合法抛 ValidationError（带 where 定位）。"""
    if sample.task not in FINETUNE_TASKS:
        raise ValidationError(
            f"{where}: task 非法: {sample.task!r}，可选 {list(FINETUNE_TASKS)}"
        )
    if sample.task == "dialogue":
        _validate_messages(sample.messages, "messages", where)
        if sample.messages[-1].role != "assistant":
            raise ValidationError(f"{where}: dialogue 末条消息必须为 assistant")
    elif sample.task == "preference":
        _validate_messages(sample.chosen, "chosen", where)
        _validate_messages(sample.rejected, "rejected", where)
        if [m.model_dump() for m in sample.chosen] == [m.model_dump() for m in sample.rejected]:
            raise ValidationError(f"{where}: chosen 与 rejected 相同，偏好对无意义")
    else:  # classification
        if not sample.input.strip():
            raise ValidationError(f"{where}: classification.input 不能为空")
        if not sample.label.strip():
            raise ValidationError(f"{where}: classification.label 不能为空")


def validate_samples(samples: list[FinetuneSample]) -> None:
    """批量校验：任一非法即整体拒绝，错误信息带序号定位。"""
    for i, sample in enumerate(samples):
        validate_sample(sample, where=f"样本[{i}]")


def to_jsonl(samples: list[FinetuneSample]) -> str:
    """序列化为 JSONL（按 task 只输出相关字段，训练框架直接可读）。"""
    lines = []
    for s in samples:
        if s.task == "dialogue":
            payload = {"messages": [m.model_dump() for m in s.messages]}
        elif s.task == "preference":
            payload = {"chosen": [m.model_dump() for m in s.chosen],
                       "rejected": [m.model_dump() for m in s.rejected]}
        else:
            payload = {"input": s.input, "label": s.label}
        if s.meta:
            payload["meta"] = s.meta
        lines.append(json.dumps(payload, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")


def parse_jsonl(text: str, task: str) -> list[FinetuneSample]:
    """解析 JSONL 并按 task 校验；坏行整体拒绝并报行号。"""
    if task not in FINETUNE_TASKS:
        raise ValidationError(f"task 非法: {task!r}，可选 {list(FINETUNE_TASKS)}")
    samples: list[FinetuneSample] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"第 {lineno} 行 JSON 解析失败: {exc}") from exc
        if not isinstance(raw, dict):
            raise ValidationError(f"第 {lineno} 行不是 JSON 对象")
        try:
            sample = FinetuneSample(
                task=task,
                messages=[Message(**m) for m in raw.get("messages", [])],
                chosen=[Message(**m) for m in raw.get("chosen", [])],
                rejected=[Message(**m) for m in raw.get("rejected", [])],
                input=raw.get("input", ""),
                label=raw.get("label", ""),
                meta=raw.get("meta", {}) or {},
            )
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"第 {lineno} 字段结构错误: {exc}") from exc
        validate_sample(sample, where=f"第 {lineno} 行")
        samples.append(sample)
    return samples
