# Perslis AI lane (store client ↔ perslis.com)

**Label: PILOT-READY once deployed with real credentials and the loopback
end-to-end run below passes; PROTOTYPE until then.** Enterprise-blocked on:
per-installation quotas (needs a KV store), real accounts instead of beta
access codes, and alerting on spend/abuse.

## What it is

The Mac App Store build of LIST (`apps/list-store`) ships zero local models.
Every question is answered by two Vercel Python functions on perslis.com:

| Endpoint | Contract | Purpose |
|---|---|---|
| `POST /api/list/v1/session` | `contracts/perslis-ai/v1/session-request` → `session` | Beta access code → 24 h bearer token bound to the installation |
| `POST /api/list/v1/ask` | `ask-request` → `answer` / `error` | One question + bounded catalog projection → answer with verbatim references |

Server code lives in the perslis.com repo (`kist-site`, branch
`feat/list-ai-endpoint`): `api/list/v1/{session,ask}.py` and
`api/_lib/list_ai/` (`tokens`, `contract`, `answer`, `http`, `devserver`).
The contract JSON is vendored there; **this repo's `contracts/perslis-ai/v1`
is the source of truth** — copy on change and rerun both test suites.

## What leaves the user's Mac

Only when the user asks: the question (≤2,000 chars), up to 12 prior turns,
and a catalog projection — folder names plus, per file, a **relative** path,
kind, size, and modification time; at most 400 items, most recent first, with
an honest `totalItems`/`truncated`. Never file contents, never absolute paths
(both client and server reject them). The session response states
`storedByPerslis: false`, `usedForTraining: false`, and the provider's
retention window; the client shows that before the first question.

## Sign in with Google (the normal path)

The store app has no loopback server (sandbox) and never sees a Google
password. The whole OAuth round trip runs on perslis.com:

1. Settings → **Sign in with Google**: the app remembers a nonce and opens
   `GET /api/list/v1/google/start?iid=<installation>&nonce=<nonce>` in the
   browser. The server signs an `oauth-state` token from those values and
   redirects to Google (`scope=openid email`, `prompt=select_account`).
2. Google redirects to `GET /api/list/v1/google/callback?code=…&state=…`. The
   server exchanges the code server-side, validates the ID token with
   Google's tokeninfo endpoint (`aud`, `iss`, `email_verified`, `exp`),
   applies `LIST_AI_ALLOWED_EMAILS` (comma-separated e-mails or `@domain`;
   empty admits any Google account), mints a two-minute `grant` bound to the
   installation and nonce, and renders a page that opens
   `com.list.memory.store://connect?grant=…&nonce=…`.
3. macOS hands that URL to the app (the bundle registers the scheme). The app
   checks the nonce, exchanges the grant at `POST /api/list/v1/session`, and
   receives a session plus a **refresh token** (30 days by default,
   `LIST_AI_REFRESH_TTL_SECONDS`). Both live in the Keychain; sessions renew
   silently, and the refresh token is rotated on every renewal. Removing an
   address from the allow-list ends its sign-in at the next renewal.

Owner setup (Google Cloud Console → APIs & Services → Credentials):
- OAuth client of type **Web application**; authorized redirect URIs
  `https://perslis.com/api/list/v1/google/callback` and, for local runs,
  `http://127.0.0.1:8799/api/list/v1/google/callback`.
- Vercel env: `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`,
  optional `LIST_AI_ALLOWED_EMAILS`, optional `LIST_AI_PUBLIC_BASE_URL`
  (defaults to `https://perslis.com`; the redirect URI is derived from it).
- Until those are set the two Google functions answer with a plain
  "not configured" page and the access-code path keeps working.

The loopback dev server has a fake Google (`LIST_AI_FAKE_GOOGLE=1`): the
start route lands on a local page that asks which e-mail to sign in as, so the
whole flow — including the URL-scheme hand-off — runs without Google
credentials. It refuses to exist on Vercel.

## Auth and abuse posture (beta)

- Access codes: `LIST_AI_ACCESS_CODES` (comma-separated plain codes or sha256
  hex digests). A code is the App Store review demo credential too. A session
  request carries exactly one credential: `accessCode`, `grant`, or
  `refreshToken`.
- Session token: `v1.<claims>.<hmac-sha256>` signed with
  `LIST_AI_SESSION_SECRET` (≥32 chars), TTL `LIST_AI_SESSION_TTL_SECONDS`
  (default 86,400). Claims bind the installation id and a fingerprint of the
  access code, so removing a code revokes its sessions.
- Per-request caps only. **No per-installation quota yet** — a stateless
  Vercel function cannot count; add Upstash/KV before public GA and set a
  spend cap in the Anthropic console meanwhile.
- **No rate limit yet on `/session` or `/ask`** (access-code guessing, or a
  looping client running up the provider bill). Before any public code is
  handed out, add a Vercel WAF rate-limit rule on `/api/list/v1/*` (Project →
  Firewall, or `vercel firewall`), which needs the project owner.
- The session token carries the installation id for logs and future quotas;
  it is not verified against later requests. Revoking one installation
  without revoking its access code needs the same KV store.
- Refusals (`stop_reason: refusal`) return `refused` with no partial text.

## Model and cost

`LIST_AI_MODEL` defaults to `claude-opus-5` (via the official Anthropic SDK,
adaptive thinking, `output_config.effort` = `LIST_AI_EFFORT`, default `low`,
`max_tokens` = `LIST_AI_MAX_ANSWER_TOKENS`, default 1,500; system prompt cached
with `cache_control`; `fallbacks: "default"` under the
`server-side-fallback-2026-07-01` beta so a category refusal is re-run on
Anthropic's recommended fallback). Sonnet 5 is the 2.5× cheaper lever
(`LIST_AI_MODEL=claude-sonnet-5`) if volume warrants it.

## Deploy (owner)

```bash
cd ~/kist-site   # or the feat/list-ai-endpoint worktree
vercel env add ANTHROPIC_API_KEY production      # provider key
vercel env add LIST_AI_SESSION_SECRET production # openssl rand -hex 32
vercel env add LIST_AI_ACCESS_CODES production   # comma-separated beta codes
npm run check && vercel deploy --prod --force    # same gate as deploy.sh; --force on the first deploy
```

**Use `--force` on the first deployment that adds these functions.** On
2026-09-24 the first remote build restored another deployment's build cache
(a Python lockfile without this lane's dependency) and the nested
`/api/list/v1/*` routes came back 404 while a `--prebuilt` deploy of the
identical local build output worked. A cache-free rebuild (`vercel deploy
--force`) routed correctly: session 400 on an empty body, ask 401 without a
token, and the full session → ask flow answered with the preview's fake
upstream. Python 3.12 and the SDK install were confirmed in that build log.

Preview deployments use the same variables scoped to `preview`. On
2026-09-24 the `preview` scope was given test-only values
(`LIST_AI_SESSION_SECRET` random, `LIST_AI_ACCESS_CODES=preview-beta-code-2026`,
`LIST_AI_FAKE_UPSTREAM=1`) so previews never call the provider; remove or
replace them with `vercel env rm … preview` when a real preview is wanted.

## Verification

Hermetic (both interpreters):

```bash
cd api/_lib && /usr/bin/python3 -m unittest list_ai.tests.test_list_ai
~/.venvs/list-ai/bin/python -m unittest list_ai.tests.test_list_ai list_ai.tests.test_sdk_integration
```

The SDK integration test runs a fake Messages API on loopback and pins the
exact request the SDK sends (model, effort, cached system prompt, fallback
beta, catalog in the last user turn) with no network or spend.

Loopback end to end with the store app:

```bash
cd api/_lib && LIST_AI_SESSION_SECRET=$(openssl rand -hex 32) \
  LIST_AI_ACCESS_CODES=beta-code-1234 LIST_AI_FAKE_UPSTREAM=1 \
  python3 -m list_ai.devserver --port 8799
# store app → Settings → Developer → http://127.0.0.1:8799 → Connect with beta-code-1234
```

Drop `LIST_AI_FAKE_UPSTREAM` and export `ANTHROPIC_API_KEY` to exercise the
real provider from the dev server.
