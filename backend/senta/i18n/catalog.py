"""SDA 四语言消息目录（SDA-I18N-001，1.0.16 Commercial-Ready Framework Baseline）。

覆盖类别（对应用户验收口径）：
- error.*        错误码文案（稳定 error_code + locale message）
- risk.*         风险等级
- decision.*     决策状态
- approval.*     审批状态
- security.*     安全拒绝（认证/入网/租户/密钥）
- correction.*   逻辑纠偏（B5 验证层：检查项 + 纠偏建议 + 人工确认）
- identity.*     身份回复（B4 Senta 统一身份）
- audit.*        审计事件标题
- device.*       设备状态
- provenance.*   来源状态标签（B7 四类标签）
- common.*       共用词条

规则：
- key 稳定，跨版本只增不改（改 key = 破坏所有调用方）；
- 占位符 {name} 形式，翻译时替换；缺失占位参数按原样保留并在测试中拦截；
- 四语言必须齐全（目录加载时校验，缺一门即启动失败——半翻译比不翻译更糟）。
"""

from __future__ import annotations

from senta.i18n.locales import EN, JA_JP, SUPPORTED_LOCALES, ZH_CN, ZH_TW

CATALOG: dict[str, dict[str, str]] = {
    # ---------- 错误码文案 ----------
    "error.validation_error": {
        ZH_CN: "请求内容未通过校验",
        ZH_TW: "請求內容未通過校驗",
        EN: "Request failed validation",
        JA_JP: "リクエストの検証に失敗しました",
    },
    "error.not_found": {
        ZH_CN: "资源不存在",
        ZH_TW: "資源不存在",
        EN: "Resource not found",
        JA_JP: "リソースが存在しません",
    },
    "error.conflict": {
        ZH_CN: "资源状态冲突",
        ZH_TW: "資源狀態衝突",
        EN: "Resource state conflict",
        JA_JP: "リソースの状態が競合しています",
    },
    "error.permission_denied": {
        ZH_CN: "权限不足，操作被拒绝",
        ZH_TW: "權限不足，操作被拒絕",
        EN: "Permission denied",
        JA_JP: "権限が不足しているため操作は拒否されました",
    },
    "error.high_risk_blocked": {
        ZH_CN: "高风险操作被拦截，需人工审批",
        ZH_TW: "高風險操作被攔截，需人工審批",
        EN: "High-risk action blocked; manual approval required",
        JA_JP: "高リスク操作が阻止されました。手動承認が必要です",
    },
    "error.budget_exceeded": {
        ZH_CN: "预算已用尽",
        ZH_TW: "預算已用盡",
        EN: "Budget exhausted",
        JA_JP: "予算を使い切りました",
    },
    "error.rate_limited": {
        ZH_CN: "请求过于频繁，请稍后重试",
        ZH_TW: "請求過於頻繁，請稍後重試",
        EN: "Too many requests; please retry later",
        JA_JP: "リクエストが多すぎます。しばらくしてから再試行してください",
    },
    "error.model_unavailable": {
        ZH_CN: "模型服务暂不可用",
        ZH_TW: "模型服務暫不可用",
        EN: "Model service temporarily unavailable",
        JA_JP: "モデルサービスは一時的に利用できません",
    },
    "error.device_unavailable": {
        ZH_CN: "设备不可用（离线或未连接）",
        ZH_TW: "設備不可用（離線或未連接）",
        EN: "Device unavailable (offline or not connected)",
        JA_JP: "デバイスを利用できません（オフラインまたは未接続）",
    },
    "error.unauthorized": {
        ZH_CN: "认证失败或缺少凭据",
        ZH_TW: "認證失敗或缺少憑證",
        EN: "Authentication failed or credentials missing",
        JA_JP: "認証に失敗したか、資格情報がありません",
    },
    "error.insufficient_scope": {
        ZH_CN: "权限范围不足",
        ZH_TW: "權限範圍不足",
        EN: "Insufficient scope",
        JA_JP: "スコープが不足しています",
    },
    "error.admin_dormant": {
        ZH_CN: "管理面休眠中：尚未放权",
        ZH_TW: "管理麵休眠中：尚未授權",
        EN: "Admin surface is dormant: not yet enabled",
        JA_JP: "管理面は休止中です：まだ有効化されていません",
    },
    "error.enrollment_state": {
        ZH_CN: "入网状态不允许该操作",
        ZH_TW: "入網狀態不允許該操作",
        EN: "Enrollment state does not allow this action",
        JA_JP: "登録状態がこの操作を許可していません",
    },

    # ---------- 风险等级 ----------
    "risk.low": {
        ZH_CN: "低风险",
        ZH_TW: "低風險",
        EN: "Low risk",
        JA_JP: "低リスク",
    },
    "risk.medium": {
        ZH_CN: "中风险",
        ZH_TW: "中風險",
        EN: "Medium risk",
        JA_JP: "中リスク",
    },
    "risk.high": {
        ZH_CN: "高风险",
        ZH_TW: "高風險",
        EN: "High risk",
        JA_JP: "高リスク",
    },
    "risk.critical": {
        ZH_CN: "严重风险",
        ZH_TW: "嚴重風險",
        EN: "Critical risk",
        JA_JP: "重大リスク",
    },

    # ---------- 决策状态 ----------
    "decision.pending": {
        ZH_CN: "待处理",
        ZH_TW: "待處理",
        EN: "Pending",
        JA_JP: "保留中",
    },
    "decision.approved": {
        ZH_CN: "已批准",
        ZH_TW: "已批准",
        EN: "Approved",
        JA_JP: "承認済み",
    },
    "decision.rejected": {
        ZH_CN: "已拒绝",
        ZH_TW: "已拒絕",
        EN: "Rejected",
        JA_JP: "却下済み",
    },
    "decision.executing": {
        ZH_CN: "执行中",
        ZH_TW: "執行中",
        EN: "Executing",
        JA_JP: "実行中",
    },
    "decision.completed": {
        ZH_CN: "已完成",
        ZH_TW: "已完成",
        EN: "Completed",
        JA_JP: "完了",
    },
    "decision.failed": {
        ZH_CN: "已失败",
        ZH_TW: "已失敗",
        EN: "Failed",
        JA_JP: "失敗",
    },
    "decision.canceled": {
        ZH_CN: "已取消",
        ZH_TW: "已取消",
        EN: "Canceled",
        JA_JP: "取消済み",
    },

    # ---------- 审批状态 ----------
    "approval.pending": {
        ZH_CN: "等待审批",
        ZH_TW: "等待審批",
        EN: "Awaiting approval",
        JA_JP: "承認待ち",
    },
    "approval.approved": {
        ZH_CN: "审批通过",
        ZH_TW: "審批通過",
        EN: "Approval granted",
        JA_JP: "承認されました",
    },
    "approval.rejected": {
        ZH_CN: "审批驳回",
        ZH_TW: "審批駁回",
        EN: "Approval rejected",
        JA_JP: "承認が却下されました",
    },

    # ---------- 安全拒绝 ----------
    "security.auth_locked": {
        ZH_CN: "认证失败次数过多，暂时锁定",
        ZH_TW: "認證失敗次數過多，暫時鎖定",
        EN: "Too many authentication failures; temporarily locked",
        JA_JP: "認証失敗が多すぎるため一時的にロックされました",
    },
    "security.pairing_consumed": {
        ZH_CN: "配对码已使用（一次性）",
        ZH_TW: "配對碼已使用（一次性）",
        EN: "Pairing code already used (single-use)",
        JA_JP: "ペアリングコードは使用済みです（一度のみ有効）",
    },
    "security.pairing_expired": {
        ZH_CN: "配对码已过期",
        ZH_TW: "配對碼已過期",
        EN: "Pairing code expired",
        JA_JP: "ペアリングコードの有効期限が切れました",
    },
    "security.pairing_locked": {
        ZH_CN: "配对码失败尝试过多，申请已锁定",
        ZH_TW: "配對碼失敗嘗試過多，申請已鎖定",
        EN: "Too many failed pairing attempts; request locked",
        JA_JP: "ペアリングの失敗が多すぎるため申請がロックされました",
    },
    "security.pairing_incorrect": {
        ZH_CN: "配对码不正确",
        ZH_TW: "配對碼不正確",
        EN: "Incorrect pairing code",
        JA_JP: "ペアリングコードが正しくありません",
    },
    "security.device_revoked": {
        ZH_CN: "设备凭据已撤销",
        ZH_TW: "設備憑證已撤銷",
        EN: "Device credential revoked",
        JA_JP: "デバイス資格情報は取り消されました",
    },
    "security.request_decided": {
        ZH_CN: "申请已决断，不能重复操作",
        ZH_TW: "申請已決斷，不能重複操作",
        EN: "Request already decided; cannot repeat",
        JA_JP: "申請は既に決裁されており、再操作はできません",
    },
    "security.cross_tenant": {
        ZH_CN: "资源不属于当前租户",
        ZH_TW: "資源不屬於當前租戶",
        EN: "Resource does not belong to the current tenant",
        JA_JP: "リソースは現在のテナントに属していません",
    },
    "security.production_dev_key": {
        ZH_CN: "生产环境拒绝默认开发密钥，请注入真实密钥",
        ZH_TW: "生產環境拒絕預設開發金鑰，請注入真實金鑰",
        EN: "Production rejects default development keys; inject a real key",
        JA_JP: "本番環境ではデフォルトの開発鍵を拒否します。実際の鍵を設定してください",
    },
    "security.missing_credentials": {
        ZH_CN: "缺少认证凭据",
        ZH_TW: "缺少認證憑證",
        EN: "Missing authentication credentials",
        JA_JP: "認証資格情報がありません",
    },

    # ---------- 隔离体系（SDA-ISO-001/002/003，1.0.17） ----------
    "security.cross_user": {
        ZH_CN: "资源不属于当前用户",
        ZH_TW: "資源不屬於當前用戶",
        EN: "Resource does not belong to the current user",
        JA_JP: "リソースは現在のユーザーに属していません",
    },
    "security.capability_denied": {
        ZH_CN: "当前上下文不具备该能力",
        ZH_TW: "當前上下文不具備該能力",
        EN: "The current context does not have this capability",
        JA_JP: "現在のコンテキストにこの権限がありません",
    },
    "security.context_incomplete": {
        ZH_CN: "当前上下文缺少必需维度",
        ZH_TW: "當前上下文缺少必需維度",
        EN: "The current context is missing a required dimension",
        JA_JP: "現在のコンテキストに必須ディメンションがありません",
    },
    "security.sandbox_escape": {
        ZH_CN: "沙箱拒绝该文件访问",
        ZH_TW: "沙箱拒絕該文件訪問",
        EN: "The sandbox denied this file access",
        JA_JP: "サンドボックスはこのファイルアクセスを拒否しました",
    },
    "security.missing_user": {
        ZH_CN: "缺少用户归属标识",
        ZH_TW: "缺少用戶歸屬標識",
        EN: "Missing user ownership identifier",
        JA_JP: "ユーザー帰属識別子がありません",
    },

    # ---------- 逻辑纠偏（B5 验证层） ----------
    "correction.format": {
        ZH_CN: "格式不符合规范",
        ZH_TW: "格式不符合規範",
        EN: "Format does not match the specification",
        JA_JP: "形式が仕様に適合しません",
    },
    "correction.type": {
        ZH_CN: "类型不匹配",
        ZH_TW: "類型不匹配",
        EN: "Type mismatch",
        JA_JP: "型が一致しません",
    },
    "correction.existence": {
        ZH_CN: "引用的对象不存在",
        ZH_TW: "引用的物件不存在",
        EN: "Referenced object does not exist",
        JA_JP: "参照先のオブジェクトが存在しません",
    },
    "correction.option": {
        ZH_CN: "取值不在可选范围",
        ZH_TW: "取值不在可選範圍",
        EN: "Value is not among the allowed options",
        JA_JP: "値が許可された選択肢にありません",
    },
    "correction.range": {
        ZH_CN: "数值超出允许范围",
        ZH_TW: "數值超出允許範圍",
        EN: "Value out of allowed range",
        JA_JP: "値が許可された範囲外です",
    },
    "correction.duplicate": {
        ZH_CN: "内容重复",
        ZH_TW: "內容重複",
        EN: "Duplicate content",
        JA_JP: "内容が重複しています",
    },
    "correction.contradiction": {
        ZH_CN: "条件互相矛盾",
        ZH_TW: "條件互相矛盾",
        EN: "Conditions contradict each other",
        JA_JP: "条件が相互に矛盾しています",
    },
    "correction.hard_constraint": {
        ZH_CN: "违反硬约束",
        ZH_TW: "違反硬約束",
        EN: "Hard constraint violated",
        JA_JP: "ハード制約に違反しています",
    },
    "correction.evidence": {
        ZH_CN: "缺少证据支持",
        ZH_TW: "缺少證據支援",
        EN: "Missing supporting evidence",
        JA_JP: "裏付けとなる証拠がありません",
    },
    "correction.risk": {
        ZH_CN: "风险超出可接受水平",
        ZH_TW: "風險超出可接受水準",
        EN: "Risk exceeds the acceptable level",
        JA_JP: "リスクが許容水準を超えています",
    },
    "correction.suggestion": {
        ZH_CN: "纠偏建议：{suggestion}",
        ZH_TW: "糾偏建議：{suggestion}",
        EN: "Correction suggestion: {suggestion}",
        JA_JP: "修正提案：{suggestion}",
    },
    "correction.manual_confirm": {
        ZH_CN: "需人工确认后生效",
        ZH_TW: "需人工確認後生效",
        EN: "Takes effect after manual confirmation",
        JA_JP: "手動確認後に有効になります",
    },
    "correction.no_silent_replace": {
        ZH_CN: "系统不会静默替换或删除内容，所有纠偏需显式确认",
        ZH_TW: "系統不會靜默取代或刪除內容，所有糾偏需顯式確認",
        EN: "The system never silently replaces or deletes content; all corrections require explicit confirmation",
        JA_JP: "システムは内容を黙って置き換えたり削除したりしません。すべての修正は明示的な確認が必要です",
    },

    # ---------- 身份回复（B4 Senta 统一身份） ----------
    "identity.senta": {
        ZH_CN: "Senta",
        ZH_TW: "Senta",
        EN: "Senta",
        JA_JP: "Senta",
    },
    "identity.self_intro": {
        ZH_CN: "我是 Senta，你的决策助手。",
        ZH_TW: "我是 Senta，你的決策助手。",
        EN: "I am Senta, your decision assistant.",
        JA_JP: "私は Senta、あなたの意思決定アシスタントです。",
    },
    "identity.no_impersonation": {
        ZH_CN: "所有回复统一以 Senta 身份输出，不冒充底层模型供应商。",
        ZH_TW: "所有回覆統一以 Senta 身份輸出，不冒充底層模型供應商。",
        EN: "All replies are issued as Senta; underlying model vendors are never impersonated.",
        JA_JP: "すべての応答は Senta として出力され、基盤モデルの提供元を名乗ることはありません。",
    },
    "identity.multi_model_disclosure": {
        ZH_CN: "本回复由多个模型协同生成（{models}）。",
        ZH_TW: "本回覆由多個模型協同生成（{models}）。",
        EN: "This reply was generated collaboratively by multiple models ({models}).",
        JA_JP: "この応答は複数のモデル（{models}）の協働により生成されました。",
    },

    # ---------- 审计标题 ----------
    "audit.enrollment.requested": {
        ZH_CN: "设备发起入网申请",
        ZH_TW: "設備發起入網申請",
        EN: "Device requested enrollment",
        JA_JP: "デバイスが登録を申請しました",
    },
    "audit.enrollment.approved": {
        ZH_CN: "入网申请已批准",
        ZH_TW: "入網申請已批准",
        EN: "Enrollment request approved",
        JA_JP: "登録申請が承認されました",
    },
    "audit.enrollment.rejected": {
        ZH_CN: "入网申请已拒绝",
        ZH_TW: "入網申請已拒絕",
        EN: "Enrollment request rejected",
        JA_JP: "登録申請が却下されました",
    },
    "audit.enrollment.pairing_failed": {
        ZH_CN: "配对码校验失败",
        ZH_TW: "配對碼校驗失敗",
        EN: "Pairing code verification failed",
        JA_JP: "ペアリングコードの検証に失敗しました",
    },
    "audit.device.heartbeat": {
        ZH_CN: "设备心跳",
        ZH_TW: "設備心跳",
        EN: "Device heartbeat",
        JA_JP: "デバイスハートビート",
    },
    "audit.device.revoked": {
        ZH_CN: "设备已撤销",
        ZH_TW: "設備已撤銷",
        EN: "Device revoked",
        JA_JP: "デバイスが取り消されました",
    },
    "audit.device.restored": {
        ZH_CN: "设备已恢复",
        ZH_TW: "設備已恢復",
        EN: "Device restored",
        JA_JP: "デバイスが復元されました",
    },
    "audit.device.key_rotated": {
        ZH_CN: "设备密钥已轮换",
        ZH_TW: "設備金鑰已輪換",
        EN: "Device key rotated",
        JA_JP: "デバイス鍵がローテーションされました",
    },
    "audit.http.request": {
        ZH_CN: "HTTP 请求",
        ZH_TW: "HTTP 請求",
        EN: "HTTP request",
        JA_JP: "HTTP リクエスト",
    },

    # ---------- 设备状态 ----------
    "device.online": {
        ZH_CN: "在线",
        ZH_TW: "線上",
        EN: "Online",
        JA_JP: "オンライン",
    },
    "device.offline": {
        ZH_CN: "离线",
        ZH_TW: "離線",
        EN: "Offline",
        JA_JP: "オフライン",
    },
    "device.busy": {
        ZH_CN: "繁忙",
        ZH_TW: "繁忙",
        EN: "Busy",
        JA_JP: "ビジー",
    },
    "device.error": {
        ZH_CN: "故障",
        ZH_TW: "故障",
        EN: "Error",
        JA_JP: "エラー",
    },
    "device.registered": {
        ZH_CN: "已登记",
        ZH_TW: "已登記",
        EN: "Registered",
        JA_JP: "登録済み",
    },

    # ---------- 来源状态标签（B7） ----------
    "provenance.senta_generated": {
        ZH_CN: "Senta 生成",
        ZH_TW: "Senta 生成",
        EN: "Senta-generated",
        JA_JP: "Senta 生成",
    },
    "provenance.senta_assisted": {
        ZH_CN: "Senta 辅助生成",
        ZH_TW: "Senta 輔助生成",
        EN: "Senta-assisted",
        JA_JP: "Senta 支援生成",
    },
    "provenance.senta_edited": {
        ZH_CN: "Senta 生成后经人工编辑",
        ZH_TW: "Senta 生成後經人工編輯",
        EN: "Senta-generated, human-edited",
        JA_JP: "Senta 生成後、人工編集",
    },
    "provenance.senta_decision_record": {
        ZH_CN: "Senta 决策记录",
        ZH_TW: "Senta 決策記錄",
        EN: "Senta decision record",
        JA_JP: "Senta 決策記録",
    },
    "provenance.attestation_valid": {
        ZH_CN: "来源签名验证通过",
        ZH_TW: "來源簽名驗證透過",
        EN: "Attestation signature verified",
        JA_JP: "出处署名の検証に成功しました",
    },
    "provenance.attestation_invalid": {
        ZH_CN: "来源签名验证失败（内容可能被篡改）",
        ZH_TW: "來源簽名驗證失敗（內容可能被竄改）",
        EN: "Attestation verification failed (content may be tampered)",
        JA_JP: "出处署名の検証に失敗しました（内容が改ざんされた可能性があります）",
    },
    "provenance.watermark_low_confidence": {
        ZH_CN: "统计水印置信度较低，结果仅供参考",
        ZH_TW: "統計浮水印置信度較低，結果僅供參考",
        EN: "Statistical watermark confidence is low; result is indicative only",
        JA_JP: "統計的透かしの信頼度が低いため、結果は参考程度です",
    },

    # ---------- 共用词条 ----------
    "common.yes": {
        ZH_CN: "是",
        ZH_TW: "是",
        EN: "Yes",
        JA_JP: "はい",
    },
    "common.no": {
        ZH_CN: "否",
        ZH_TW: "否",
        EN: "No",
        JA_JP: "いいえ",
    },
    "common.unknown": {
        ZH_CN: "未知",
        ZH_TW: "未知",
        EN: "Unknown",
        JA_JP: "不明",
    },
    "common.system": {
        ZH_CN: "系统",
        ZH_TW: "系統",
        EN: "System",
        JA_JP: "システム",
    },
    # ---------- 2.0.0 第三轮新增（N11.3 事实锁 / N09.2 内容角色 / F06 语气 / N06.1 链段） ----------
    "common.none": {
        ZH_CN: "无",
        ZH_TW: "無",
        EN: "none",
        JA_JP: "なし",
    },
    "common.options": {
        ZH_CN: "候选方案数",
        ZH_TW: "候選方案數",
        EN: "options",
        JA_JP: "候補案の数",
    },
    "common.unknowns": {
        ZH_CN: "未知项数",
        ZH_TW: "未知項數",
        EN: "unknowns",
        JA_JP: "不明点の数",
    },
    "common.numbers": {
        ZH_CN: "关键数字",
        ZH_TW: "關鍵數字",
        EN: "key numbers",
        JA_JP: "主要な数値",
    },
    "constraint.hard": {
        ZH_CN: "硬约束",
        ZH_TW: "硬性約束",
        EN: "hard constraint",
        JA_JP: "ハード制約",
    },
    "decision.recommended": {
        ZH_CN: "推荐方案",
        ZH_TW: "推薦方案",
        EN: "recommended option",
        JA_JP: "推奨案",
    },
    "role.not_generated": {
        ZH_CN: "非生成内容（原文/资料/引用）",
        ZH_TW: "非生成內容（原文/資料/引用）",
        EN: "not generated (source text / material / quotation)",
        JA_JP: "生成でない内容（原文・資料・引用）",
    },
    "role.assisted_analysis": {
        ZH_CN: "辅助分析",
        ZH_TW: "輔助分析",
        EN: "assisted analysis",
        JA_JP: "補助分析",
    },
    "role.review": {
        ZH_CN: "审查意见",
        ZH_TW: "審查意見",
        EN: "review opinion",
        JA_JP: "レビュー意見",
    },
    "role.formatting": {
        ZH_CN: "格式处理",
        ZH_TW: "格式處理",
        EN: "formatting",
        JA_JP: "書式処理",
    },
    "tone.gentle": {
        ZH_CN: "温和：先接住情绪，再谈事实",
        ZH_TW: "溫和：先接住情緒，再談事實",
        EN: "Gentle: acknowledge feelings first, then the facts",
        JA_JP: "やわらか：気持ちを受け止めてから事実を話す",
    },
    "tone.direct": {
        ZH_CN: "直接：先给结论与理由",
        ZH_TW: "直接：先給結論與理由",
        EN: "Direct: conclusion and reasons first",
        JA_JP: "率直：結論と理由から",
    },
    "tone.rigorous": {
        ZH_CN: "严谨：先讲前提与不确定性",
        ZH_TW: "嚴謹：先講前提與不確定性",
        EN: "Rigorous: premises and uncertainty first",
        JA_JP: "厳密：前提と不確実性から",
    },
    "stage.completed": {
        ZH_CN: "已完成",
        ZH_TW: "已完成",
        EN: "completed",
        JA_JP: "完了",
    },
    "stage.pending": {
        ZH_CN: "待进行",
        ZH_TW: "待進行",
        EN: "pending",
        JA_JP: "未着手",
    },
    "notice.rule_generated": {
        ZH_CN: "由规则生成，不是模型措辞",
        ZH_TW: "由規則生成，不是模型措辭",
        EN: "generated by rules, not model wording",
        JA_JP: "ルールによる生成（モデルの文言ではない）",
    },
}


def validate_catalog(catalog: dict[str, dict[str, str]] | None = None) -> None:
    """目录完整性校验：每个 key 四门语言必须齐全（缺一项即 ValueError）。

    启动时调用——半翻译的目录比没有翻译更糟（用户以为有本地化，其实没有）。
    """
    catalog = catalog or CATALOG
    missing: list[str] = []
    for key, messages in catalog.items():
        for locale in SUPPORTED_LOCALES:
            if not messages.get(locale):
                missing.append(f"{key}[{locale}]")
    if missing:
        raise ValueError(f"消息目录缺少翻译: {', '.join(sorted(missing))}")
