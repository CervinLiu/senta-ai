"""SDA 命令行入口。

命令：
- senta demo      ：离线演示（默认 competition Profile）：加载预置案例 →
                    硬约束过滤 → 评分 → 第三方案 → 变量重算 → 多次自决 →
                    计划/确认门/执行 → 导出 Decision Context File。断网可跑。
- senta evaluate  ：运行评估案例集，输出通过率与失败详情。
- senta serve     ：启动 API 服务（uvicorn）。
- senta backup    ：整库实例级热备（sqlite 在线备份 + 对象目录 + manifest）。
- senta verify-backup ：校验备份包完整性与版本兼容性。
- senta restore   ：从备份包恢复整库（恢复前自动留存原库副本）。

设计约束（与核心原则一致）：
- 比赛不另立代码分支：demo 只是按 competition Profile 配置跑同一套内核；
- 高风险/外部执行由治理层强制把关，CLI 不绕过；
- 全部过程写审计日志，可回放。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_DIR = REPO_ROOT / "config"


# ---------------------------------------------------------------- 工具

def _resolve_case_path(config: dict, config_dir: Path) -> Path:
    preset = config.get("competition", {}).get("preset_case", "config/competition_case.yaml")
    path = Path(preset)
    if not path.is_absolute():
        path = config_dir.resolve().parent / path
    return path


def _demo_asset(name: str) -> bytes | None:
    """读取包内演示资产（D-088）：随包分发，演示审计计数不依赖宿主可选工具。"""
    try:
        from importlib.resources import files

        return files("senta.data").joinpath(name).read_bytes()
    except Exception:
        return None


def _demo_speech_audio() -> bytes | None:
    """演示用会议录音：优先包内资产（D-088），espeak 本地合成为兜底。

    包内资产保证任何环境登记同一事件集合；资产缺失且无 espeak 时返回 None，
    由调用方显式跳过——不伪造音频证据。
    """
    embedded = _demo_asset("demo_audio.wav")
    if embedded:
        return embedded
    import shutil
    import subprocess
    import tempfile

    binary = shutil.which("espeak-ng") or shutil.which("espeak")
    if binary is None:
        return None
    handle, path = tempfile.mkstemp(suffix=".wav")
    try:
        subprocess.run(
            [binary, "-v", "en", "budget is twelve thousand including insurance", "-w", path],
            check=True, capture_output=True, timeout=120,
        )
        with open(path, "rb") as fh:
            return fh.read()
    except Exception:
        return None
    finally:
        Path(path).unlink(missing_ok=True)


def _demo_quote_image() -> bytes | None:
    """演示用场地报价图片：优先包内资产（D-088），PIL 绘制为兜底。

    资产与 PIL 均缺失时返回 None，由调用方显式跳过图片结构化演示。
    """
    embedded = _demo_asset("demo_quote.png")
    if embedded:
        return embedded
    try:
        import io

        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 22
        )
    except Exception:
        try:
            font = ImageFont.truetype(
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22
            )
        except Exception:
            font = ImageFont.load_default()
    image = Image.new("RGB", (640, 480), "white")
    draw = ImageDraw.Draw(image)
    draw.text((20, 16), "VENUE QUOTE 2026", fill="black", font=font)
    draw.text((20, 60), "Item A costs 800 yuan", fill="black", font=font)
    draw.rectangle([20, 110, 620, 210], outline="black", width=2)
    draw.line([(20, 160), (620, 160)], fill="black", width=2)
    draw.line([(320, 110), (320, 210)], fill="black", width=2)
    draw.text((35, 122), "name", fill="black", font=font)
    draw.text((335, 122), "price", fill="black", font=font)
    draw.text((35, 172), "venue", fill="black", font=font)
    draw.text((335, 172), "800", fill="black", font=font)
    draw.rectangle([60, 300, 110, 400], fill="black")
    draw.rectangle([160, 330, 210, 400], fill="black")
    draw.rectangle([260, 360, 310, 400], fill="black")
    draw.line([(40, 400), (560, 400)], fill="black", width=2)
    draw.text((20, 240), "Budget", fill="black", font=font)
    draw.text((20, 420), "bar chart below title", fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _build_context_objects(case: dict) -> dict:
    """把案例 YAML 转成领域对象（约束 ID 取 C-{attribute}，与演示变量对齐）。"""
    from senta.domain.context import (
        Constraint,
        ConstraintKind,
        Goal,
        Option,
        Preference,
        Unknown,
    )

    goals = [
        Goal(goal_id=f"G{i + 1}", statement=g["statement"], priority=g.get("priority", 1))
        for i, g in enumerate(case.get("goals", []))
    ]
    preferences = [
        Preference(
            preference_id=f"P-{p['dimension']}",
            dimension=p["dimension"],
            weight=float(p.get("weight", 0.0)),
            direction=p.get("direction", "max"),
        )
        for p in case.get("preferences", [])
    ]
    constraints = [
        Constraint(
            constraint_id=f"C-{c['check']['attribute']}",
            kind=ConstraintKind(c.get("kind", "hard")),
            statement=c["statement"],
            check=c.get("check"),
        )
        for c in case.get("constraints", [])
    ]
    options = [
        Option(
            option_id=f"O{i + 1}",
            name=o["name"],
            description=o.get("description", ""),
            attributes=o.get("attributes", {}),
        )
        for i, o in enumerate(case.get("options", []))
    ]
    unknowns = [
        Unknown(
            unknown_id=f"U{i + 1}",
            question=u["question"],
            impact=u.get("impact", ""),
            blocking=bool(u.get("blocking", False)),
        )
        for i, u in enumerate(case.get("unknowns", []))
    ]
    return {
        "goals": goals,
        "preferences": preferences,
        "constraints": constraints,
        "options": options,
        "unknowns": unknowns,
    }


def _print_rows(rows) -> None:
    for row in rows:
        mark = " [已淘汰] " + (row.elimination_reason or "") if row.eliminated else ""
        dims = {d: s for d, s in row.dimension_scores.items()}
        print(f"  - {row.option_name}: 总分 {row.total_score}{mark}")
        if dims:
            print(f"      维度分: {dims}")


def _demo_revoke_and_retrospect(kernel, decision_id: str, plan_id: str) -> None:
    """4b) 撤销与复盘（SDA-AGT-003）：未终态可撤留痕 + 结构化复盘回写。"""
    from senta.domain.execution import PlanTask

    print("\n== 4b) 撤销与复盘（未终态可撤 + 结构化复盘）")
    plan = kernel.get_plan(plan_id)
    extra = PlanTask(task_id="T99", plan_id=plan_id, title="备选：延期举办",
                     owner_kind="human", risk_level="low")
    kernel.update_plan_tasks(plan_id, plan.tasks + [extra])
    kernel.revoke_task(plan_id, "T99", reason="范围收窄，延期方案取消",
                       revoked_by="demo-user")
    revoked = next(t for t in kernel.get_plan(plan_id).tasks if t.task_id == "T99")
    print(f"   - T99 撤销: status={revoked.status} | reason={revoked.revoke_reason}"
          f" | by={revoked.revoked_by}（审计 task.revoked，不可静默）")
    retrospect = kernel.create_retrospect(
        decision_id, plan_id=plan_id,
        actual_outcome="succeeded", actual_result="活动按推荐方案举办，参与人数达标",
        observations=["现场反馈预算控制良好"], lessons=["预算约束设置合理"],
        metrics={"attendees": 86}, rating=4, created_by="demo-user",
    )
    expected = retrospect.expected
    print(f"   - 复盘 {retrospect.retrospect_id}: 预期快照自决策结果"
          f"（推荐 {expected.get('option_id')}，哈希 {str(expected.get('reproducible_hash'))[:12]}...）")
    print(f"   - 实际: {retrospect.actual_outcome} | 教训 {retrospect.lessons}"
          f"（已只追加回写决策上下文）")


def _demo_finetune(kernel, project_id: str) -> None:
    """5d) 微调数据管线（SDA-MOD-004）：三任务格式 + 版本锁定 + 产物注册。"""
    from senta.domain.finetune import FinetuneSample, Message
    from senta.finetune.dataset import DatasetManager
    from senta.finetune.jobs import JobManager

    print("\n== 5d) 微调数据管线（三任务格式 + 版本锁定 + 产物注册）")
    dm = DatasetManager(kernel.docs)
    jm = JobManager(kernel)
    ds = dm.create("演示对话集", "dialogue", project_id=project_id)
    samples = [
        FinetuneSample(task="dialogue", messages=[
            Message(role="user", content=f"预算一万怎么办活动（场景 {i}）"),
            Message(role="assistant", content="先列硬约束，再加权评分，推荐可复现"),
        ])
        for i in range(8)
    ]
    dm.add_samples(ds.dataset_id, samples)
    current = dm.get(ds.dataset_id)
    print(f"   - 数据集 {ds.dataset_id}: {len(current.samples)} 条"
          f"（version={current.version[:12]}...，样本内容哈希）")
    try:
        dm.add_samples(ds.dataset_id, [FinetuneSample(
            task="dialogue",
            messages=[Message(role="user", content="没有 assistant 末条的坏样本")],
        )])
    except Exception as exc:
        print(f"   - 坏样本整体拒绝: {type(exc).__name__}（不留半成品，静默跳过=训练投毒）")
    split = dm.split(ds.dataset_id)
    print(f"   - 确定性切分: train {len(split['train'])} / valid {len(split['valid'])}"
          f"（split_seed 参与排序键）")
    job = jm.submit(ds.dataset_id, "demo-base-model", project_id=project_id)
    print(f"   - 任务 {job.job_id} 提交即锁 dataset_version={job.dataset_version[:12]}...")
    jm.get(job.job_id)  # 第 1 次同步 → running
    done = jm.get(job.job_id)  # 第 2 次同步 → succeeded
    artifact = done.artifact.model_name if done.artifact else "无"
    print(f"   - Mock 状态机: {done.status} | 产物 {artifact}"
          f"（只注册不自动生效；metrics synthetic={done.metrics.get('synthetic')}）")


def _demo_hardware(kernel) -> None:
    """5e) 硬件设备（SDA-CON-003）：注册/读数/指令，与连接器同一治理链。"""
    from senta.connectors.hardware import (
        HardwareBridge,
        MockHardwareConnector,
        default_mock_devices,
    )

    print("\n== 5e) 硬件设备（读数/指令，与连接器同一治理链）")
    connector = MockHardwareConnector()
    for device in default_mock_devices():
        connector.add_device(device)
    bridge = HardwareBridge(kernel, connector=connector)
    bridge.connect("env-sensor-01")
    reading = bridge.read("env-sensor-01", "temperature")
    print(f"   - env-sensor-01 读数: {reading.metric}={reading.value}{reading.unit}"
          f"（quality={reading.quality}，演示数据不冒充真实采集）")
    device = bridge.get_device("env-sensor-01")
    device.fault = "offline"
    try:
        bridge.read("env-sensor-01", "temperature")
    except Exception as exc:
        print(f"   - 故障注入 offline → {type(exc).__name__}（失败读数留痕审计后抛 503）")
    device.fault = None
    bridge.connect("gate-controller-01")
    try:
        bridge.command("gate-controller-01", "open_gate")
    except Exception as exc:
        print(f"   - 中风险指令未经确认被阻断: {type(exc).__name__}（确认门不默认关闭）")
    first = bridge.command("gate-controller-01", "open_gate", approved=True,
                           idempotency_key="demo-gate-1")
    replay = bridge.command("gate-controller-01", "open_gate", approved=True,
                            idempotency_key="demo-gate-1")
    print(f"   - 确认后指令 {first.status}；同幂等键重放"
          f" idempotent_replay={replay.receipt.get('idempotent_replay')}（不二次执行）")
    print("   - 设备即连接器: hw-env-sensor-01 已注册（GET /v1/connectors 可见，不泄密钥）")


def _demo_tenant_and_audit(kernel, project_id: str) -> None:
    """6b) 租户隔离 + 审计总览（SDA-DATA-003 / 治理留痕）。"""
    print("\n== 6b) 租户隔离与审计总览")
    kernel.create_project("另一租户项目", tenant_id="tenant-b")
    mine = kernel.list_projects(tenant_id="default")
    theirs = kernel.list_projects(tenant_id="tenant-b")
    print(f"   - 租户隔离: default 可见 {len(mine)} 个项目，tenant-b 可见 {len(theirs)} 个"
          f"（X-Tenant-Id 头，跨租户 403 不泄露存在性）")
    # 项目级事件（按 project_id 归因，可随项目导出/回放）
    project_counts: dict[str, int] = {}
    for event in kernel.audit.list(project_id=project_id, limit=10**6):
        project_counts[event["event_type"]] = project_counts.get(event["event_type"], 0) + 1
    highlights = ["task.revoked", "retrospect.created", "finetune.succeeded",
                  "approval.decided", "decision.evaluated"]
    shown = "、".join(f"{k}×{project_counts[k]}" for k in highlights if project_counts.get(k))
    print(f"   - 本项目审计 {len(project_counts)} 类事件: {shown} ...（不可删改，可回放）")
    # 部署级事件（设备/连接器是共享设施，审计不带项目归因，全局可查）
    global_counts: dict[str, int] = {}
    for event in kernel.audit.list(limit=10**6):
        if event["event_type"].startswith(("device.", "connector.")):
            global_counts[event["event_type"]] = global_counts.get(event["event_type"], 0) + 1
    device_shown = "、".join(f"{k}×{v}" for k, v in sorted(global_counts.items()))
    print(f"   - 部署级审计（设备/连接器，全局归属）: {device_shown}")


def _demo_execute_plan(kernel, plan, invoker, mock, external_allowed) -> None:
    """4) 计划任务循环：人工确认门 → 执行回执；连接器任务走治理链，阻断如实展示。"""
    for task in plan.tasks:
        owner = str(task.owner_kind)
        if owner in ("human", "mock"):
            if task.approval_required:
                approval = kernel.request_approval(
                    plan.plan_id, task.task_id, f"演示确认门：{task.title}"
                )
                kernel.decide_approval(
                    approval.approval_id, approve=True, decided_by="demo-user",
                    note="演示环境人工确认",
                )
                print(f"   - {task.task_id} {task.title}（{task.risk_level}）：已人工确认后执行")
            receipt = kernel.execute_task(
                plan.plan_id, task.task_id, mock, approved=True,
                external_execution_allowed=external_allowed,
            )
            print(f"     → 回执 {receipt.status}")
        elif owner == "connector":
            try:
                receipt = invoker.invoke(
                    task.owner_id or "mock-hardware-bridge",
                    task.input_payload,
                    scopes=["hardware:write"],
                    approved=True,
                    idempotency_key=f"{plan.plan_id}:{task.task_id}",
                )
                print(f"   - {task.task_id} {task.title}: 连接器回执 {receipt['status']}")
                if receipt.get("status") == "succeeded":
                    from senta.domain.execution import TaskStatus

                    plan = kernel.get_plan(plan.plan_id)  # 重新加载，避免用旧状态覆盖回执
                    for t in plan.tasks:
                        if t.task_id == task.task_id:
                            t.status = TaskStatus.SUCCEEDED
                    kernel.update_plan_tasks(plan.plan_id, plan.tasks)
            except Exception as exc:  # 治理层阻断也如实展示
                print(f"   - {task.task_id} {task.title}: 被治理层阻断 → {exc}")


def _demo_deliberation(kernel, gateway, decision_id: str) -> None:
    """3b) 多模型、多线程、多身份群体决策审议（SDA-DEL）。"""
    from senta.deliberation import DeliberationOrchestrator

    print("\n== 3b) 多模型、多线程、多身份群体决策审议（SDA-DEL）")
    orchestrator = DeliberationOrchestrator(kernel, gateway)
    deliberation = orchestrator.create_deliberation(
        decision_id, title="演示：三视角 × 多模型 × 三轮审议"
    )
    deliberation = orchestrator.run(deliberation.deliberation_id)
    responses = orchestrator.list_responses(deliberation.deliberation_id)
    consensus = orchestrator.get_consensus(deliberation.deliberation_id)
    dissent = orchestrator.get_dissent(deliberation.deliberation_id)
    print(f"   审议 {deliberation.deliberation_id}: {len(responses)} 个响应 | 状态 {deliberation.status}")
    print(f"   使用模型: {', '.join(consensus.statistics['adapters_used'])}")
    for response in sorted(responses, key=lambda r: (r.round_number, r.response_id)):
        if response.round_number == 1:
            print(f"   R1 {response.model_ref}: 首选 {response.parsed.get('top_option_id')}")
    print(f"   互审后票数: {consensus.vote_counts}")
    print(f"   综合推荐: {consensus.recommended_option_id}（共识度 {consensus.consensus_level:.0%}）")
    for opinion in consensus.minority_opinions:
        print(f"   少数意见: {opinion['perspective_id']} 倾向 {opinion['option_id']}（全文保留，不删除）")
    for blindspot in consensus.common_blindspots:
        print(f"   共同盲点: {blindspot}")
    for sensitivity in consensus.conditional_sensitivities:
        print(f"   条件敏感: {sensitivity['condition']} → {sensitivity['flips_to']}")
    for flag in consensus.missing_data_flags:
        print(f"   缺失标记: {flag['option_id']} {flag['reason']}")
    print(f"   分歧报告: 保留 {len(dissent.minority_opinions)} 条，suppressed={dissent.suppressed_count}")


def _demo_profile(kernel, gateway, project_id: str) -> None:
    """3c) 用户画像（SDA-CONV-003：五类分层 + 营销授权门禁）。"""
    from senta.conversation import ConversationPipeline, Extractor, ProfileService, default_user_id

    print("\n== 3c) 用户画像（对话抽取候选 + 授权门禁）")
    profile_service = ProfileService(kernel)
    conversation = kernel.create_conversation(project_id, title="演示对话")
    pipeline = ConversationPipeline(kernel, extractor=Extractor(gateway=gateway),
                                    profile_service=profile_service)
    reply = pipeline.handle_message(
        conversation.conversation_id,
        "我更喜欢参与度高的方案。我通常提前两周开始准备。预算一万元以内。",
        use_model=False,
    )
    items = profile_service.list_items(project_id)
    for item in items:
        print(f"   - [{item.kind}] {item.statement}（置信度 {item.confidence}，来源 {item.source}）")
    print(f"   画像候选: {reply.profile_changes} | "
          f"摘要: {profile_service.summarize(project_id)['by_kind']}")
    if items:
        # 直接登记一条 AI 推测项，演示"推测与未知不得用于营销"门禁
        inferred = profile_service.add_item(
            project_id=project_id, user_id=default_user_id(project_id),
            kind="ai_inference", statement="（推测）用户可能偏好风险较低的方案",
            source="demo:inference", confidence=0.55, actor="demo",
        )
        try:
            profile_service.set_marketing_authorization(inferred.item_id, True)
        except Exception as exc:
            print(f"   推测项授权营销被拒: {exc}")
        authorized = profile_service.set_marketing_authorization(items[0].item_id, True)
        print(f"   营销授权（专用端点 + 审计）: {authorized.item_id} → {authorized.marketing_use_allowed}")
        deleted = profile_service.delete_item(items[0].item_id)
        restored = profile_service.restore_item(items[0].item_id)
        print(f"   软删除/恢复: deleted={deleted.deleted} → restored={restored.deleted}")


def _demo_image_evidence(kernel, gateway, project_id: str) -> None:
    """5b) 图片证据：OCR + 版面/表格/图表/视觉关系结构化（SDA-EVID-002）。"""
    print("\n== 5b) 图片证据结构化（OCR + 版面/表格/图表/视觉关系）")
    image_bytes = _demo_quote_image()
    if image_bytes is None:
        print("   - PIL 不可用，跳过图片结构化演示（文本证据不受影响）")
        return
    from senta.evidence import EvidenceIngestor

    ingestor = EvidenceIngestor(kernel, gateway=gateway)
    result = ingestor.ingest(
        project_id, image_bytes, "场地报价.png", "image/png", title="场地报价单（图片）"
    )
    evidence = kernel.get_evidence(result["evidence_id"])
    meta = evidence.extraction_meta
    print(f"   - {result['evidence_id']} 已登记；引擎 {meta.get('engine')}"
          f"（语言 {meta.get('languages', '-')}，词 {meta.get('words', 0)} 个）")
    if meta.get("degraded"):
        print(f"   - 降级原因: {meta.get('degrade_reason', '')}")
    for region in evidence.regions:
        if region.source != "tesseract-vision":
            continue  # 网关占位区域不参与演示口径
        if region.kind == "table":
            print(f"   - 表格 {region.region_id}: {len(region.table or [])} 行 × "
                  f"{len((region.table or [[]])[0])} 列 | 首行 {(region.table or [['-']])[0]}")
        elif region.kind == "chart":
            bars = [r for r in region.relations if r.get("type") == "bar"]
            print(f"   - 图表 {region.region_id}: 标签 {(region.text or '-')[:20]} | "
                  f"柱条 {len(bars)} 根（关系已结构化）")
        elif region.kind == "flowchart":
            connectors = [r for r in region.relations if r.get("type") == "connector"]
            print(f"   - 流程图 {region.region_id}: 连接关系 {len(connectors)} 条")
    for region in evidence.regions:
        captions = [rel for rel in region.relations if rel.get("type") == "caption_of"]
        if captions:
            print(f"   - 题注关系: {region.region_id} → {captions[0].get('target')}")
            break
    print(f"   - OCR 文本: {evidence.extracted_text[:60].replace(chr(10), ' / ')}...")
    print(f"   - 事实候选 {len(result['fact_candidates'])} 条（需确认后才进决策上下文）")


def _demo_audio_evidence(kernel, gateway, project_id: str) -> None:
    """5c) 音频证据：语音转写 + 时间段/词级时间结构化（SDA-EVID-003）。"""
    print("\n== 5c) 音频证据结构化（语音转写 + 时间段/词级时间）")
    audio_bytes = _demo_speech_audio()
    if audio_bytes is None:
        print("   - espeak 不可用，跳过音频转写演示（文本/图片证据不受影响）")
        return
    from senta.evidence import EvidenceIngestor

    ingestor = EvidenceIngestor(kernel, gateway=gateway)
    result = ingestor.ingest(
        project_id, audio_bytes, "会议录音.wav", "audio/wav", title="预算沟通录音"
    )
    evidence = kernel.get_evidence(result["evidence_id"])
    meta = evidence.extraction_meta
    if meta.get("degraded"):
        print(f"   - {result['evidence_id']} 已登记；转写不可用（显式降级）: "
              f"{meta.get('degrade_reason', '')}")
    else:
        segments = meta.get("segments", [])
        print(f"   - {result['evidence_id']} 已登记；引擎 {meta.get('engine')}"
              f"（模型 {meta.get('model', '-')}，语言 {meta.get('language', '-')}，"
              f"时长 {meta.get('duration', 0):.1f}s，段 {len(segments)} 个，"
              f"词 {meta.get('words', 0)} 个）")
        if meta.get("silence"):
            print("   - 能量预检判定无语音内容（数字静音，不走模型）")
        for seg in segments[:2]:
            print(f"   - 段 [{seg['start']:.1f}s → {seg['end']:.1f}s] {seg['text'][:50]}")
        print(f"   - 说话人分离: {meta.get('diarization', '-')}（引擎不支持则不伪造）")
        print(f"   - 转写文本: {evidence.extracted_text[:60]}")
    print(f"   - 事实候选 {len(result['fact_candidates'])} 条（需确认后才进决策上下文）")


# ---------------------------------------------------------------- demo

def cmd_demo(args: argparse.Namespace) -> int:
    from senta.core.config import load_config
    from senta.kernel import SdaKernel
    from senta.decision.chain import DecisionEngine  # noqa: F401（确认引擎可导入）
    from senta.agent import MockExecutor, PlanBuilder
    from senta.connectors import ToolInvoker, build_default_registry
    from senta.io.context_file import DecisionContextFile

    config_dir = Path(args.config_dir)
    config = load_config(args.profile, str(config_dir))
    if args.memory:
        config.setdefault("storage", {})["backend"] = "memory"

    competition = bool(config.get("competition", {}).get("enabled", False))
    block_external = bool(config.get("competition", {}).get("block_external_execution", False))
    external_allowed = not block_external
    profile_note = "competition 已冻结" if competition else "标准"

    case_path = _resolve_case_path(config, config_dir)
    case = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    print(f"== SDA 离线演示 | profile={args.profile} | 案例: {case_path.name}")
    print(f"   问题: {case['problem']}")
    print(f"   外部执行: {'阻断（competition）' if block_external else '允许'} | 模型: "
          f"{'Mock/离线' if not config.get('models', {}).get('enabled', True) else '启用'}"
          f" | {profile_note}")

    kernel = SdaKernel(config)
    project = kernel.create_project(
        name="SDA 演示项目", description=case["problem"], tags=["demo", args.profile]
    )
    decision = kernel.create_decision(project.project_id, case["problem"])
    kernel.update_decision_context(
        decision.decision_id, _build_context_objects(case), actor="demo"
    )
    print(f"\n== 项目 {project.project_id} | 决策 {decision.decision_id} 已建立（v1）")

    # 1. 评估
    result = kernel.evaluate_decision(decision.decision_id)
    print("\n== 1) 硬约束过滤 + 软权重评分")
    _print_rows(result.score_rows)
    rec_name = next(
        (r.option_name for r in result.score_rows
         if r.option_id == result.recommended_option_id), "无"
    )
    print(f"   推荐: {rec_name}（{result.recommended_option_id}）")
    for reason in result.reasons:
        print(f"   理由: {reason}")
    if result.third_option:
        print(f"   第三方案: {result.third_option.name}（{result.third_option.kind}）")
    for risk in result.risks:
        print(f"   风险: {risk}")
    for pending in result.pending_confirmations:
        print(f"   待确认: {pending}")
    print(f"   可复现哈希: {result.reproducible_hash[:16]}...")

    # 2. 变量重算
    print("\n== 2) 变量变化 → 重算（推荐为何改变/不变）")
    for var in case.get("demonstration_variables", []):
        scenario, changed, explanation = kernel.simulate_decision(
            decision.decision_id, var["name"], var["changes"]
        )
        top = next(
            (r for r in scenario.score_rows if r.option_id == scenario.recommended_option_id), None
        )
        top_name = top.option_name if top else "无可行方案"
        print(f"   - {var['name']}: 推荐 {top_name} | 变化: {changed}")
        print(f"     {explanation}")

    # 3. 多次自决
    print("\n== 3) 多次自决（结构化分支 + 反方审查 + 综合）")
    branches, recommended, reasons, divergences = kernel.self_decide(decision.decision_id)
    for branch in branches:
        name = next(
            (r.option_name for r in branch.score_rows
             if r.option_id == branch.recommended_option_id),
            "无",
        )
        print(f"   - {branch.strategy}: {name}")
    print(f"   综合推荐: {recommended}")
    for reason in reasons:
        print(f"   {reason}")
    for divergence in divergences:
        print(f"   分歧/审查: {divergence}")

    # 3b. 多模型、多线程、多身份群体决策审议
    from senta.models.factory import build_gateway

    gateway = build_gateway(config)
    _demo_deliberation(kernel, gateway, decision.decision_id)

    # 3c. 用户画像（SDA-CONV-003：五类分层 + 营销授权门禁）
    _demo_profile(kernel, gateway, project.project_id)

    # 4. 计划与执行（确认门 + 治理）
    print("\n== 4) 执行计划与治理门")
    builder = PlanBuilder(kernel)
    plan = builder.build_from_result(decision.decision_id, result, title="演示落地计划")
    print(f"   计划 {plan.plan_id}: {len(plan.tasks)} 个任务")
    registry, _notifier, hardware = build_default_registry()
    invoker = ToolInvoker(registry, external_execution_allowed=external_allowed)
    mock = MockExecutor()
    _demo_execute_plan(kernel, plan, invoker, mock, external_allowed)
    print(f"   硬件桥状态: {hardware.state}")

    # 4b. 撤销与复盘（SDA-AGT-003）
    _demo_revoke_and_retrospect(kernel, decision.decision_id, plan.plan_id)

    # 5. 证据留痕（演示去重与原文保留）
    print("\n== 5) 证据登记（原文保留 + 去重）")
    quote = "拓展报价单：户外拓展一天，预算 12000 元，含保险。".encode("utf-8")
    ev1 = kernel.register_evidence(project.project_id, "text", quote, title="拓展报价单")
    ev2 = kernel.register_evidence(project.project_id, "text", quote, title="拓展报价单(重复上传)")
    print(f"   - {ev1.evidence_id} 已登记；重复内容归组: {ev2.dedup_group or '无'}")

    # 5b. 图片证据：OCR + 版面/表格/图表/视觉关系结构化（SDA-EVID-002）
    _demo_image_evidence(kernel, gateway, project.project_id)

    # 5c. 音频证据：语音转写 + 时间段/词级时间结构化（SDA-EVID-003）
    _demo_audio_evidence(kernel, gateway, project.project_id)

    # 5d. 微调数据管线（SDA-MOD-004）
    _demo_finetune(kernel, project.project_id)

    # 5e. 硬件设备（SDA-CON-003）
    _demo_hardware(kernel)

    # 6. 导出
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    dcf = DecisionContextFile(kernel)
    # 6b. 租户隔离与审计总览（SDA-DATA-003）
    _demo_tenant_and_audit(kernel, project.project_id)
    exports = {
        "decision_context.json": dcf.export_json(decision.decision_id),
        "decision_context.md": dcf.export_markdown(decision.decision_id),
        "brief.md": dcf.export_brief(decision.decision_id),
    }
    for name, content in exports.items():
        (out_dir / name).write_text(content, encoding="utf-8")
    audit_events = kernel.audit.list(project_id=project.project_id, limit=10**6)
    print(f"\n== 6) 导出完成 → {out_dir}（json/markdown/brief）")
    print(f"   审计事件 {len(audit_events)} 条（不可删改，可回放）")
    print("   确定性口径（D-088）：事件数量与类型集合在重复运行及任意可选工具"
          "（PIL/espeak/tesseract/whisper）缺失环境下一致；internal_id/时间戳/项目号随机段"
          "为设计随机值，不要求跨运行相同——数量确定 ≠ ID 相同")
    print("\n演示完成：模型只做了理解与表达，评分/约束/权限/审计全部由程序完成。")
    return 0


# ---------------------------------------------------------------- evaluate

def cmd_evaluate(args: argparse.Namespace) -> int:
    from senta.evaluation import run_evaluation

    report = run_evaluation()
    print(f"评估案例: {report['total']} | 通过: {report['passed']} | 通过率: {report['pass_rate']:.0%}")
    for name, part in report.get("categories", {}).items():
        print(f"  - {name}: {part['passed']}/{part['total']}")
    for failure in report["failures"]:
        print(f"  - {failure['case']}: {'; '.join(failure['failures'])}")
    return 0 if report["failures"] == [] else 1


# ---------------------------------------------------------------- serve

def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from senta.api.app import create_app
    from senta.core.config import load_config

    config = load_config(args.profile, str(Path(args.config_dir)))
    app = create_app(config)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


# ---------------------------------------------------------------- backup / restore

def cmd_backup(args: argparse.Namespace) -> int:
    from senta.core.config import load_config
    from senta.ops.backup import backup_instance

    config = load_config(args.profile, str(Path(args.config_dir)))
    out = args.out or f"sda-backup-{args.profile}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.tar.gz"
    summary = backup_instance(config, out)
    print(f"备份完成: {summary['path']} ({summary['size_bytes']} bytes)")
    print(f"  schema 版本: {summary['schema_version']} | 对象文件: {summary['object_count']} 个")
    return 0


def cmd_verify_backup(args: argparse.Namespace) -> int:
    from senta.ops.backup import verify_backup

    summary = verify_backup(args.path)
    print(f"备份包校验通过: {args.path}")
    print(f"  创建于 {summary['created_at']} | Profile {summary['profile']} | "
          f"schema 版本 {summary['schema_version']} | 对象 {summary['object_count']} 个")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    from senta.core.config import load_config
    from senta.ops.backup import restore_instance

    config = load_config(args.profile, str(Path(args.config_dir)))
    summary = restore_instance(args.path, config, dry_run=args.dry_run)
    if args.dry_run:
        print(f"校验通过（dry-run，未落盘）: schema 版本 {summary['schema_version']}")
        return 0
    print(f"恢复完成: {summary['db_path']}（schema 版本 {summary['schema_version']}）")
    if summary.get("pre_restore_backup"):
        print(f"  原库已留存: {summary['pre_restore_backup']}")
    return 0


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="senta", description="Senta D Agent (SDA) 1.0 命令行"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="离线演示（默认 competition Profile，断网可跑）")
    demo.add_argument("--profile", default="competition",
                      choices=["dev", "test", "production", "competition"])
    demo.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    demo.add_argument("--memory", action="store_true", help="强制内存存储（不写数据库文件）")
    demo.add_argument("--out", default="demo_out", help="导出目录")
    demo.set_defaults(func=cmd_demo)

    evaluate = sub.add_parser("evaluate", help="运行评估案例集")
    evaluate.set_defaults(func=cmd_evaluate)

    serve = sub.add_parser("serve", help="启动 API 服务")
    serve.add_argument("--profile", default="dev",
                       choices=["dev", "test", "production", "competition"])
    serve.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)

    backup = sub.add_parser("backup", help="整库实例级热备（sqlite 在线备份 + 对象目录 + manifest）")
    backup.add_argument("--profile", default="production",
                        choices=["dev", "test", "production", "competition"])
    backup.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    backup.add_argument("--out", default="", help="输出 .tar.gz 路径（缺省自动命名）")
    backup.set_defaults(func=cmd_backup)

    verify_backup_cmd = sub.add_parser("verify-backup", help="校验备份包完整性与版本兼容性")
    verify_backup_cmd.add_argument("path", help="备份包路径（.tar.gz）")
    verify_backup_cmd.set_defaults(func=cmd_verify_backup)

    restore = sub.add_parser("restore", help="从备份包恢复整库（恢复前自动留存原库）")
    restore.add_argument("path", help="备份包路径（.tar.gz）")
    restore.add_argument("--profile", default="production",
                         choices=["dev", "test", "production", "competition"])
    restore.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    restore.add_argument("--dry-run", action="store_true", help="只校验不落盘")
    restore.set_defaults(func=cmd_restore)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
