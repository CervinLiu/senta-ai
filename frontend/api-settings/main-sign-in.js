// Used by / only: reuse the existing settings/account UI, not a second login flow.
function openExistingSignIn() {
  if (window.location.hash !== "#localAccountSection") return;
  document.querySelector('[data-action="open-settings"]')?.click();
  document.getElementById("localAccountSection")?.scrollIntoView({ block: "start" });
  document.querySelector('#localAccountSection [data-action="local-login"]')?.focus({ preventScroll: true });
}

// app.js binds its existing handlers before its first asynchronous request.
if (document.readyState === "complete") openExistingSignIn();
else window.addEventListener("load", openExistingSignIn, { once: true });
window.addEventListener("hashchange", openExistingSignIn);
