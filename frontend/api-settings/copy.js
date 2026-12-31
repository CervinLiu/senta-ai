const zhCN = {
  language: "语言", title: "自定义 API 设置", intro: "使用你自己的模型连接。设置属于当前账号，无需创建或打开项目。",
  behaviorTitle: "先了解调用方式", behavior: "启用后，自定义 API 会替代主界面和 beta 中的 DS / Kimi 调用；自定义调用失败时会报错，不会静默使用我们的 API。关闭后才恢复默认连接。",
  compatibility: "支持 OpenAI-compatible Chat Completions 及 DeepSeek / Kimi 的兼容协议差异，不代表支持所有供应商、所有模型或供应商原生专用接口。请按供应商文档填写公开 HTTPS 基础地址与模型 ID。",
  budget: "读取、保存与删除仅管理配置，不会自动测试模型，也不会发起模型计费请求。后续分析费用由你的供应商收取。",
  accountTitle: "当前账号", checking: "正在读取账号…", signInHint: "若未登录，请在主界面「偏好与数据 → 账号与数据」使用现有的本机、邮箱或内测码登录。完成后回到此页，点击「重新读取账号与配置」。此页不另外创建账号。",
  signIn: "打开主界面登录 ↗", reload: "重新读取账号与配置", connectionTitle: "连接配置", baseUrl: "公开 HTTPS 基础地址",
  baseUrlHint: "只填基础地址（通常以 /v1 结尾），不要填 /chat/completions；禁止本机、内网、URL 用户名/密码、查询参数或片段。仅支持 HTTPS/443；服务器还会检查地址解析与重定向。",
  model: "模型 ID", profile: "兼容协议", profileHint: "协议选项控制请求参数差异，并不自动选择供应商、地址或模型；请与实际接口匹配。",
  apiKey: "个人 API 密钥", keyHint: "首次配置请填写密钥；已有密钥时留空保留原密钥；更换基础地址必须重新填写密钥。密钥仅随保存请求发送到服务端，不写入本机存储、日志或链接，不会读取回填；保存后输入框清空。请只在本页专用字段填写密钥，不要粘贴到对话。",
  enabled: "启用个人 API（替代主界面 / beta 的 DS 与 Kimi）", save: "保存配置", delete: "删除个人密钥与配置", back: "打开主工作区 ↗",
  deleteTitle: "删除个人密钥与配置？", deleteDescription: "将从当前账号删除个人 API 密钥与连接配置并停用自定义 API。之后的新调用将使用默认 DS / Kimi 连接。不会删除账号、项目或对话；此操作无法在本页撤销。", cancel: "取消", confirmDelete: "确认删除",
  noAccount: "未登录账号。请先在主界面登录，再重新读取。", account: "{mode} · {id}", local: "本机账户", email: "邮箱账户", guest: "内测码游客账户",
  keySet: "服务端已保存密钥：••••••••（不读取真实密钥）", keyMissing: "服务端未保存密钥", active: "已启用", inactive: "未启用", configured: "已配置 · 未测试模型", unconfigured: "尚未配置",
  summary: "服务端配置：{state} · {configured} · {profile}", loaded: "已读取配置；没有调用模型。", saved: "保存成功。{key} · {state}；输入框已清空，未测试模型。", removed: "个人密钥与配置已删除，自定义 API 已停用。", busy: "正在处理配置…",
  invalid_base_url: "请填写公开 HTTPS 基础地址，不含凭据、查询、片段或 /chat/completions；本机与内网地址不可用。", invalid_model: "请填写有效模型 ID。", invalid_key: "密钥格式不正确：不可含换行或控制字符，最长 4096 字符。", invalid_profile: "请选择支持的兼容协议。", missing_key: "首次保存需要填写个人 API 密钥。", network_error: "无法连接服务端，请检查网络后重试。", invalid_response: "服务端返回了无法读取的配置，请稍后重试。", auth_retry_required: "登录已刷新，原保存或删除未自动重试。请重新读取已保存配置，核对后再操作。", auth_lost: "登录已失效，请在主界面重新登录。", failed: "操作未完成：{message}",
};
const zhTW = {
  language: "語言", title: "自訂 API 設定", intro: "使用你自己的模型連線。設定屬於目前帳號，無需建立或開啟專案。",
  behaviorTitle: "先了解呼叫方式", behavior: "啟用後，自訂 API 會取代主介面和 beta 的 DS / Kimi 呼叫；失敗時會報錯，不會靜默使用我們的 API。關閉後才恢復預設連線。",
  compatibility: "支援 OpenAI-compatible Chat Completions 及 DeepSeek / Kimi 的相容協定差異，不代表支援所有供應商、模型或原生專用介面。請依供應商文件填寫公開 HTTPS 基礎網址與模型 ID。",
  budget: "讀取、儲存與刪除僅管理設定，不會自動測試模型或產生模型計費請求。之後的分析費用由你的供應商收取。",
  accountTitle: "目前帳號", checking: "正在讀取帳號…", signInHint: "若未登入，請在主介面「偏好與資料 → 帳號與資料」使用既有的本機、電子郵件或內測碼登入。完成後回到此頁，點選「重新讀取帳號與設定」。此頁不另行建立帳號。",
  signIn: "開啟主介面登入 ↗", reload: "重新讀取帳號與設定", connectionTitle: "連線設定", baseUrl: "公開 HTTPS 基礎網址",
  baseUrlHint: "只填基礎網址（通常以 /v1 結尾），不要填 /chat/completions；禁止本機、內網、網址帳密、查詢參數或片段。僅支援 HTTPS/443；伺服器也會檢查網址解析與重新導向。",
  model: "模型 ID", profile: "相容協定", profileHint: "協定選項控制請求參數差異，並不自動選擇供應商、網址或模型；請與實際介面配合。",
  apiKey: "個人 API 金鑰", keyHint: "首次設定請填金鑰；已有金鑰時留空保留原金鑰；更換基礎網址需重新填寫金鑰。金鑰只隨儲存請求送至伺服器，不寫入本機儲存、日誌或連結，不會讀取回填；儲存後輸入欄清空。只在本頁專用欄位填寫金鑰，不要貼到對話。",
  enabled: "啟用個人 API（取代主介面 / beta 的 DS 與 Kimi）", save: "儲存設定", delete: "刪除個人金鑰與設定", back: "開啟主工作區 ↗",
  deleteTitle: "刪除個人金鑰與設定？", deleteDescription: "將從目前帳號刪除個人 API 金鑰與連線設定並停用自訂 API。之後的新呼叫使用預設 DS / Kimi 連線。不會刪除帳號、專案或對話；此操作無法在本頁復原。", cancel: "取消", confirmDelete: "確認刪除",
  noAccount: "尚未登入帳號。請先在主介面登入，再重新讀取。", account: "{mode} · {id}", local: "本機帳戶", email: "電子郵件帳戶", guest: "內測碼訪客帳戶",
  keySet: "伺服器已儲存金鑰：••••••••（不讀取真實金鑰）", keyMissing: "伺服器尚未儲存金鑰", active: "已啟用", inactive: "未啟用", configured: "已設定 · 未測試模型", unconfigured: "尚未設定",
  summary: "伺服器設定：{state} · {configured} · {profile}", loaded: "已讀取設定；未呼叫模型。", saved: "儲存成功。{key} · {state}；輸入欄已清空，未測試模型。", removed: "個人金鑰與設定已刪除，自訂 API 已停用。", busy: "正在處理設定…",
  invalid_base_url: "請填公開 HTTPS 基礎網址，不含帳密、查詢、片段或 /chat/completions；本機與內網網址不可用。", invalid_model: "請填有效模型 ID。", invalid_key: "金鑰不可包含換行或控制字元，最長 4096 字元。", invalid_profile: "請選擇支援的相容協定。", missing_key: "首次儲存需填寫個人 API 金鑰。", network_error: "無法連線伺服器，請檢查網路後重試。", invalid_response: "伺服器傳回無法讀取的設定，請稍後重試。", auth_retry_required: "登入已更新，原儲存或刪除未自動重試。請重新讀取已儲存設定，確認後再操作。", auth_lost: "登入已失效，請在主介面重新登入。", failed: "操作未完成：{message}",
};
const en = {
  language: "Language", title: "Custom API settings", intro: "Connect your own model. Settings belong to your account; no project is required.",
  behaviorTitle: "How your API is used", behavior: "When enabled, your custom API replaces DS / Kimi calls in both main and beta. A custom API failure is reported and never silently falls back to our API. Disable it to restore the default connections.",
  compatibility: "Supports OpenAI-compatible Chat Completions and compatible DeepSeek / Kimi protocol differences—not every vendor, model, or vendor-native API. Use your provider’s documentation for the public HTTPS base URL and model ID.",
  budget: "Reading, saving, and deleting only manage configuration. No automatic model test or billable model request is made. Your provider bills subsequent analysis.",
  accountTitle: "Current account", checking: "Reading your account…", signInHint: "If not signed in, use the existing local, email, or beta-code sign-in under Preferences & data → Account & data in the main app. Then return here and choose Reload account & settings. This page does not create a separate account.",
  signIn: "Open main app sign-in ↗", reload: "Reload account & settings", connectionTitle: "Connection settings", baseUrl: "Public HTTPS base URL",
  baseUrlHint: "Use the base URL (usually ending in /v1), not /chat/completions. Local/private networks, URL credentials, queries and fragments are not allowed. HTTPS/443 only; the server also checks DNS resolution and redirects.",
  model: "Model ID", profile: "Compatible protocol", profileHint: "Profiles control request parameter differences; they do not choose a vendor, URL, or model. Match your actual endpoint.",
  apiKey: "Personal API key", keyHint: "Enter a key for the first configuration; leave blank to keep an existing key. Changing the base URL requires entering the key again. It is sent only in the save request to the server, never stored locally, logged, or added to links. It is never read back; the field is cleared after saving. Use only this dedicated field, never the conversation.",
  enabled: "Enable personal API (replace DS and Kimi in main / beta)", save: "Save settings", delete: "Delete personal key & settings", back: "Open main workspace ↗",
  deleteTitle: "Delete personal key and settings?", deleteDescription: "This deletes your current account’s personal API key and connection settings and disables the custom API. Subsequent calls use the default DS / Kimi connections. It does not delete your account, projects or conversations. This cannot be undone here.", cancel: "Cancel", confirmDelete: "Confirm deletion",
  noAccount: "No signed-in account. Sign in through the main app, then reload.", account: "{mode} · {id}", local: "Local account", email: "Email account", guest: "Beta-code guest account",
  keySet: "Key saved on server: •••••••• (actual key is never retrieved)", keyMissing: "No key saved on server", active: "Enabled", inactive: "Disabled", configured: "Configured · model not tested", unconfigured: "Not configured",
  summary: "Saved configuration: {state} · {configured} · {profile}", loaded: "Settings loaded; no model was called.", saved: "Saved. {key} · {state}. Key field cleared; no model was tested.", removed: "Personal key and settings deleted; custom API disabled.", busy: "Processing settings…",
  invalid_base_url: "Use a public HTTPS base URL without credentials, query, fragment, or /chat/completions. Local and private addresses are not allowed.", invalid_model: "Enter a valid model ID.", invalid_key: "Keys must not contain line breaks or control characters and must be at most 4096 characters.", invalid_profile: "Choose a supported compatible protocol.", missing_key: "A personal API key is required for the first save.", network_error: "Cannot connect to the server. Check your network and retry.", invalid_response: "The server returned unreadable settings. Please retry later.", auth_retry_required: "Your session was refreshed; the save or deletion was not repeated. Reload saved settings, check the result, then act again.", auth_lost: "Your session expired. Sign in again in the main app.", failed: "Action incomplete: {message}",
};
const ja = {
  language: "言語", title: "カスタム API 設定", intro: "ご自身のモデルに接続します。設定はアカウントに属し、プロジェクトは不要です。",
  behaviorTitle: "API の使用方法", behavior: "有効にするとメインと beta の DS / Kimi 呼び出しを置き換えます。失敗時はエラーを表示し、当社の API に自動で切り替わりません。無効にすると既定の接続に戻ります。",
  compatibility: "OpenAI-compatible Chat Completions と DeepSeek / Kimi の互換プロトコル差異に対応します。すべてのベンダー、モデル、独自 API への対応ではありません。公開 HTTPS ベース URL とモデル ID は提供元の資料で確認してください。",
  budget: "読み込み・保存・削除は設定の管理のみです。モデルの自動テストや課金されるモデル呼び出しは行いません。その後の分析費用は提供元が請求します。",
  accountTitle: "現在のアカウント", checking: "アカウントを読み込み中…", signInHint: "未ログインの場合は、メインの「設定とデータ → アカウントとデータ」で既存のローカル・メール・ベータコードのログインを使用してください。その後このページに戻り「アカウントと設定を再読み込み」を押します。このページでは別アカウントを作成しません。",
  signIn: "メインのログインを開く ↗", reload: "アカウントと設定を再読み込み", connectionTitle: "接続設定", baseUrl: "公開 HTTPS ベース URL",
  baseUrlHint: "通常 /v1 で終わるベース URL を入力し、/chat/completions は含めません。ローカル・内部ネットワーク、URL の認証情報、クエリ、フラグメントは不可です。HTTPS/443 のみ対応し、サーバーでも名前解決とリダイレクトを確認します。",
  model: "モデル ID", profile: "互換プロトコル", profileHint: "プロトコルはリクエストパラメータの差異を制御します。提供元・URL・モデルは自動選択しません。実際の API に合わせてください。",
  apiKey: "個人 API キー", keyHint: "初回はキーを入力し、保存済みの場合は空欄で既存キーを保持します。ベース URL を変える場合はキーを再入力してください。保存リクエストでのみサーバーに送信し、端末の保存領域・ログ・リンクには記録しません。取得や再表示はせず、保存後に入力欄を消去します。会話ではなく、この専用欄に入力してください。",
  enabled: "個人 API を有効化（メイン / beta の DS と Kimi を置換）", save: "設定を保存", delete: "個人キーと設定を削除", back: "メインを開く ↗",
  deleteTitle: "個人キーと設定を削除しますか？", deleteDescription: "現在のアカウントから個人 API キーと接続設定を削除し、カスタム API を無効にします。その後の呼び出しは既定の DS / Kimi 接続を使用します。アカウント・プロジェクト・会話は削除しません。このページでは元に戻せません。", cancel: "キャンセル", confirmDelete: "削除を確認",
  noAccount: "未ログインです。メインでログインしてから再読み込みしてください。", account: "{mode} · {id}", local: "ローカルアカウント", email: "メールアカウント", guest: "ベータコードのゲスト",
  keySet: "サーバーにキー保存済み：••••••••（実際のキーは取得しません）", keyMissing: "サーバーにキー未保存", active: "有効", inactive: "無効", configured: "設定済み・モデル未テスト", unconfigured: "未設定",
  summary: "保存済み設定：{state} · {configured} · {profile}", loaded: "設定を読み込みました。モデルは呼び出していません。", saved: "保存しました。{key} · {state}。入力欄は消去済み。モデルは未テストです。", removed: "個人キーと設定を削除し、カスタム API を無効にしました。", busy: "設定を処理中…",
  invalid_base_url: "認証情報・クエリ・フラグメント・/chat/completions を含まない公開 HTTPS ベース URL を入力してください。ローカルや内部アドレスは不可です。", invalid_model: "有効なモデル ID を入力してください。", invalid_key: "キーに改行や制御文字は使用できません。最大 4096 文字です。", invalid_profile: "対応する互換プロトコルを選択してください。", missing_key: "初回保存には個人 API キーが必要です。", network_error: "サーバーに接続できません。ネットワークを確認してください。", invalid_response: "設定の応答を読み込めません。後で再試行してください。", auth_retry_required: "セッションを更新しました。保存・削除は自動再送していません。保存済み設定を読み込み、結果を確認してから操作してください。", auth_lost: "ログインが失効しました。メインで再ログインしてください。", failed: "操作未完了：{message}",
};
export const copies = { "zh-CN": zhCN, "zh-TW": zhTW, en, ja };
export function copy(locale, key, values = {}) {
  let text = (copies[locale] || zhCN)[key] || zhCN[key] || key;
  for (const [name, value] of Object.entries(values)) text = text.replaceAll(`{${name}}`, String(value));
  return text;
}
