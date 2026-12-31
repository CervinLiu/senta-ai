# Personal API settings · 2.0.2

`/api-settings/` is an independent static page. It imports `SentaApi` from `../api.js` for the existing account profile, credentials and refresh flow; it never imports or initializes the main `app.js`, bootstraps an anonymous session, creates a project, or calls a model.

The existing main account UI supports local, email and beta-code/guest sign-in. The page opens `/#localAccountSection` in a new window and asks the user to return and reload. `main-sign-in.js`, imported only by the main index, opens and focuses the existing account settings when that exact hash is present. Ordinary main page loads are unaffected. Main API-settings links and existing beta links remain independent new-window links.

`client.js` adapts the raw JSON `/api/user-api` GET/PUT/DELETE contract because `SentaApi.rawRequest` requires `ok: true` envelopes. It also accepts success/error application envelopes. It uses shared token refresh, retries GET only after refresh, and requires users to reload/review before repeating writes. Changed accounts invalidate the page instead of silently submitting another account’s settings.

Returned configuration is explicitly allowlisted. Password fields never receive key values or suffixes from a response. A blank saved-key field omits `api_key`, preserving the existing backend key; a changed base URL requires entering the key again. Keys are cleared during submission, on successful/failed submissions, deletion, account invalidation and page hiding. Submitted keys are not written to local/session storage, added to links/queries or logged. Existing account credential storage is unchanged. Masked save feedback uses only `key_set` and a fixed `••••••••` mask. Deletion requires an explicit dialog confirmation.

Validation uses public HTTPS/443 base URLs, generic/deepseek/kimi profiles, the backend’s URL/model/key length limits, and no automatic model test. DNS resolution, private-address enforcement, redirects and model-protocol execution remain backend responsibilities. Browser storage/password-manager behavior is outside the app’s control; the dedicated field requests `autocomplete="off"`.

## Focused offline checks

```sh
node --experimental-default-type=module frontend/api-settings/tests.mjs
for f in frontend/api-settings/*.js frontend/i18n.js frontend/identity.js; do
  node --experimental-default-type=module --check "$f"
done
python3 -m json.tool frontend/manus-routes.json >/dev/null
```

The tests use mocked fetch and a small DOM harness. They cover URL/profile/key validation, raw and enveloped responses, error redaction, session refresh, no repeated writes, account changes and existing sign-in modes, no anonymous bootstrap, masked saves, blank-key preservation, confirmed/cancelled deletion, static privacy controls, translated copy, new-window links, route preservation, branding/version and the existing sign-in hash handoff. No live backend, browser screenshots, model calls or full application suite are run. Actual vendor compatibility and deployment routing need integration verification by the backend/deployment owner.
