# Runbook: Frontend Rollback (Cloudflare Pages)

Operator procedure for reverting the Purp frontend to the previous known-good
build. The frontend is a **static export** (`next build` -> `out/`) deployed to
**Cloudflare Pages** from the `purp-app` repository via `wrangler pages deploy`
(see `docs/v1/deploy-config.md` section 1, "Frontend deploys separately"). A
rollback is a **redeploy of a prior build artifact** -- there is no server
process to restart and no database to touch.

## Evidence disclosure (BINDING -- read first)

**Scope: LOCAL BUILD + VERIFY, NO DEPLOY.** In Phase 6 the frontend is built and
verified locally only. The Cloudflare Pages deployment, the `wrangler` calls
below, DNS/TLS, and the Pages dashboard are **UNVERIFIED** -- this runbook is an
**authored procedure**, not one exercised against a live deployment. No real
credentials or account ids appear here. Do not treat these steps as observed
until they are run against the real project.

## When to use

- A frontend deploy shipped a broken build (blank screen, broken routing, a bad
  CSP that blocks the app, a regression in a critical surface).
- The backend is healthy; only the static frontend needs reverting.

If the backend is the problem, use `backend-rollback.md` instead. Reverting the
frontend does **not** change any accounting, flag, or runtime state -- those are
backend concerns.

## 1. Identify the last-good deployment

Cloudflare Pages retains prior deployments per project. Identify the build to
return to by its deployment id / commit.

```
# List recent deployments for the Pages project
wrangler pages deployment list --project-name <pages-project>
```

- The production project is one of the `pages.dev` projects covered by the
  backend `cors_origin_regex` (e.g. `purp-win` / `purp-app`; see
  `docs/v1/deploy-config.md` section 1). Confirm the exact project name in the
  Cloudflare dashboard -- do not guess.
- Pick the **most recent deployment that was known-good** (the one immediately
  before the bad deploy). Note its deployment id and source commit.

## 2. Redeploy the last-good build

Two equivalent paths -- prefer whichever the team has standardized:

- **Dashboard (fastest):** Cloudflare Pages -> project -> Deployments -> the
  last-good deployment -> **Rollback to this deployment**. This re-promotes the
  existing built artifact; nothing is rebuilt.
- **CLI (rebuild from source):** in `purp-app`, check out the last-good commit,
  rebuild the static export, and redeploy the produced `out/`:

  ```
  git checkout <last-good-commit>
  npm ci && npm run build          # produces out/
  wrangler pages deploy out --project-name <pages-project>
  ```

Prefer re-promoting the existing artifact (dashboard rollback) when available --
it returns to a byte-identical, already-verified build and avoids a rebuild.

## 3. Verify `_headers` / CSP

The static export ships a Cloudflare Pages `_headers` file (security headers and
Content-Security-Policy). A bad CSP is a common cause of "app loads blank" --
confirm the restored build serves the expected headers.

```
curl -sSI https://<frontend-origin>/ | grep -i -E 'content-security-policy|x-frame-options|strict-transport-security'
```

- Confirm the CSP matches the last-good build (script/connect/style sources).
- Confirm the API origin the frontend calls is permitted by the CSP
  `connect-src`, and that the frontend origin is permitted by the backend CORS
  (`cors_origin_regex`, `docs/v1/deploy-config.md` section 2). A rollback must
  not reintroduce a mismatch between the two.

## 4. Confirm the app loads

1. Load the production URL in a fresh session (bypass cache / hard reload).
2. Confirm the app renders, primary navigation works, and the marketplace /
   explore surfaces fetch from the API without console CSP or CORS errors.
3. Confirm no service-worker / cached bad bundle is being served (the Cloudflare
   edge cache may need a purge if a bad asset was cached).

## 5. After rollback

- Record which deployment was rolled back and to what, and why.
- Fix forward in `purp-app`; the next clean deploy supersedes the rollback.
- If the incident also involved backend behavior, coordinate with
  `backend-rollback.md` so the frontend and API remain compatible.

## Related

- `docs/v1/deploy-config.md` -- deploy topology; frontend/Pages separation; CORS.
- `backend-rollback.md` -- reverting the Railway API + worker image.
