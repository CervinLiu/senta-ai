export const SUPPORTED_LOCALES = ["zh-CN", "zh-TW", "en", "ja"];

const zhCN = {
  appTitle: "Senta AI by FromAlpha · 辅助决策人工智能",
  newProject: "新建项目", searchProjects: "搜索项目和记录", projects: "项目", preferencesAndData: "偏好与数据", localCredentialNote: "此设备以匿名凭据连接。项目数据已持久化在服务端；清除浏览器数据后，凭设备编号或内测码可恢复完整记录。",
  workspace: "工作区", untitledWorkspace: "未选择项目", conversation: "对话", understanding: "当前理解", result: "结果", newConversation: "新会话", addMaterial: "添加资料",
  emptyHeadline: "今天有什么选择，想一起理清？", emptyDescription: "从一个问题开始。Senta 会把已知、偏好、约束和还不知道的事分开，让你决定下一步。", startProject: "开始一个项目",
  composerPlaceholder: "先创建项目，再说说你在纠结什么…", draftSavedLocally: "草稿会留在这台设备；提交后由服务端处理。", rational: "理清事实", emotional: "也说说感受", send: "发送",
  structuredContext: "结构化背景", decisionOutput: "决策输出", giveThisChoiceAPlace: "先给这件事一个位置", projectName: "项目名称", projectNameExample: "例如：搬家方案", projectDescription: "简短说明（可选）", projectDescriptionExample: "这一轮想理清什么？", projectPrivacyNote: "会以匿名凭据保存到服务端；没有登录页，但资源仍由凭据隔离。", cancel: "取消", createProject: "创建项目",
  newDecision: "新建决策", whatAreYouDeciding: "这一次想比较什么？", decisionQuestion: "问题", decisionQuestionExample: "例如：我应该选择哪种搬家方式？", decisionDraftNote: "这会创建一个可编辑的背景草稿，不会自动开始比较。", createDecision: "建立背景",
  projectActions: "项目操作", exportJson: "导出 JSON 背景", exportMarkdown: "导出 Markdown 报告", deleteProject: "删除此项目", confirm: "确认", noteOptional: "备注（可选）",
  yourControl: "由你掌控", language: "语言", profile: "可控画像", profileHonesty: "只显示项目中已保存的偏好。当前比较接口没有“使用画像”的独立开关，因此不会把勾选误说成已影响本次结果。", profileAddPlaceholder: "例如：长期更重视可预期的时间安排", add: "添加",
  automation: "自动化", automationHonesty: "自动化仅可触发重新评估或通知，不会自动执行外部动作。计划任务是否常驻取决于服务器持续运行。", configureAutomation: "配置自动化", requestServerTick: "请求服务器 tick", localData: "本机数据", localDataExplanation: "本机保存匿名凭据、未发送草稿和未完成任务编号。项目、对话与决策持久化在服务端，导出可作为备份；清除浏览器数据后，在「本机账号」中凭设备编号或内测码即可恢复完整记录。", clearLocalRecovery: "清除本机恢复信息",
  automationName: "名称", trigger: "触发条件", triggerSpec: "触发说明", triggerSpecPlaceholder: "例如：每周一 09:00；由服务端解释具体规则", triggerSchedule: "按时间", triggerCondition: "条件变化", triggerFile: "资料变化", triggerInformation: "新信息", triggerResource: "预算、时间或资源变化", triggerFailure: "任务失败", automationServerNote: "创建后只有服务器调度器运行或你主动请求 tick 时才会检查；不会承诺浏览器关闭后仍持续运行。", create: "创建",
  noProjects: "还没有项目", noMatchingProjects: "没有匹配的项目", noProjectSelected: "先创建或打开一个项目，再开始对话。", noDecision: "对话可以先帮你理清事情。准备好后，再建立一份可核对的背景。", createDecision: "建立背景", createDecisionShort: "建立决策背景",
  noResult: "确认背景并开始比较后，结构化结果会在这里出现。不会先填入示例结论。", noMaterials: "尚未添加资料", uploadStatus: "正在上传并请求服务器解析", uploadComplete: "资料已交给服务器；解析状态以服务端返回为准。", uploadFailed: "资料未上传成功，文件仍在你的设备上。",
  problem: "问题", goals: "目标", options: "候选方案", constraints: "硬约束", preferences: "偏好与权重", facts: "已知事实", unknowns: "未知信息", addGoal: "添加目标", addOption: "添加方案", addConstraint: "添加约束", addPreference: "添加比较维度", addFact: "添加事实", addUnknown: "添加未知", saveBackground: "保存背景", saveAndCompare: "确认并开始比较", backgroundSaved: "背景已保存", unsavedBackground: "本机有未保存调整", savedBackground: "已同步", backgroundSaveFailed: "背景未保存，调整仍留在本机。", confirmUnderstanding: "我确认以上是当前理解；事实、偏好、推测和未知已分别核对。", confirmationNote: "确认后才会请求服务器开始比较。你仍可在之后修改条件并重新比较。", compareModeQuick: "快速比较", compareModeDeep: "深入复核", compareMode: "比较方式",
  goalStatement: "目标", priority: "优先级", optionName: "方案名称", optionDescription: "说明", cost: "成本", timeDays: "时间（天）", risk: "风险", benefit: "收益", source: "来源", hard: "硬约束", soft: "比较偏好", constraintStatement: "约束说明", checkAttribute: "属性", checkOperator: "运算", checkValue: "阈值", dimension: "比较维度", weight: "权重", direction: "方向", maximize: "越高越好", minimize: "越低越好", factStatement: "事实", unknownQuestion: "需要确认什么？", unknownImpact: "影响", blocking: "会阻断最终推荐", userSource: "用户", inferenceSource: "系统推测", importedSource: "导入资料", modelSource: "模型提出", unknownSource: "来源未知",
  taskQueued: "已排队，等待服务器处理", taskRunning: "服务器正在处理", taskCancelling: "正在取消；等待服务器确认", taskCompleted: "已完成", taskFailed: "处理失败", taskCancelled: "服务器确认已取消", taskStage: "当前阶段：{stage}", cancelTask: "取消", retryBySending: "原始输入仍保留在草稿中，可检查后再次提交。", chatTask: "正在整理你的消息", compareTask: "正在比较方案", taskRestored: "正在恢复未完成的服务端任务", pendingMessage: "等待服务器接收", failedMessage: "未由服务器完成",
  recommendation: "当前建议", relativeSupport: "相对支持度", supportMeaning: "仅表示当前证据、约束和权重下的相对比较，不是现实成功概率。", eliminated: "不满足约束", reasons: "为什么这样看", risks: "风险与前提", evidence: "依据与来源", thirdOption: "第三选择", noThirdOption: "服务端没有形成合格的第三选择。", addThirdOption: "加入候选并重新比较", thirdOptionAdded: "第三选择已加入本机背景草稿，请确认后重新比较。", noRecommendation: "暂不下结论", unknownsAffecting: "仍会影响结论的未知", analysisSummary: "分析过程摘要", versions: "版本与变化", noVersions: "服务端尚未返回版本记录。", exportReport: "导出报告", createPlan: "生成行动计划", copyPlan: "复制计划", planUnavailable: "尚未生成计划。外部执行目前未接通；可以先生成并复制行动计划。", planGenerated: "行动计划已由服务器生成；这不等于任何外部动作已经完成。", copyUnavailable: "浏览器无法写入剪贴板，请使用导出报告。", copied: "已复制到剪贴板。", review: "复盘", reviewPlaceholder: "记录实际发生了什么；这不会把预测当成事实。", saveReview: "保存复盘", reviewSaved: "复盘已保存为实际反馈。", noAnalysis: "服务端未返回可展示的分析摘要。",
  deleteProjectTitle: "删除此项目？", deleteProjectDescription: "将请求删除当前项目及其服务端关联记录。此操作只影响你当前匿名凭据能访问的资源，且无法由前端恢复。", clearLocalTitle: "清除本机恢复信息？", clearLocalDescription: "将删除此浏览器保存的匿名凭据、草稿和未完成任务编号。不会请求删除服务端项目。", planTitle: "生成行动计划？", planDescription: "会请求服务端依据当前决策结果生成计划。生成计划不代表执行、提交或外部动作已完成。", confirmDelete: "删除项目", confirmClear: "清除本机信息", confirmPlan: "生成计划",
  newConversationTitle: "新会话", newConversationDescription: "将在当前项目内创建一个空会话，不会把其他会话的所有私有内容自动混入。", createConversation: "创建会话", projectCreated: "项目已创建", conversationCreated: "新会话已创建", decisionCreated: "决策背景已建立", serverUnavailable: "无法连接服务端", authFailed: "匿名凭据无法刷新，请重新连接。", actionFailed: "操作未完成：{message}", statusConnected: "已连接", statusConnecting: "正在连接", statusOffline: "服务端暂不可用",
  profileEmpty: "当前项目没有已保存的画像项。", profileAdded: "画像项已保存。", profileDeleted: "画像项已删除。", automationEmpty: "当前项目没有自动化。", automationCreated: "自动化已创建；需要服务器运行才能按触发条件检查。", automationTicked: "已请求一次服务端 tick；这不表示已长期运行。", automationPaused: "自动化已暂停。", automationResumed: "自动化已恢复。", statusNeedsServer: "需要服务器运行", statusActive: "已启用", statusPaused: "已暂停", pause: "暂停", resume: "恢复",
  materialTitle: "资料", materialDelete: "撤回资料", materialDeleted: "资料已撤回。", materialStatus: "状态：{status}", speechUnavailable: "原生语音未接通，请使用文字输入或上传音频文件。", voiceUnavailableDetail: "GLM、GeoIP 与语音服务未配置；此页面不会用麦克风图标假装完成转写。", noCapabilities: "服务端未返回能力详情。",
  versionCurrent: "当前 v{version}", versionChange: "变化", noVersionChange: "服务端没有提供可比较的字段变化。", automationAction: "重新评估当前决策", needsDecisionForAutomation: "请先建立当前项目的决策背景后再配置重新评估。", languageChanged: "界面语言已切换。",
};

const zhTW = {
  appTitle: "Senta AI by FromAlpha · 輔助決策人工智慧", newProject: "新增專案", searchProjects: "搜尋專案與紀錄", projects: "專案", preferencesAndData: "偏好與資料", localCredentialNote: "此裝置以匿名憑據連線。專案資料已持久化在服務端；清除瀏覽器資料後，憑設備編號或內測碼可還原完整紀錄。", workspace: "工作區", untitledWorkspace: "尚未選擇專案", conversation: "對話", understanding: "目前理解", result: "結果", newConversation: "新增對話", addMaterial: "新增資料", emptyHeadline: "今天有什麼選擇，想一起理清？", emptyDescription: "從一個問題開始。Senta 會分開已知、偏好、約束與未知，讓你決定下一步。", startProject: "開始一個專案", composerPlaceholder: "先建立專案，再說說你在糾結什麼…", draftSavedLocally: "草稿會留在這台裝置；送出後由伺服器處理。", rational: "理清事實", emotional: "也說說感受", send: "送出",
  structuredContext: "結構化背景", decisionOutput: "決策輸出", giveThisChoiceAPlace: "先給這件事一個位置", projectName: "專案名稱", projectNameExample: "例如：搬家方案", projectDescription: "簡短說明（選填）", projectDescriptionExample: "這一輪想理清什麼？", projectPrivacyNote: "會以匿名憑據儲存到伺服器；沒有登入頁，但資源仍由憑據隔離。", cancel: "取消", createProject: "建立專案", newDecision: "新增決策", whatAreYouDeciding: "這一次想比較什麼？", decisionQuestion: "問題", decisionQuestionExample: "例如：我應該選擇哪種搬家方式？", decisionDraftNote: "這會建立可編輯的背景草稿，不會自動開始比較。", createDecision: "建立背景", projectActions: "專案操作", exportJson: "匯出 JSON 背景", exportMarkdown: "匯出 Markdown 報告", deleteProject: "刪除此專案", confirm: "確認", noteOptional: "備註（選填）",
  yourControl: "由你掌控", language: "語言", profile: "可控畫像", profileHonesty: "只顯示專案中已儲存的偏好。現有比較介面沒有「使用畫像」的獨立開關，因此不會把勾選誤說成已影響這次結果。", profileAddPlaceholder: "例如：長期更重視可預期的時間安排", add: "新增", automation: "自動化", automationHonesty: "自動化只能觸發重新評估或通知，不會自動執行外部動作。計畫任務是否常駐取決於伺服器持續運作。", configureAutomation: "設定自動化", requestServerTick: "請求伺服器 tick", localData: "本機資料", localDataExplanation: "本機儲存匿名憑據、未送出草稿及未完成任務編號。專案、對話與決策持久化在服務端，匯出可作備份；清除瀏覽器資料後，在「本機帳號」中憑設備編號或內測碼即可還原完整紀錄。", clearLocalRecovery: "清除本機復原資訊", automationName: "名稱", trigger: "觸發條件", triggerSpec: "觸發說明", triggerSpecPlaceholder: "例如：每週一 09:00；由伺服器解釋具體規則", triggerSchedule: "按時間", triggerCondition: "條件變化", triggerFile: "資料變化", triggerInformation: "新資訊", triggerResource: "預算、時間或資源變化", triggerFailure: "任務失敗", automationServerNote: "建立後只有伺服器排程器運行或你主動請求 tick 時才會檢查；不承諾瀏覽器關閉後仍持續運行。", create: "建立",
};

const en = {
  appTitle: "Senta AI by FromAlpha · Decision-Support AI", newProject: "New project", searchProjects: "Search projects and records", projects: "Projects", preferencesAndData: "Preferences & data", localCredentialNote: "This device uses an anonymous credential. Projects are persisted on the server; after clearing browser data, the device ID or beta code restores the full record.", workspace: "Workspace", untitledWorkspace: "No project selected", conversation: "Conversation", understanding: "Current understanding", result: "Result", newConversation: "New conversation", addMaterial: "Add material", emptyHeadline: "What choice is on your mind today?", emptyDescription: "Start with a question. Senta separates what is known, preferred, constrained, and still unknown, so you can choose the next step.", startProject: "Start a project", composerPlaceholder: "Create a project, then tell me what you are weighing…", draftSavedLocally: "Drafts stay on this device; the server handles submitted work.", rational: "Clarify facts", emotional: "Share how it feels", send: "Send",
  structuredContext: "Structured context", decisionOutput: "Decision output", giveThisChoiceAPlace: "Give this choice a place", projectName: "Project name", projectNameExample: "For example: Moving options", projectDescription: "Short description (optional)", projectDescriptionExample: "What do you want to clarify in this round?", projectPrivacyNote: "It is saved to the server with an anonymous credential. There is no sign-in screen, but resources remain credential-isolated.", cancel: "Cancel", createProject: "Create project", newDecision: "New decision", whatAreYouDeciding: "What are you comparing this time?", decisionQuestion: "Question", decisionQuestionExample: "For example: Which move should I choose?", decisionDraftNote: "This creates an editable context draft. It will not start a comparison automatically.", createDecision: "Build context", projectActions: "Project actions", exportJson: "Export JSON context", exportMarkdown: "Export Markdown report", deleteProject: "Delete this project", confirm: "Confirm", noteOptional: "Note (optional)",
  yourControl: "In your control", language: "Language", profile: "Controllable profile", profileHonesty: "Only saved project preferences appear here. The current comparison API has no separate “use profile” switch, so a checkbox will not be misrepresented as affecting this result.", profileAddPlaceholder: "For example: I value predictable time over the long term", add: "Add", automation: "Automation", automationHonesty: "Automation can only trigger re-evaluation or notification; it never executes an external action automatically. Persistent scheduling depends on the server staying online.", configureAutomation: "Configure automation", requestServerTick: "Request server tick", localData: "Local data", localDataExplanation: "This browser stores the anonymous credential, unsent drafts and unfinished task IDs. Projects, conversations and decisions are persisted on the server; export can be a backup. After clearing browser data, use the device ID or beta code in Local account to restore the full record.", clearLocalRecovery: "Clear local recovery", automationName: "Name", trigger: "Trigger", triggerSpec: "Trigger note", triggerSpecPlaceholder: "For example: Monday 09:00; the server interprets the detailed rule", triggerSchedule: "Time-based", triggerCondition: "Condition change", triggerFile: "Material change", triggerInformation: "New information", triggerResource: "Budget, time, or resource change", triggerFailure: "Task failure", automationServerNote: "After creation, checks happen only while the server scheduler runs or when you request a tick. It does not promise to continue after the browser closes.", create: "Create",
};

const ja = {
  appTitle: "Senta AI by FromAlpha · 意思決定支援AI", newProject: "新しいプロジェクト", searchProjects: "プロジェクトと記録を検索", projects: "プロジェクト", preferencesAndData: "設定とデータ", localCredentialNote: "この端末は匿名の認証情報を使います。プロジェクトはサーバーに永続保存されます。ブラウザデータを消去しても、デバイスIDまたはベータコードで全記録を復元できます。", workspace: "ワークスペース", untitledWorkspace: "プロジェクトが未選択です", conversation: "対話", understanding: "現在の理解", result: "結果", newConversation: "新しい対話", addMaterial: "資料を追加", emptyHeadline: "今日はどんな選択を整理しますか？", emptyDescription: "ひとつの問いから始めましょう。Senta は既知のこと、好み、制約、未知のことを分け、次の一歩を選べるようにします。", startProject: "プロジェクトを始める", composerPlaceholder: "先にプロジェクトを作成してから、迷っていることを教えてください…", draftSavedLocally: "下書きはこの端末に残り、送信後はサーバーが処理します。", rational: "事実を整理", emotional: "気持ちも話す", send: "送信",
  structuredContext: "構造化された背景", decisionOutput: "意思決定の出力", giveThisChoiceAPlace: "この選択に場所をつくる", projectName: "プロジェクト名", projectNameExample: "例：引越しの選択肢", projectDescription: "短い説明（任意）", projectDescriptionExample: "今回は何を整理したいですか？", projectPrivacyNote: "匿名の認証情報でサーバーに保存されます。サインイン画面はありませんが、リソースは認証情報ごとに分離されます。", cancel: "キャンセル", createProject: "プロジェクトを作成", newDecision: "新しい意思決定", whatAreYouDeciding: "今回は何を比べますか？", decisionQuestion: "問い", decisionQuestionExample: "例：どの引越し方法を選ぶべき？", decisionDraftNote: "編集できる背景の下書きを作成します。比較は自動で始まりません。", createDecision: "背景を作成", projectActions: "プロジェクト操作", exportJson: "JSON 背景を出力", exportMarkdown: "Markdown レポートを出力", deleteProject: "このプロジェクトを削除", confirm: "確認", noteOptional: "メモ（任意）",
  yourControl: "あなたが管理します", language: "言語", profile: "管理できるプロファイル", profileHonesty: "ここには保存済みのプロジェクト設定だけが表示されます。現在の比較 API にはプロファイル利用の個別スイッチがないため、チェックが今回の結果に影響したとは表示しません。", profileAddPlaceholder: "例：長期的には予測しやすい時間を重視する", add: "追加", automation: "自動化", automationHonesty: "自動化は再評価または通知のみを起動し、外部アクションを自動実行しません。継続的なスケジュールはサーバーの稼働に依存します。", configureAutomation: "自動化を設定", requestServerTick: "サーバー tick を要求", localData: "端末内データ", localDataExplanation: "このブラウザは匿名認証情報、未送信の下書き、未完了タスク ID を保存します。プロジェクト・対話・決定はサーバーに永続保存され、出力はバックアップになります。ブラウザデータを消した後も、「ローカルアカウント」でデバイスIDまたはベータコードを使えば全記録を復元できます。", clearLocalRecovery: "端末の復元情報を消去", automationName: "名前", trigger: "起動条件", triggerSpec: "条件の説明", triggerSpecPlaceholder: "例：毎週月曜 09:00。詳細な規則はサーバーが解釈します", triggerSchedule: "時刻", triggerCondition: "条件の変化", triggerFile: "資料の変化", triggerInformation: "新しい情報", triggerResource: "予算・時間・リソースの変化", triggerFailure: "タスク失敗", automationServerNote: "作成後の確認は、サーバーのスケジューラが動いている間、または tick を要求したときだけ行われます。ブラウザを閉じたあとも続くことは保証しません。", create: "作成",
};

Object.assign(zhCN, {
  modelConnections: "模型连接状态", modelConnectionsHonesty: "状态来自服务端能力声明。已配置不等于已验证；鉴权失败时不会用示例回复替代。",
  modelConfigured: "已配置，尚未验证", modelAuthFailed: "鉴权失败", modelVerified: "已验证", modelUnavailable: "未配置或服务端未声明",
  comparisonMode: "比较方式", quickComparison: "快速比较", deepComparison: "深入复核",
  noRanking: "资料不足，暂不排序。未填写的数值不会被补成 0 或默认比例。", modelAnalysis: "模型分析，待核对", modelAnalysisNote: "不替代已确认事实", deepReviewSummary: "深入复核摘要", notChainOfThought: "服务端返回；非思维链", viewConsensus: "查看一致与分歧", consensus: "一致意见", dissent: "少数／分歧意见", reviewer: "审阅",
});
Object.assign(zhTW, {
  modelConnections: "模型連線狀態", modelConnectionsHonesty: "狀態來自伺服器能力聲明。已設定不代表已驗證；鑑權失敗時不會以範例回覆替代。",
  modelConfigured: "已設定，尚未驗證", modelAuthFailed: "鑑權失敗", modelVerified: "已驗證", modelUnavailable: "未設定或伺服器未聲明",
  comparisonMode: "比較方式", quickComparison: "快速比較", deepComparison: "深入複核",
  noRanking: "資料不足，暫不排序。未填的數值不會補成 0 或預設比例。", modelAnalysis: "模型分析，待核對", modelAnalysisNote: "不取代已確認事實", deepReviewSummary: "深入複核摘要", notChainOfThought: "由伺服器回傳；非思維鏈", viewConsensus: "查看一致與分歧", consensus: "一致意見", dissent: "少數／分歧意見", reviewer: "審閱",
});
Object.assign(en, {
  modelConnections: "Model connection status", modelConnectionsHonesty: "Status comes from the server capability declaration. Configured does not mean verified; an authentication failure is never replaced with a sample reply.",
  modelConfigured: "Configured, not yet verified", modelAuthFailed: "Authentication failed", modelVerified: "Verified", modelUnavailable: "Not configured or not declared by the server",
  comparisonMode: "Comparison mode", quickComparison: "Quick comparison", deepComparison: "Deep review",
  noRanking: "There is not enough material to rank options yet. Blank values are not turned into 0 or a default share.", modelAnalysis: "Model analysis — verify it", modelAnalysisNote: "Does not replace confirmed facts", deepReviewSummary: "Deep review summary", notChainOfThought: "Returned by the server; not chain-of-thought", viewConsensus: "View consensus and dissent", consensus: "Consensus", dissent: "Dissent", reviewer: "Review",
});
Object.assign(ja, {
  modelConnections: "モデル接続状態", modelConnectionsHonesty: "状態はサーバーの能力宣言に基づきます。設定済みは検証済みを意味せず、認証失敗時にサンプル応答で代替することはありません。",
  modelConfigured: "設定済み・未検証", modelAuthFailed: "認証に失敗", modelVerified: "検証済み", modelUnavailable: "未設定、またはサーバーから未宣言",
  comparisonMode: "比較方法", quickComparison: "クイック比較", deepComparison: "詳細レビュー",
  noRanking: "資料が不足しているため、まだ順位付けしません。未入力の値を 0 や既定の比率に補うことはありません。", modelAnalysis: "モデル分析・要確認", modelAnalysisNote: "確認済みの事実を置き換えません", deepReviewSummary: "詳細レビューの要約", notChainOfThought: "サーバーからの応答であり、思考過程ではありません", viewConsensus: "一致点と相違点を見る", consensus: "一致した見解", dissent: "少数／相違する見解", reviewer: "レビュー",
});

Object.assign(zhCN, {
  composerPlaceholder: "说说你正在权衡什么…", profileHonesty: "这里显示本项目已保存的偏好。是否让服务端在后续分析中使用已确认画像，由下方开关明确控制。", noConversation: "还没有会话", chooseConversation: "选择历史会话", expandPanel: "展开面板", collapsePanel: "收起面板",
  versionCreatedAt: "创建时间", versionPreview: "历史背景预览", versionPreviewOnly: "仅供查看历史背景与差异；这不会恢复、覆盖或提交当前内容。", versionNoContext: "该版本未返回可预览的背景。", versionRecommendation: "当时的建议",
  downloadOriginal: "下载原件", sourceReference: "来源", downloadStarted: "下载已开始。", serverExportSavedOnly: "已导出服务端已保存版本；本机未保存的背景调整不在此文件中。", localDraftTitle: "本机未保存草稿", localDraftNotice: "此文件仅来自本机未保存草稿，未由服务端保存或验证，不能作为已确认报告。", localDraftDownloaded: "服务端报告暂不可得，已下载本机未保存草稿（未验证）。",
  profileEnabled: "在此项目的后续分析中使用已确认画像", profileUsageControl: "关闭后，消息里明确写出的偏好仍会按本次对话内容处理。", profileConfirmed: "已确认", profileUnconfirmed: "未确认", edit: "编辑", save: "保存", profileUpdated: "画像项已更新。",
});

Object.assign(zhTW, {
  composerPlaceholder: "說說你正在權衡什麼…", profileHonesty: "這裡顯示本專案已儲存的偏好。是否讓伺服器在後續分析中使用已確認畫像，會由下方開關明確控制。", noConversation: "尚無對話", chooseConversation: "選擇歷史對話", expandPanel: "展開面板", collapsePanel: "收合面板",
  versionCreatedAt: "建立時間", versionPreview: "歷史背景預覽", versionPreviewOnly: "僅供查看歷史背景與差異；不會還原、覆寫或提交目前內容。", versionNoContext: "此版本未回傳可預覽的背景。", versionRecommendation: "當時的建議",
  downloadOriginal: "下載原件", sourceReference: "來源", downloadStarted: "下載已開始。", serverExportSavedOnly: "已匯出伺服器已儲存版本；本機未儲存的背景調整不在此檔案中。", localDraftTitle: "本機未儲存草稿", localDraftNotice: "此檔案僅來自本機未儲存草稿，未由伺服器儲存或驗證，不能作為已確認報告。", localDraftDownloaded: "伺服器報告暫時無法取得，已下載本機未儲存草稿（未驗證）。",
  profileEnabled: "在此專案的後續分析中使用已確認畫像", profileUsageControl: "關閉後，訊息中明確寫出的偏好仍會依本次對話內容處理。", profileConfirmed: "已確認", profileUnconfirmed: "未確認", edit: "編輯", save: "儲存", profileUpdated: "畫像項目已更新。",
});

Object.assign(en, {
  composerPlaceholder: "Tell me what you are weighing…", profileHonesty: "This shows preferences saved for this project. The switch below explicitly controls whether the server may use confirmed profile items in later analysis.", noConversation: "No conversation yet", chooseConversation: "Choose a previous conversation", expandPanel: "Expand panel", collapsePanel: "Collapse panel",
  versionCreatedAt: "Created", versionPreview: "Historical context preview", versionPreviewOnly: "This only previews historical context and differences. It does not restore, overwrite, or submit the current content.", versionNoContext: "This version did not return context that can be previewed.", versionRecommendation: "Recommendation at the time",
  downloadOriginal: "Download original", sourceReference: "Source", downloadStarted: "Download started.", serverExportSavedOnly: "The saved server version was exported; unsaved local context edits are not in this file.", localDraftTitle: "Local unsaved draft", localDraftNotice: "This file contains only a local unsaved draft. It was not saved or verified by the server and is not a confirmed report.", localDraftDownloaded: "The server report is unavailable; a local unsaved draft (not verified) was downloaded.",
  profileEnabled: "Use confirmed profile items in later analysis for this project", profileUsageControl: "Turning this off does not suppress preferences you explicitly state in messages; those remain part of this conversation.", profileConfirmed: "Confirmed", profileUnconfirmed: "Unconfirmed", edit: "Edit", save: "Save", profileUpdated: "Profile item updated.",
});

Object.assign(ja, {
  composerPlaceholder: "迷っていることを教えてください…", profileHonesty: "ここにはこのプロジェクトに保存された好みを表示します。確認済みプロファイル項目を後続の分析でサーバーが使うかどうかは、下のスイッチで明示的に制御します。", noConversation: "会話はまだありません", chooseConversation: "過去の会話を選ぶ", expandPanel: "パネルを開く", collapsePanel: "パネルを閉じる",
  versionCreatedAt: "作成日時", versionPreview: "履歴の背景プレビュー", versionPreviewOnly: "履歴の背景と差分を見るだけです。現在の内容を復元、上書き、送信することはありません。", versionNoContext: "このバージョンにはプレビューできる背景が返されていません。", versionRecommendation: "当時の提案",
  downloadOriginal: "原本をダウンロード", sourceReference: "出所", downloadStarted: "ダウンロードを開始しました。", serverExportSavedOnly: "サーバーに保存済みの版を出力しました。未保存のローカル背景編集はこのファイルに含まれません。", localDraftTitle: "未保存のローカル下書き", localDraftNotice: "このファイルは未保存のローカル下書きのみを含みます。サーバーで保存・検証されておらず、確認済みレポートではありません。", localDraftDownloaded: "サーバーレポートを取得できないため、未保存のローカル下書き（未検証）をダウンロードしました。",
  profileEnabled: "このプロジェクトの後続分析で確認済みプロファイル項目を使う", profileUsageControl: "オフにしても、メッセージで明示した好みはこの会話の内容として扱われます。", profileConfirmed: "確認済み", profileUnconfirmed: "未確認", edit: "編集", save: "保存", profileUpdated: "プロファイル項目を更新しました。",
});

// 2026-11-08 补齐：结构化背景编辑、任务状态、计划/导入相关共 89 个 key 原先只有简中，
// zh-TW/en/ja 全部静默回退，等于"翻译了界面、没翻译表单"。这里逐条补齐。
Object.assign(zhTW, {
  noMatchingProjects: "沒有符合的專案", createDecisionShort: "建立決策背景", noMaterials: "尚未新增資料",
  uploadStatus: "正在上傳並請伺服器解析", uploadComplete: "資料已交給伺服器；解析狀態以伺服器回傳為準。", uploadFailed: "資料未上傳成功，檔案仍在你的裝置上。",
  problem: "問題", goals: "目標", options: "候選方案", constraints: "硬性約束", preferences: "偏好與權重", facts: "已知事實", unknowns: "未知資訊",
  addGoal: "新增目標", addOption: "新增方案", addConstraint: "新增約束", addPreference: "新增比較維度", addFact: "新增事實", addUnknown: "新增未知",
  saveBackground: "儲存背景", saveAndCompare: "確認並開始比較",
  goalStatement: "目標", priority: "優先順序", optionName: "方案名稱", optionDescription: "說明",
  cost: "成本", timeDays: "時間（天）", risk: "風險", benefit: "收益", source: "來源",
  hard: "硬性約束", soft: "比較偏好", constraintStatement: "約束說明",
  checkAttribute: "屬性", checkOperator: "運算", checkValue: "閾值",
  dimension: "比較維度", weight: "權重", direction: "方向", maximize: "越高越好", minimize: "越低越好",
  factStatement: "事實", unknownQuestion: "需要確認什麼？", unknownImpact: "影響", blocking: "會阻斷最終推薦",
  userSource: "使用者", inferenceSource: "系統推測", importedSource: "匯入資料", modelSource: "模型提出", unknownSource: "來源未知",
  taskCancelling: "正在取消；等待伺服器確認", taskCompleted: "已完成", cancelTask: "取消",
  retryBySending: "原始輸入仍保留在草稿中，可檢查後再次送出。",
  chatTask: "正在整理你的訊息", compareTask: "正在比較方案", taskRestored: "正在還原未完成的伺服器任務",
  pendingMessage: "等待伺服器接收", failedMessage: "未由伺服器完成",
  relativeSupport: "相對支持度", evidence: "依據與來源",
  addThirdOption: "加入候選並重新比較", thirdOptionAdded: "第三選擇已加入本機背景草稿，請確認後重新比較。",
  unknownsAffecting: "仍會影響結論的未知", analysisSummary: "分析過程摘要",
  versions: "版本與變化", noVersions: "伺服器尚未回傳版本紀錄。",
  exportReport: "匯出報告", createPlan: "產生行動計畫", copyPlan: "複製計畫",
  copyUnavailable: "瀏覽器無法寫入剪貼簿，請改用匯出報告。", copied: "已複製到剪貼簿。",
  noAnalysis: "伺服器未回傳可顯示的分析摘要。", confirmClear: "清除本機資訊", confirmPlan: "產生計畫",
  newConversationTitle: "新對話", newConversationDescription: "將在目前專案內建立一個空白對話，不會自動混入其他對話的所有私人內容。",
  createConversation: "建立對話", projectCreated: "專案已建立", conversationCreated: "新對話已建立",
  decisionCreated: "決策背景已建立", statusConnected: "已連線", statusConnecting: "正在連線",
  automationEmpty: "目前專案沒有自動化。", pause: "暫停", resume: "恢復",
  materialTitle: "資料", materialStatus: "狀態：{status}", automationAction: "重新評估目前決策",
});

Object.assign(en, {
  noMatchingProjects: "No matching projects", createDecisionShort: "Build decision context", noMaterials: "No material added yet",
  uploadStatus: "Uploading and asking the server to parse", uploadComplete: "The server has the file; parsing status follows the server response.", uploadFailed: "Upload did not succeed; the file is still on your device.",
  problem: "Problem", goals: "Goals", options: "Options", constraints: "Hard constraints", preferences: "Preferences and weights", facts: "Known facts", unknowns: "Unknowns",
  addGoal: "Add goal", addOption: "Add option", addConstraint: "Add constraint", addPreference: "Add comparison dimension", addFact: "Add fact", addUnknown: "Add unknown",
  saveBackground: "Save context", saveAndCompare: "Confirm and start comparison",
  goalStatement: "Goal", priority: "Priority", optionName: "Option name", optionDescription: "Description",
  cost: "Cost", timeDays: "Time (days)", risk: "Risk", benefit: "Benefit", source: "Source",
  hard: "Hard constraint", soft: "Comparison preference", constraintStatement: "Constraint note",
  checkAttribute: "Attribute", checkOperator: "Operator", checkValue: "Threshold",
  dimension: "Dimension", weight: "Weight", direction: "Direction", maximize: "Higher is better", minimize: "Lower is better",
  factStatement: "Fact", unknownQuestion: "What needs confirming?", unknownImpact: "Impact", blocking: "Blocks the final recommendation",
  userSource: "User", inferenceSource: "System inference", importedSource: "Imported material", modelSource: "Proposed by model", unknownSource: "Unknown source",
  taskCancelling: "Cancelling; waiting for the server to confirm", taskCompleted: "Completed", cancelTask: "Cancel",
  retryBySending: "The original input is still in your draft; check it and send again.",
  chatTask: "Organising your message", compareTask: "Comparing options", taskRestored: "Restoring an unfinished server task",
  pendingMessage: "Waiting for the server to accept", failedMessage: "Not completed by the server",
  relativeSupport: "Relative support", evidence: "Basis and sources",
  addThirdOption: "Add to options and compare again", thirdOptionAdded: "The third option is in your local draft; confirm it and compare again.",
  unknownsAffecting: "Unknowns that still affect the conclusion", analysisSummary: "Analysis summary",
  versions: "Versions and changes", noVersions: "The server has not returned any version record yet.",
  exportReport: "Export report", createPlan: "Create action plan", copyPlan: "Copy plan",
  copyUnavailable: "The browser cannot write to the clipboard; use Export report instead.", copied: "Copied to clipboard.",
  noAnalysis: "The server returned no analysis summary to display.", confirmClear: "Clear local information", confirmPlan: "Create plan",
  newConversationTitle: "New conversation", newConversationDescription: "Creates an empty conversation in this project. It does not merge private content from other conversations.",
  createConversation: "Create conversation", projectCreated: "Project created", conversationCreated: "New conversation created",
  decisionCreated: "Decision context created", statusConnected: "Connected", statusConnecting: "Connecting",
  automationEmpty: "This project has no automations.", pause: "Pause", resume: "Resume",
  materialTitle: "Material", materialStatus: "Status: {status}", automationAction: "Re-evaluate the current decision",
});

Object.assign(ja, {
  noMatchingProjects: "一致するプロジェクトがありません", createDecisionShort: "意思決定の背景を作成", noMaterials: "資料はまだありません",
  uploadStatus: "アップロードし、サーバーに解析を依頼しています", uploadComplete: "資料はサーバーに渡りました。解析状況はサーバーの応答に従います。", uploadFailed: "アップロードできませんでした。ファイルは端末に残っています。",
  problem: "問い", goals: "目標", options: "候補", constraints: "ハード制約", preferences: "好みと重み", facts: "既知の事実", unknowns: "未知の情報",
  addGoal: "目標を追加", addOption: "候補を追加", addConstraint: "制約を追加", addPreference: "比較軸を追加", addFact: "事実を追加", addUnknown: "未知を追加",
  saveBackground: "背景を保存", saveAndCompare: "確認して比較を開始",
  goalStatement: "目標", priority: "優先度", optionName: "候補名", optionDescription: "説明",
  cost: "コスト", timeDays: "時間（日）", risk: "リスク", benefit: "便益", source: "出所",
  hard: "ハード制約", soft: "比較の好み", constraintStatement: "制約の説明",
  checkAttribute: "属性", checkOperator: "演算", checkValue: "しきい値",
  dimension: "比較軸", weight: "重み", direction: "方向", maximize: "高いほど良い", minimize: "低いほど良い",
  factStatement: "事実", unknownQuestion: "何を確認する必要がありますか？", unknownImpact: "影響", blocking: "最終推薦を阻害します",
  userSource: "ユーザー", inferenceSource: "システムの推測", importedSource: "取り込んだ資料", modelSource: "モデルの提案", unknownSource: "出所不明",
  taskCancelling: "取り消し中。サーバーの確認を待っています", taskCompleted: "完了", cancelTask: "取り消す",
  retryBySending: "元の入力は下書きに残っています。確認して再送してください。",
  chatTask: "メッセージを整理しています", compareTask: "候補を比較しています", taskRestored: "未完了のサーバータスクを復元しています",
  pendingMessage: "サーバーの受け取り待ち", failedMessage: "サーバーで完了していません",
  relativeSupport: "相対的な支持度", evidence: "根拠と出所",
  addThirdOption: "候補に加えて再比較", thirdOptionAdded: "第三の選択肢を端末の下書きに追加しました。確認して再比較してください。",
  unknownsAffecting: "結論に影響し続ける未知", analysisSummary: "分析過程の要約",
  versions: "版と変更", noVersions: "サーバーから版の記録がまだ返っていません。",
  exportReport: "レポートを出力", createPlan: "行動計画を作成", copyPlan: "計画をコピー",
  copyUnavailable: "ブラウザがクリップボードに書き込めません。レポート出力を使ってください。", copied: "クリップボードにコピーしました。",
  noAnalysis: "表示できる分析要約がサーバーから返っていません。", confirmClear: "端末の情報を消去", confirmPlan: "計画を作成",
  newConversationTitle: "新しい対話", newConversationDescription: "このプロジェクト内に空の対話を作ります。他の対話の私的な内容は自動で混ざりません。",
  createConversation: "対話を作成", projectCreated: "プロジェクトを作成しました", conversationCreated: "新しい対話を作成しました",
  decisionCreated: "意思決定の背景を作成しました", statusConnected: "接続済み", statusConnecting: "接続中",
  automationEmpty: "このプロジェクトに自動化はありません。", pause: "一時停止", resume: "再開",
  materialTitle: "資料", materialStatus: "状態：{status}", automationAction: "現在の意思決定を再評価",
});

export const dictionaries = { "zh-CN": zhCN, "zh-TW": zhTW, en, ja };

Object.assign(zhCN, {
  automationManualTickOnly: "当前仅在手动请求服务器 tick 时检查，不是后台常驻计划；不会自动执行外部动作。未接通通知器时会记录为不可用，不表示已送达。",
  automationIntervalLabel: "定时间隔（秒，仅按时间触发使用）", automationIntervalHint: "默认3600秒；首次手动 tick 可立即触发，此后仅在间隔已到的手动 tick 检查。不是后台常驻。",
  automationSpecNotePlaceholder: "仅备注，不解析自然语言时间；按时间触发请填写上方秒数", automationInvalidInterval: "定时间隔必须是大于0的整数秒数。", automationInvalidTrigger: "请选择支持的自动化触发类型。", automationCreatedManualTick: "自动化已创建；仅在手动请求 tick 时检查，未启用后台常驻计划。",
});
Object.assign(zhTW, {
  automationManualTickOnly: "目前僅在手動請求伺服器 tick 時檢查，不是背景常駐排程；不會自動執行外部動作。未接通通知器時會記錄為不可用，不表示已送達。",
  automationIntervalLabel: "排程間隔（秒，僅按時間觸發使用）", automationIntervalHint: "預設3600秒；首次手動 tick 可立即觸發，此後僅在間隔已到的手動 tick 檢查。不是背景常駐。",
  automationSpecNotePlaceholder: "僅備註，不解析自然語言時間；按時間觸發請填寫上方秒數", automationInvalidInterval: "排程間隔必須是大於0的整數秒數。", automationInvalidTrigger: "請選擇支援的自動化觸發類型。", automationCreatedManualTick: "自動化已建立；僅在手動請求 tick 時檢查，未啟用背景常駐排程。",
});
Object.assign(en, {
  automationManualTickOnly: "Checks run only when you manually request a server tick, not as a persistent background schedule. External actions are never executed automatically. Without a notifier, notification is recorded as unavailable, not delivered.",
  automationIntervalLabel: "Schedule interval (seconds; time-based triggers only)", automationIntervalHint: "Default: 3600 seconds. The first manual tick may fire immediately; later manual ticks fire only when the interval is due. No persistent background schedule.",
  automationSpecNotePlaceholder: "Note only; natural-language times are not parsed. For time-based triggers, enter seconds above.", automationInvalidInterval: "The schedule interval must be a positive whole number of seconds.", automationInvalidTrigger: "Select a supported automation trigger.", automationCreatedManualTick: "Automation created. Checks require a manual tick; no persistent background schedule was enabled.",
});
Object.assign(ja, {
  automationManualTickOnly: "確認はサーバー tick を手動で要求したときだけ行われ、常駐バックグラウンドスケジュールではありません。外部操作は自動実行しません。通知器が未接続の場合は利用不可と記録し、配信済みとはしません。",
  automationIntervalLabel: "実行間隔（秒・時刻トリガーのみ）", automationIntervalHint: "既定は3600秒。最初の手動 tick はすぐに起動でき、その後は間隔が経過した手動 tick のみ起動します。バックグラウンド常駐ではありません。",
  automationSpecNotePlaceholder: "メモのみ。自然言語の時刻は解析しません。時刻トリガーには上の秒数を入力してください。", automationInvalidInterval: "実行間隔は0より大きい整数の秒数にしてください。", automationInvalidTrigger: "対応する自動化トリガーを選んでください。", automationCreatedManualTick: "自動化を作成しました。確認には手動 tick が必要で、常駐スケジュールは有効にしていません。",
});

// 2026-11-07 前端三处小缺口修复所需文案：移动端设置入口、项目内空会话下一步提示。
Object.assign(zhCN, {
  mobileSettings: "设置",
  emptyProjectHint: "项目已就绪。在下面输入框写下你的问题，或先补充资料、建立可核对的背景。",
});
Object.assign(zhTW, {
  mobileSettings: "設定",
  emptyProjectHint: "專案已就緒。在下方輸入框寫下你的問題，或先補充資料、建立可核對的背景。",
});
Object.assign(en, {
  mobileSettings: "Settings",
  emptyProjectHint: "Your project is ready. Write your question in the box below, or add material and build a checkable context first.",
});
Object.assign(ja, {
  mobileSettings: "設定",
  emptyProjectHint: "プロジェクトの準備ができました。下の入力欄に問いを書くか、先に資料を追加して確認できる背景を作成してください。",
});

// 2.0.0：本机账号 / 内测码 / 版权 / 免责 / 能力状态如实表述（2026-11-07）。
Object.assign(zhCN, {
  localAccount: "本机账号 · 内测", localAccountNote: "项目、对话与决策持久化保存在服务端，可反复查看、修改、分享；应用或浏览器数据被删除后，凭设备编号或内测码仍能恢复完整记录。",
  deviceId: "设备编号", accountId: "后端账号", inviteCode: "内测码（可选）", inviteCodePlaceholder: "输入内测码，绑定匿名账户",
  saveInviteCode: "保存内测码并绑定", inviteCodeSaved: "内测码已保存并绑定匿名账户；原本机账户数据仍保留在服务端。",
  accountStatusNote: "数据保存在服务端，不会用完即删。",
  recoverAccount: "恢复账号", recoverAccountButton: "恢复完整记录",
  recoverPlaceholder: "粘贴设备编号或内测码", recoverNeedKey: "请输入设备编号或内测码。",
  recoverSuccess: "账号已恢复，完整记录已重新载入。", recoverFailed: "恢复失败，请检查标识是否正确。",
  rebindSaved: "已绑定内测码对应的匿名账户。",
  recoverCreated: "未找到既有账号，已用该标识新建持久账号；请确认标识是否记错。",
  about: "关于", edition: "比赛 / 内测版", copyright: "© 2026 FromAlpha Studio. 保留所有权利。",
  disclaimer1: "本产品提供的决策分析与建议仅供参考，不构成投资、法律、医疗或其他专业意见，最终决定由你本人作出。",
  disclaimer2: "相对支持度是证据与权重下的相对比较，不是成功概率；不承诺零错误或精确预测。",
  disclaimer3: "比赛与内测版本不含验证码服务、付费、备案与用户协议；邮箱密码注册未做邮箱验证，本机账户与内测码仅用于数据持久化与恢复，请勿在对话中输入敏感个人信息或真实密钥；个人 API 密钥仅填写到独立 API 设置页的专用字段。",
  capConfiguredNotVerified: "已配置 · 当前未验证",
  capVerified: "最近请求成功",
  capUnavailable: "不可用",
  modelAuthFailed: "上次鉴权失败",
  modelLastChecked: "上次请求：",
  modelConnectionsHonesty: "各家上次真实请求结果不保证下一次可用。成功记录超过10分钟视为待验证；打开设置仅刷新记录，不额外调用模型。",
});
Object.assign(zhTW, {
  localAccount: "本機帳號 · 內測", localAccountNote: "專案、對話與決策持久化保存在服務端，可反覆檢視、修改、分享；應用或瀏覽器資料被刪除後，憑設備編號或內測碼仍能還原完整紀錄。",
  deviceId: "設備編號", accountId: "後端帳號", inviteCode: "內測碼（選填）", inviteCodePlaceholder: "輸入內測碼，綁定匿名帳戶",
  saveInviteCode: "儲存內測碼並綁定", inviteCodeSaved: "內測碼已儲存並綁定匿名帳戶；原本機帳戶資料仍保留在服務端。",
  accountStatusNote: "資料保存在服務端，不會用完即刪。",
  recoverAccount: "還原帳號", recoverAccountButton: "還原完整紀錄",
  recoverPlaceholder: "貼上設備編號或內測碼", recoverNeedKey: "請輸入設備編號或內測碼。",
  recoverSuccess: "帳號已還原，完整紀錄已重新載入。", recoverFailed: "還原失敗，請檢查識別碼是否正確。",
  rebindSaved: "已綁定內測碼對應的匿名帳戶。",
  recoverCreated: "未找到既有帳號，已用該識別碼新建持久帳號；請確認識別碼是否記錯。",
  about: "關於", edition: "比賽 / 內測版", copyright: "© 2026 FromAlpha Studio. 保留所有權利。",
  disclaimer1: "本產品提供的決策分析與建議僅供參考，不構成投資、法律、醫療或其他專業意見，最終決定由你本人作出。",
  disclaimer2: "相對支持度是證據與權重下的相對比較，不是成功機率；不承諾零錯誤或精確預測。",
  disclaimer3: "比賽與內測版本不含驗證碼服務、付費、備案與使用者協議；電子郵件密碼註冊未做信箱驗證，本機帳戶與內測碼僅用於資料持久化與還原，請勿在對話中輸入敏感個人資訊或真實金鑰；個人 API 金鑰僅填入獨立 API 設定頁的專用欄位。",
  capConfiguredNotVerified: "已設定 · 目前未驗證",
  capVerified: "最近請求成功",
  capUnavailable: "不可用",
  modelAuthFailed: "上次驗證失敗",
  modelLastChecked: "上次請求：",
  modelConnectionsHonesty: "各家上次真實結果不保證下次可用。成功紀錄超過10分鐘視為待驗證；開啟設定僅更新紀錄，不額外呼叫模型。",
});
Object.assign(en, {
  localAccount: "Local account · Beta", localAccountNote: "Projects, conversations and decisions are persisted on the server. You can revisit, edit and share them; if the app or browser data is removed, the same device ID or beta code restores the full record.",
  deviceId: "Device ID", accountId: "Server account", inviteCode: "Beta code (optional)", inviteCodePlaceholder: "Enter a beta code to bind an anonymous account",
  saveInviteCode: "Save and bind beta code", inviteCodeSaved: "Beta code saved and bound to an anonymous account; the original local account data stays on the server.",
  accountStatusNote: "Data is stored on the server and is not deleted after use.",
  recoverAccount: "Recover account", recoverAccountButton: "Restore full record",
  recoverPlaceholder: "Paste device ID or beta code", recoverNeedKey: "Enter a device ID or beta code.",
  recoverSuccess: "Account recovered; the full record has been reloaded.", recoverFailed: "Recovery failed. Check the identifier.",
  rebindSaved: "Bound to the anonymous account for this beta code.",
  recoverCreated: "No existing account found; a new persistent account was created for this identifier. Check that you used the right one.",
  about: "About", edition: "Competition / Beta", copyright: "© 2026 FromAlpha Studio. All rights reserved.",
  disclaimer1: "Decision analysis and suggestions are for reference only and are not investment, legal, medical, or other professional advice. You make the final decision.",
  disclaimer2: "Relative support is a comparison under current evidence and weights, not a probability of success; zero errors and precise prediction are not promised.",
  disclaimer3: "This competition/beta build has no verification service, payments, filing, or terms of service. Email signup is not email-verified; local accounts and beta codes only persist and recover data. Do not enter sensitive personal data or API keys in conversations. Personal API keys belong only in the dedicated field on the separate API settings page.",
  capConfiguredNotVerified: "Configured · not currently verified",
  capVerified: "Recent request succeeded",
  capUnavailable: "Unavailable",
  modelAuthFailed: "Last authentication failed",
  modelLastChecked: "Last request:",
  modelConnectionsHonesty: "Shows the last real request, not guaranteed availability. Success expires after 10 minutes. Opening settings refreshes records only, without model calls.",
});
Object.assign(ja, {
  localAccount: "ローカルアカウント · ベータ", localAccountNote: "プロジェクト・会話・決定はサーバーに永続保存され、繰り返し閲覧・編集・共有できます。アプリやブラウザデータを削除しても、同じデバイスIDまたはベータコードで全記録を復元できます。",
  deviceId: "デバイスID", accountId: "サーバーアカウント", inviteCode: "ベータコード（任意）", inviteCodePlaceholder: "ベータコードを入力（匿名アカウントに紐付け）",
  saveInviteCode: "保存して紐付け", inviteCodeSaved: "ベータコードを保存し匿名アカウントに紐付けました。元のローカルアカウントのデータはサーバーに残ります。",
  accountStatusNote: "データはサーバーに保存され、使用後に削除されることはありません。",
  recoverAccount: "アカウント復元", recoverAccountButton: "全記録を復元",
  recoverPlaceholder: "デバイスIDまたはベータコードを貼付", recoverNeedKey: "デバイスIDまたはベータコードを入力してください。",
  recoverSuccess: "アカウントを復元し、全記録を再読み込みしました。", recoverFailed: "復元に失敗しました。識別子を確認してください。",
  rebindSaved: "ベータコードに対応する匿名アカウントに紐付けました。",
  recoverCreated: "既存アカウントが見つからなかったため、この識別子で新しい永続アカウントを作成しました。識別子を確認してください。",
  about: "本製品について", edition: "大会 / ベータ版", copyright: "© 2026 FromAlpha Studio. All rights reserved.",
  disclaimer1: "本製品の意思決定分析と提案は参考用であり、投資・法律・医療などの専門的助言ではありません。最終決定はご自身で行ってください。",
  disclaimer2: "相対支持度は現在の証拠と重みによる相対比較であり、成功確率ではありません。誤りゼロや正確な予測を保証しません。",
  disclaimer3: "大会・ベータ版には認証コードサービス、課金、届出、利用規約はありません。メール登録はメール認証を行いません。ローカルアカウントとベータコードはデータの永続化と復元のみに使用します。機微な個人情報や API キーを会話に入力しないでください。個人 API キーは独立した API 設定ページの専用欄にのみ入力してください。",
  capConfiguredNotVerified: "設定済み · 現在未検証",
  capVerified: "直近のリクエスト成功",
  capUnavailable: "利用不可",
  modelAuthFailed: "前回の認証失敗",
  modelLastChecked: "前回のリクエスト：",
  modelConnectionsHonesty: "前回の実際の結果であり、次回の利用を保証しません。成功記録は10分で失効します。設定を開いてもモデル呼び出しは行いません。",
});

// 2.0.0（2026-11-08）：三种登录方式 —— 本机校验码 / 邮箱密码 / 内测码（游客）。
Object.assign(zhCN, {
  accountSection: "账号与数据", tabLocal: "本机登录", tabEmail: "邮箱登录", tabGuest: "内测码",
  accountSectionNote: "三种登录方式共用同一套服务端存储：项目、对话、决策与复盘都会持久化落库，可反复查看、修改、分享；应用删除后凭对应账号仍能看回完整记录。",
  copyDeviceCode: "复制校验码", deviceCodeCopied: "本机校验码已复制。",
  localLoginButton: "用本机校验码登录",
  localLoginHint: "本机账户只在首次登录的这台设备有效。换设备或清除浏览器数据后，即使记得校验码也无法登录——请改用邮箱或内测码跨设备查看记录。",
  emailLabel: "邮箱", emailPlaceholder: "you@example.com", passwordLabel: "密码", passwordPlaceholder: "至少 8 位",
  emailRegister: "注册并登录", emailLoginButton: "已有账号，登录",
  emailLoginHint: "尚未购买验证码服务：填写邮箱与至少 8 位密码即可直接注册，之后用同一组邮箱密码登录。",
  guestLoginButton: "内测码登录（游客）",
  guestLoginHint: "内测码随机生成、上限 20 个，单独保存在数据库；以游客身份进入，不与邮箱或本机账户混用。",
  accountModeLabel: "登录方式", logoutAccount: "退出登录",
  logoutDone: "已退出，当前为匿名工作区；服务端记录未被删除。",
  recoverSummary: "已有记录？用标识恢复",
  loginSuccess: "已登录", registerSuccess: "账号已创建并登录", loginFailed: "登录未完成",
  registerConflict: "该邮箱已注册，请直接登录",
  deviceMismatch: "本机账户只能在首次登录的设备上使用；换设备请用邮箱或内测码。",
  enterEmailPassword: "请输入邮箱和密码。", guestLoginSuccess: "已用内测码以游客身份登录",
  modeLocal: "本机账户", modeEmail: "邮箱账户", modeGuest: "内测码（游客）", modeAnonymous: "匿名（未登录）",
});
Object.assign(zhTW, {
  accountSection: "帳號與資料", tabLocal: "本機登入", tabEmail: "電子郵件登入", tabGuest: "內測碼",
  accountSectionNote: "三種登入方式共用同一套服務端儲存：專案、對話、決策與復盤都會持久化落庫，可反覆檢視、修改、分享；應用刪除後憑對應帳號仍能看回完整紀錄。",
  copyDeviceCode: "複製校驗碼", deviceCodeCopied: "本機校驗碼已複製。",
  localLoginButton: "用本機校驗碼登入",
  localLoginHint: "本機帳戶只在首次登入的這台裝置有效。換裝置或清除瀏覽器資料後，即使記得校驗碼也無法登入——請改用電子郵件或內測碼跨裝置查看紀錄。",
  emailLabel: "電子郵件", emailPlaceholder: "you@example.com", passwordLabel: "密碼", passwordPlaceholder: "至少 8 位",
  emailRegister: "註冊並登入", emailLoginButton: "已有帳號，登入",
  emailLoginHint: "尚未購買驗證碼服務：填寫電子郵件與至少 8 位密碼即可直接註冊，之後用同一組帳密登入。",
  guestLoginButton: "內測碼登入（訪客）",
  guestLoginHint: "內測碼隨機產生、上限 20 個，單獨保存在資料庫；以訪客身分進入，不與電子郵件或本機帳戶混用。",
  accountModeLabel: "登入方式", logoutAccount: "登出",
  logoutDone: "已登出，目前為匿名工作區；服務端紀錄未被刪除。",
  recoverSummary: "已有紀錄？用識別碼還原",
  loginSuccess: "已登入", registerSuccess: "帳號已建立並登入", loginFailed: "登入未完成",
  registerConflict: "此電子郵件已註冊，請直接登入",
  deviceMismatch: "本機帳戶只能在首次登入的裝置上使用；換裝置請用電子郵件或內測碼。",
  enterEmailPassword: "請輸入電子郵件與密碼。", guestLoginSuccess: "已用內測碼以訪客身分登入",
  modeLocal: "本機帳戶", modeEmail: "電子郵件帳戶", modeGuest: "內測碼（訪客）", modeAnonymous: "匿名（未登入）",
});
Object.assign(en, {
  accountSection: "Account & data", tabLocal: "This device", tabEmail: "Email", tabGuest: "Beta code",
  accountSectionNote: "All three sign-in modes share the same server storage. Projects, conversations, decisions and reviews are persisted and can be revisited, edited and shared; after the app is deleted the same account still sees the full record.",
  copyDeviceCode: "Copy code", deviceCodeCopied: "Device check code copied.",
  localLoginButton: "Sign in with this device code",
  localLoginHint: "A local account only works on the device where it was first registered. On another device, or after clearing browser data, the code alone cannot sign in — use email or a beta code instead.",
  emailLabel: "Email", emailPlaceholder: "you@example.com", passwordLabel: "Password", passwordPlaceholder: "At least 8 characters",
  emailRegister: "Register and sign in", emailLoginButton: "I already have an account",
  emailLoginHint: "No verification service is purchased yet: an email plus a password of at least 8 characters registers immediately; afterwards the same credentials sign in.",
  guestLoginButton: "Sign in with beta code (guest)",
  guestLoginHint: "Beta codes are randomly generated, capped at 20 and stored separately. They sign in as a guest and are never mixed with email or local accounts.",
  accountModeLabel: "Sign-in mode", logoutAccount: "Sign out",
  logoutDone: "Signed out; you are now in an anonymous workspace. Nothing was deleted on the server.",
  recoverSummary: "Already have records? Restore with an identifier",
  loginSuccess: "Signed in", registerSuccess: "Account created and signed in", loginFailed: "Sign-in did not complete",
  registerConflict: "This email is already registered; sign in instead",
  deviceMismatch: "A local account only works on its first device. Use email or a beta code on a different device.",
  enterEmailPassword: "Enter both email and password.", guestLoginSuccess: "Signed in as a guest with a beta code",
  modeLocal: "Local account", modeEmail: "Email account", modeGuest: "Beta code (guest)", modeAnonymous: "Anonymous (not signed in)",
});
Object.assign(ja, {
  accountSection: "アカウントとデータ", tabLocal: "この端末", tabEmail: "メール", tabGuest: "ベータコード",
  accountSectionNote: "3 つのログイン方法は同じサーバー保存を共有します。プロジェクト・会話・決定・振り返りは永続保存され、繰り返し閲覧・編集・共有できます。アプリを削除しても同じアカウントで全記録を確認できます。",
  copyDeviceCode: "コードをコピー", deviceCodeCopied: "端末の確認コードをコピーしました。",
  localLoginButton: "この端末コードでログイン",
  localLoginHint: "ローカルアカウントは最初に登録した端末でのみ有効です。別の端末やブラウザデータ消去後は、コードを覚えていてもログインできません。メールまたはベータコードを使ってください。",
  emailLabel: "メール", emailPlaceholder: "you@example.com", passwordLabel: "パスワード", passwordPlaceholder: "8 文字以上",
  emailRegister: "登録してログイン", emailLoginButton: "アカウントをお持ちの方",
  emailLoginHint: "認証コードサービスは未導入です。メールと 8 文字以上のパスワードですぐ登録でき、以後は同じ認証情報でログインします。",
  guestLoginButton: "ベータコードでログイン（ゲスト）",
  guestLoginHint: "ベータコードはランダム生成・上限 20 個で、データベースに別枠で保存します。ゲストとしてログインし、メールやローカルアカウントとは混在しません。",
  accountModeLabel: "ログイン方法", logoutAccount: "ログアウト",
  logoutDone: "ログアウトしました。現在は匿名ワークスペースで、サーバーの記録は削除されていません。",
  recoverSummary: "既存の記録がありますか？識別子で復元",
  loginSuccess: "ログイン済み", registerSuccess: "アカウントを作成してログインしました", loginFailed: "ログイン未完了",
  registerConflict: "このメールは登録済みです。ログインしてください",
  deviceMismatch: "ローカルアカウントは最初の端末でのみ使えます。別の端末ではメールまたはベータコードを使ってください。",
  enterEmailPassword: "メールとパスワードを入力してください。", guestLoginSuccess: "ベータコードでゲストとしてログインしました",
  modeLocal: "ローカルアカウント", modeEmail: "メールアカウント", modeGuest: "ベータコード（ゲスト）", modeAnonymous: "匿名（未ログイン）",
});

export function t(locale, key, values = {}) {
  const dictionary = dictionaries[locale] || dictionaries["zh-CN"];
  let output = dictionary[key] ?? zhCN[key] ?? key;
  for (const [name, value] of Object.entries(values)) {
    output = output.replaceAll(`{${name}}`, String(value));
  }
  return output;
}

export function applyTranslations(locale, root = document) {
  document.documentElement.lang = locale;
  document.title = t(locale, "appTitle");
  const metaDescription = root.querySelector('meta[name="description"]');
  if (metaDescription) metaDescription.content = t(locale, "appDescription");
  root.querySelectorAll("[data-i18n]").forEach((element) => {
    element.textContent = t(locale, element.dataset.i18n);
  });
  root.querySelectorAll("[data-i18n-placeholder]").forEach((element) => {
    element.placeholder = t(locale, element.dataset.i18nPlaceholder);
  });
}

// 背景保存后旧结论失效的提示（2026-11-08 修正单）
Object.assign(zhCN, {
  staleResult: "背景已更新到 v{to}，v{from} 的结论已失效，请重新比较后再采信。",
  recompareNow: "重新比较",
});
Object.assign(zhTW, {
  staleResult: "背景已更新至 v{to}，v{from} 的結論已失效，請重新比較後再採用。",
  recompareNow: "重新比較",
});
Object.assign(en, {
  staleResult: "The background was updated to v{to}; the result from v{from} is no longer valid. Re-compare before relying on it.",
  recompareNow: "Re-compare",
});
Object.assign(ja, {
  staleResult: "背景が v{to} に更新されました。v{from} の結論は無効です。再比較してください。",
  recompareNow: "再比較",
});

// 关键确认/失败/动态结果/免责声明的四语言补齐（2026-11-08 修正单）
// 目标：这些文案不再静默回退简中；字段标签等低风险键仍可回退。
Object.assign(zhTW, {
  confirmUnderstanding: "我確認以上是目前理解；事實、偏好、推測與未知已分別核對。",
  confirmationNote: "確認後才會請求伺服器開始比較。你之後仍可修改條件並重新比較。",
  compareModeQuick: "快速比較", compareModeDeep: "深入複核", compareMode: "比較方式",
  backgroundSaved: "背景已儲存", unsavedBackground: "本機有未儲存調整", savedBackground: "已同步",
  backgroundSaveFailed: "背景未儲存，調整仍留在本機。",
  actionFailed: "操作未完成：{message}", serverUnavailable: "無法連線伺服器",
  authFailed: "匿名憑據無法重新整理，請重新連線。", statusOffline: "伺服器暫時無法使用",
  recommendation: "目前建議", noRecommendation: "暫不下結論",
  supportMeaning: "僅表示目前證據、約束與權重下的相對比較，不是現實成功機率。",
  eliminated: "不滿足約束", risks: "風險與前提", reasons: "為什麼這樣看",
  thirdOption: "第三選擇", noThirdOption: "伺服器沒有形成合格的第三選擇。",
  taskQueued: "已排隊，等待伺服器處理", taskRunning: "伺服器正在處理",
  taskFailed: "處理失敗", taskCancelled: "伺服器確認已取消", taskStage: "目前階段：{stage}",
  review: "復盤", reviewPlaceholder: "記錄實際發生了什麼；這不會把預測當成事實。",
  saveReview: "儲存復盤", reviewSaved: "復盤已儲存為實際回饋。",
  planGenerated: "行動計畫已由伺服器產生；這不等於任何外部動作已完成。",
  planUnavailable: "尚未產生計畫。外部執行目前未接通；可以先生成並複製行動計畫。",
  materialDelete: "撤回資料", materialDeleted: "資料已撤回。",
  automationCreated: "自動化已建立；需要伺服器執行才能依觸發條件檢查。",
  automationTicked: "已請求一次伺服器 tick；這不表示已長期執行。",
  automationPaused: "自動化已暫停。", automationResumed: "自動化已恢復。",
  statusNeedsServer: "需要伺服器執行", statusActive: "已啟用", statusPaused: "已暫停",
  profileEmpty: "目前專案沒有已儲存的畫像項目。", profileAdded: "畫像項目已儲存。",
  profileDeleted: "畫像項目已刪除。",
  deleteProjectTitle: "刪除此專案？",
  deleteProjectDescription: "將請求刪除目前專案及其伺服器關聯記錄。此操作只影響你目前匿名憑據能存取的資源，且無法由前端復原。",
  confirmDelete: "刪除專案",
  clearLocalTitle: "清除本機復原資訊？",
  clearLocalDescription: "將刪除此瀏覽器儲存的匿名憑據、草稿和未完成任務編號。不會請求刪除伺服器專案。",
  planTitle: "產生行動計畫？",
  planDescription: "會請求伺服器依目前決策結果產生計畫。產生計畫不代表執行、提交或外部動作已完成。",
  speechUnavailable: "原生語音未接通，請使用文字輸入或上傳音訊檔案。",
  voiceUnavailableDetail: "GLM、GeoIP 與語音服務未設定；此頁面不會用麥克風圖示假裝完成轉寫。",
  noCapabilities: "伺服器未傳回能力詳情。", languageChanged: "介面語言已切換。",
  needsDecisionForAutomation: "請先建立目前專案的決策背景後再設定重新評估。",
  noProjects: "還沒有專案", noProjectSelected: "先建立或開啟一個專案，再開始對話。",
  noDecision: "對話可以先幫你釐清事情。準備好後，再建立一份可核對的背景。",
  noResult: "確認背景並開始比較後，結構化結果會在這裡出現。不會先填入示例結論。",
  versionCurrent: "目前 v{version}", versionChange: "變化", noVersionChange: "伺服器沒有提供可比較的欄位變化。",
});
Object.assign(en, {
  confirmUnderstanding: "I confirm this is the current understanding; facts, preferences, inferences and unknowns have each been checked.",
  confirmationNote: "The server starts comparing only after you confirm. You can still change conditions and compare again later.",
  compareModeQuick: "Quick compare", compareModeDeep: "Deep review", compareMode: "Compare mode",
  backgroundSaved: "Background saved", unsavedBackground: "Unsaved changes on this device", savedBackground: "Synced",
  backgroundSaveFailed: "Background was not saved; your changes stay on this device.",
  actionFailed: "Action incomplete: {message}", serverUnavailable: "Cannot reach the server",
  authFailed: "Anonymous credentials could not be refreshed. Please reconnect.", statusOffline: "Server temporarily unavailable",
  recommendation: "Current recommendation", noRecommendation: "No conclusion yet",
  supportMeaning: "Relative comparison under current evidence, constraints and weights only — not a real-world probability of success.",
  eliminated: "Fails a constraint", risks: "Risks and assumptions", reasons: "Why this view",
  thirdOption: "Third option", noThirdOption: "The server did not produce a qualified third option.",
  taskQueued: "Queued for the server", taskRunning: "The server is processing",
  taskFailed: "Processing failed", taskCancelled: "Cancellation confirmed by the server", taskStage: "Current stage: {stage}",
  review: "Review", reviewPlaceholder: "Record what actually happened; this does not turn predictions into facts.",
  saveReview: "Save review", reviewSaved: "Review saved as actual feedback.",
  planGenerated: "The action plan was generated by the server; no external action has been taken.",
  planUnavailable: "No plan yet. External execution is not connected; you can generate and copy an action plan first.",
  materialDelete: "Withdraw material", materialDeleted: "Material withdrawn.",
  automationCreated: "Automation created; it is checked only while the server is running.",
  automationTicked: "One server tick requested; this does not mean it runs continuously.",
  automationPaused: "Automation paused.", automationResumed: "Automation resumed.",
  statusNeedsServer: "Server required", statusActive: "Active", statusPaused: "Paused",
  profileEmpty: "No saved profile items in this project.", profileAdded: "Profile item saved.",
  profileDeleted: "Profile item deleted.",
  deleteProjectTitle: "Delete this project?",
  deleteProjectDescription: "This requests deletion of the project and its server-side records. It only affects resources your current anonymous credential can access and cannot be undone from the browser.",
  confirmDelete: "Delete project",
  clearLocalTitle: "Clear local recovery data?",
  clearLocalDescription: "This deletes the anonymous credential, drafts and pending task IDs stored in this browser. It does not delete server-side projects.",
  planTitle: "Generate an action plan?",
  planDescription: "The server will generate a plan from the current decision result. Generating a plan does not mean execution, submission or external actions are complete.",
  speechUnavailable: "Native voice is not connected; use text input or upload an audio file.",
  voiceUnavailableDetail: "GLM, GeoIP and speech services are not configured; this page will not pretend transcription works via a microphone icon.",
  noCapabilities: "The server returned no capability details.", languageChanged: "Interface language changed.",
  needsDecisionForAutomation: "Create a decision in this project before configuring re-evaluation.",
  noProjects: "No projects yet", noProjectSelected: "Create or open a project before starting a conversation.",
  noDecision: "The conversation can help you clarify things first. When ready, create a reviewable background.",
  noResult: "Structured results appear here after you confirm the background and start comparing. No sample conclusion is filled in beforehand.",
  versionCurrent: "Current v{version}", versionChange: "Changes", noVersionChange: "The server provided no comparable field changes.",
});
Object.assign(ja, {
  confirmUnderstanding: "上記が現在の理解です。事実・選好・推測・不明点をそれぞれ確認しました。",
  confirmationNote: "確認後にのみサーバーへ比較を依頼します。後から条件を変更して再比較できます。",
  compareModeQuick: "クイック比較", compareModeDeep: "詳細レビュー", compareMode: "比較方法",
  backgroundSaved: "背景を保存しました", unsavedBackground: "端末に未保存の変更があります", savedBackground: "同期済み",
  backgroundSaveFailed: "背景は保存されませんでした。変更は端末に残ります。",
  actionFailed: "操作が完了しませんでした：{message}", serverUnavailable: "サーバーに接続できません",
  authFailed: "匿名認証情報を更新できません。再接続してください。", statusOffline: "サーバーは一時的に利用できません",
  recommendation: "現在の提案", noRecommendation: "結論は保留",
  supportMeaning: "現在の根拠・制約・重みでの相対比較にすぎず、現実の成功確率ではありません。",
  eliminated: "制約を満たしません", risks: "リスクと前提", reasons: "この判断の理由",
  thirdOption: "第三の選択肢", noThirdOption: "サーバーは妥当な第三の選択肢を生成しませんでした。",
  taskQueued: "待機中（サーバー処理待ち）", taskRunning: "サーバーが処理中です",
  taskFailed: "処理に失敗しました", taskCancelled: "サーバーがキャンセルを確認しました", taskStage: "現在の段階：{stage}",
  review: "振り返り", reviewPlaceholder: "実際に起きたことを記録します。予測を事実として扱うものではありません。",
  saveReview: "振り返りを保存", reviewSaved: "振り返りを実際のフィードバックとして保存しました。",
  planGenerated: "行動計画はサーバーが生成しました。外部での実行完了を意味しません。",
  planUnavailable: "計画はまだありません。外部実行は未接続です。まず計画を生成してコピーできます。",
  materialDelete: "資料を撤回", materialDeleted: "資料を撤回しました。",
  automationCreated: "自動化を作成しました。サーバー稼働中のみトリガーを確認します。",
  automationTicked: "サーバーに 1 回 tick を依頼しました。常時稼働を意味しません。",
  automationPaused: "自動化を一時停止しました。", automationResumed: "自動化を再開しました。",
  statusNeedsServer: "サーバー稼働が必要", statusActive: "有効", statusPaused: "一時停止",
  profileEmpty: "このプロジェクトに保存済みのプロファイル項目はありません。", profileAdded: "プロファイル項目を保存しました。",
  profileDeleted: "プロファイル項目を削除しました。",
  deleteProjectTitle: "このプロジェクトを削除しますか？",
  deleteProjectDescription: "このプロジェクトとサーバー側の関連記録の削除を依頼します。現在の匿名認証情報でアクセスできる範囲のみが対象で、ブラウザからは復元できません。",
  confirmDelete: "プロジェクトを削除",
  clearLocalTitle: "端末の復元情報を消去しますか？",
  clearLocalDescription: "このブラウザに保存された匿名認証情報・下書き・未完了タスク ID を削除します。サーバー側のプロジェクトは削除しません。",
  planTitle: "行動計画を生成しますか？",
  planDescription: "現在の意思決定結果からサーバーが計画を生成します。生成は実行・提出・外部動作の完了を意味しません。",
  speechUnavailable: "ネイティブ音声は未接続です。テキスト入力か音声ファイルのアップロードをご利用ください。",
  voiceUnavailableDetail: "GLM・GeoIP・音声サービスは未設定です。マイクアイコンで文字起こしを装うことはしません。",
  noCapabilities: "サーバーから機能の詳細が返されませんでした。", languageChanged: "表示言語を切り替えました。",
  needsDecisionForAutomation: "このプロジェクトで意思決定を作成してから再評価を設定してください。",
  noProjects: "プロジェクトはまだありません", noProjectSelected: "プロジェクトを作成または開いてから会話を始めてください。",
  noDecision: "会話でまず整理できます。準備ができたら確認可能な背景を作成してください。",
  noResult: "背景を確認して比較を開始すると、構造化された結果がここに表示されます。サンプルの結論は事前に入りません。",
  versionCurrent: "現在 v{version}", versionChange: "変更", noVersionChange: "比較可能な項目の変更は提供されていません。",
});

// SEO metadata stays localized while keeping every title and description within the panel limits.
Object.assign(zhCN, {
  appTitle: "Senta AI by FromAlpha · 辅助决策人工智能",
  customApiSettings: "自定义 API 设置 ↗",
  customApiSettingsNote: "在独立窗口配置个人 API；启用后替代主界面与 beta 的 DS / Kimi 调用，失败时不会静默回退到平台 API。",
  appDescription: "Senta 是一个面向个人与团队的结构化决策工作区，帮助你拆分事实、偏好、约束和未知信息，整理资料与决策背景，比较多个方案并保留判断依据，识别仍需核对的风险与问题，让复杂选择更清晰、可核对，也更容易推进到下一步行动。",
});
Object.assign(zhTW, {
  appTitle: "Senta AI by FromAlpha · 輔助決策人工智慧",
  customApiSettings: "自訂 API 設定 ↗",
  customApiSettingsNote: "在獨立視窗設定個人 API；啟用後取代主介面與 beta 的 DS / Kimi 呼叫，失敗時不會靜默回退到平台 API。",
  appDescription: "Senta 是一個面向個人與團隊的結構化決策工作區，幫助你拆分事實、偏好、約束和未知資訊，整理資料與決策背景，比較多個方案並保留判斷依據，識別仍需核對的風險與問題，讓複雜選擇更清晰、可核對，也更容易推進到下一步行動。",
});
Object.assign(en, {
  appTitle: "Senta AI by FromAlpha · Decision-Support AI",
  customApiSettings: "Custom API settings ↗",
  customApiSettingsNote: "Configure your personal API in a separate window. When enabled it replaces DS / Kimi calls in main and beta; failures never silently fall back to the platform API.",
  appDescription: "Senta is a structured decision workspace for separating facts, preferences, constraints, and unknowns, comparing options, and choosing a clear next step.",
});
Object.assign(ja, {
  appTitle: "Senta AI by FromAlpha · 意思決定支援AI",
  customApiSettings: "カスタム API 設定 ↗",
  customApiSettingsNote: "別ウィンドウで個人 API を設定します。有効にするとメインと beta の DS / Kimi 呼び出しを置き換え、失敗してもプラットフォーム API に自動で切り替わりません。",
  appDescription: "Sentaは、事実・好み・制約・未知の情報を整理し、選択肢を比較して、複雑な判断を確認できる次の行動へつなげる意思決定ワークスペースです。",
});
