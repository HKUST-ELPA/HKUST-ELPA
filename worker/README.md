# HKUST-ELPA submission Worker

This Cloudflare Worker receives anonymous website contributions and creates a public GitHub Issue. It **never edits the question bank directly**.

## Canonical v3 API

`POST /submit` accepts a single JSON payload:

```json
{
  "version": 3,
  "kind": "question",
  "campus": "gz",
  "track": "regular",
  "term": "2027 Fall",
  "examStage": "start",
  "main": {"en": "How would you explain your research?", "cn": "你会如何解释自己的研究？"},
  "subs": [],
  "source": "firsthand",
  "turnstileToken": "..."
}
```

- `campus` must be `gz` or `hk`; `track` must be `regular` or `fast-track`.
- Optional `advice` contains `phase`, `tags`, `title`, and `body` (sharing the same `campus` and `track`).
- Optional `linkedQuestionId` uses the same `GZ-R-0001`-style domain as the submission, with `intent: encounter/supplement` and optional `alternatives`.
- The Worker stores a readable Issue body plus one GitHub App-signed `elpa-submission-v3` marker and never includes the Turnstile token. Review Actions verify the signature before routing or importing; editable Issue labels and descriptions cannot change the authenticated review domain.
- Only `version: 3` question submissions (with optional advice) are supported. Successful responses return HTTP 201 with `{"ok":true,"issueUrl":"..."}`.

## Production settings

- Worker: `hkust-elpa-submissions` at `https://hkust-elpa-submissions.futseyi.workers.dev/submit`.
- Allowed origins: `https://hkust-elpa.github.io` and `https://hkust-elpa.vercel.app`.
- Turnstile action: `elpa_submit` (hostname must match the request `Origin`).
- Rate limit: Cloudflare `SUBMISSION_LIMITER` (namespace `11247601`, 3 requests / 60s / IP / edge location); request size limit 24,576 bytes.
- Secrets: `TURNSTILE_SECRET`, `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, and `GITHUB_APP_PRIVATE_KEY` (PKCS#8 PEM) must remain Cloudflare Secrets. The Worker exchanges an RS256 JWT for a short-lived Source `Issues: write` token (no PAT fallback).
- Mode: `SUBMISSION_MODE=public` and `SUBMISSIONS_DISABLED=false` open submissions; missing credentials or invalid mode fail closed. `worker/wrangler.jsonc` defaults to closed mode—preserve production bindings and verify mode after each deployment.

See [MODERATION.md](../question-bank/MODERATION.md) for the review and publication workflow.
