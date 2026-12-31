// 账号与登录状态（2.0.0，2026-11-08 按用户口述规格实现三种登录方式）。
//
// 用户澄清的语义：
//   * 「后端账号体系不改动」= **不要把认证写死为本机登录**，将来要能接邮箱密码；
//     同时**必须介入后端、必须落库**，项目上下文可反复查看/修改/分享，
//     应用删除后只要账号没注销仍能看到完整记录。
//   * 三种登录方式：
//       1. 本机登录：本机唯一校验码作为凭证；换设备即使记得校验码也无法登录。
//       2. 邮箱登录：未购买验证码服务，邮箱 + 密码即注册，之后同一组凭据登录。
//       3. 内测码登录：随机生成、上限 20 个，单独保存，按游客处理。
//
// 本模块只负责浏览器侧的凭据材料：
//   * `deviceId`      —— 展示给用户的本机校验码（同时充当账号与密码）；
//   * `deviceSecret`  —— 不展示的随机设备指纹，用于把本机账户绑定到这台浏览器；
//   * `inviteCode`    —— 内测码（游客登录）；
//   * `accountMode`   —— 上一次成功登录的方式，用于重开页面时自动恢复会话。
// 真正的校验、哈希与租户绑定在 senta/auth/login_modes.py，前端从不接触密码哈希。

const DEVICE_KEY = "senta.device.id.v2";
const DEVICE_SECRET_KEY = "senta.device.secret.v2";
const INVITE_KEY = "senta.invite.code.v2";
const MODE_KEY = "senta.account.mode.v2";
const LOGOUT_KEY = "senta.account.loggedout.v2";

function randomHex(bytes = 8) {
  try {
    const buf = new Uint8Array(bytes);
    crypto.getRandomValues(buf);
    return Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
  } catch {
    return `${Date.now().toString(16)}${Math.random().toString(16).slice(2, 2 + bytes * 2)}`.slice(0, bytes * 2);
  }
}

/** 本机校验码：既作为登录账号，也作为密码；格式 SENTA-XXXXXXXX-XXXXXXXX。 */
export function getOrCreateDeviceId() {
  let id = null;
  try { id = localStorage.getItem(DEVICE_KEY); } catch { /* storage disabled */ }
  if (!id) {
    id = `SENTA-${randomHex(4).toUpperCase()}-${randomHex(4).toUpperCase()}`;
    try { localStorage.setItem(DEVICE_KEY, id); } catch { /* storage disabled */ }
  }
  return id;
}

/** 恢复账号时写回用户保存的校验码（清除浏览器数据后使用）。 */
export function setDeviceId(value) {
  const clean = String(value || "").trim().slice(0, 64);
  if (clean) {
    try { localStorage.setItem(DEVICE_KEY, clean); } catch { /* storage disabled */ }
  }
  return clean;
}

/**
 * 设备指纹：随机 64 hex，只存在这台浏览器，不展示、不上屏。
 * 后端只保存它的 HMAC；换设备/清除浏览器数据后指纹不同，本机账户因此无法登录。
 */
export function getOrCreateDeviceSecret() {
  let secret = null;
  try { secret = localStorage.getItem(DEVICE_SECRET_KEY); } catch { /* storage disabled */ }
  if (!secret) {
    secret = randomHex(32);
    try { localStorage.setItem(DEVICE_SECRET_KEY, secret); } catch { /* storage disabled */ }
  }
  return secret;
}

export function getInviteCode() {
  try { return localStorage.getItem(INVITE_KEY) || ""; } catch { return ""; }
}

export function setInviteCode(code) {
  const clean = String(code || "").trim().slice(0, 32);
  try {
    if (clean) localStorage.setItem(INVITE_KEY, clean);
    else localStorage.removeItem(INVITE_KEY);
  } catch { /* storage disabled */ }
  return clean;
}

export function getAccountMode() {
  try { return localStorage.getItem(MODE_KEY) || ""; } catch { return ""; }
}

export function setAccountMode(mode) {
  const clean = String(mode || "").trim();
  try {
    if (clean) localStorage.setItem(MODE_KEY, clean);
    else localStorage.removeItem(MODE_KEY);
  } catch { /* storage disabled */ }
  return clean;
}

export function clearAccountMode() {
  try { localStorage.removeItem(MODE_KEY); } catch { /* storage disabled */ }
}

/** 主动退出后不再自动以本机身份登录，避免「退出」变成静默换号。 */
export function isLoggedOut() {
  try { return localStorage.getItem(LOGOUT_KEY) === "1"; } catch { return false; }
}

export function setLoggedOut(value) {
  try {
    if (value) localStorage.setItem(LOGOUT_KEY, "1");
    else localStorage.removeItem(LOGOUT_KEY);
  } catch { /* storage disabled */ }
}

/** 兼容旧入口：返回应以哪个稳定标识绑定后端。 */
export function accountBinding() {
  const invite = getInviteCode();
  if (invite) return { key: invite, mode: "invite" };
  return { key: getOrCreateDeviceId(), mode: "local" };
}

export function localAccount() {
  const mode = getAccountMode();
  const credentialTypes = {
    invite: "anonymous",
    guest: "anonymous",
    local: "local_account",
    email: "email_account",
  };
  const accountMode = mode || accountBinding().mode;
  return {
    deviceId: getOrCreateDeviceId(),
    inviteCode: getInviteCode(),
    accountKey: accountBinding().key,
    accountMode,
    credentialType: credentialTypes[accountMode] || "anonymous",
    signedIn: Boolean(mode),
    note: "项目、对话与决策持久化保存在服务端，可反复查看、修改、分享；应用删除后凭对应账号仍可看回完整记录。",
  };
}

export const APP_META = {
  product: "Senta",
  version: "2.0.2",
  studio: "FromAlpha Studio",
  copyright: "© 2026 FromAlpha Studio",
  edition: "Competition & Internal Beta",
  disclaimerKeys: ["disclaimer1", "disclaimer2", "disclaimer3"],
};
