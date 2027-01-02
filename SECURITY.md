# Security Policy & Architecture (`v3.0`)

**English** · [🇮🇹 Italiano](SECURITY.it.md) · [README](README.md) · [ARCHITECTURE](ARCHITECTURE.md)

---

## Supported Versions

| Version | Supported |
|---|---|
| `3.1.x` | ✅ Supported |
| `3.0.x` | ✅ Supported |
| `2.29.x` | ⚠️ Security fixes only during `v3.0` transition |
| `< 2.29` | ❌ Unsupported |

---

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities. Report them privately via GitHub Security Advisories (`Security → Advisories → Report a vulnerability`) or direct maintainer contact. Provide reproduction steps, affected endpoint/component, and impact; we aim to acknowledge within 72 hours.

---

## Security Architecture

### 1. Owner-Only Bootstrap & Web Session Auth
- Fresh vaults generate a one-time setup token in `<db_path>.bootstrap` (mode `0600`, owner-only) unless `ENGRAMVAULT_WEB_PASSWORD` is configured explicitly.
- Web UI sessions use `HttpOnly`, `SameSite=Lax` HMAC-signed cookies (with `Secure` automatically enabled over HTTPS).
- Rotating the Web UI admin password rotates `security_signing_secret` and refreshes the active browser admin cookie, invalidating all other sessions.
- **Auth Rate Limiting**: `POST /api/auth/login` and `POST /api/auth/bootstrap` enforce a per-IP sliding-window lockout (`429 Too Many Requests` + `Retry-After`, tunable via `ENGRAMVAULT_AUTH_RATE_LIMIT_MAX`, `ENGRAMVAULT_AUTH_RATE_LIMIT_WINDOW_SEC`, `ENGRAMVAULT_AUTH_LOCKOUT_SEC`).

### 2. Scoped Revocable Agent Credentials (`agent_credentials`)
- Managed in **Admin & Settings → Security** (`/api/security/credentials`) and stored strictly as SHA-256 digests (`token_digest`). Plaintext tokens are shown once at creation.
- Scopes follow least privilege:
  - `memory:read` — Search, `/context`, `/ask`, graph, blocks, and conversation reads.
  - `memory:write` — Agent proposals (`remember`, `relation`) and `append_only` conversation sync/uploads (cannot overwrite/delete existing evidence or mutate verified facts/Core Memory Blocks).
  - `memory:curate` — Review Queue approvals/edits/rejections, `forget_fact` on verified records, and `update_block` on Core Memory Blocks.
  - `admin` — Security config, credential lifecycle, LLM provider credentials, and backups.
- Tokens in URL query strings are always rejected; use `Authorization: Bearer <token>`.

### 3. Secrets at Rest & Master Key Backup Discipline
- Provider API keys, Jev keys, and signing secrets in SQLite `settings` are encrypted with **Fernet** (`AES-128-CBC + HMAC-SHA256`, prefix `enc:v1:`).
- Key resolution order: `ENGRAMVAULT_MASTER_KEY` env var → `ENGRAMVAULT_MASTER_KEY_FILE` → `<db_dir>/.engramvault.key` (mode `0600`).
- **Important**: SQLite backups (`VACUUM INTO`) intentionally do **not** include `.engramvault.key`. Back up `.engramvault.key` (or `ENGRAMVAULT_MASTER_KEY`) separately in your password manager/vault. `engramvault restore` refuses to overwrite a database locked by a live server unless `--force` is passed, verifies integrity, and reports explicit warnings if the master key is missing or mismatched.
- **Docker Scheduled Backups**: Run `deploy/docker-backup.sh` via host cron/systemd timer (or `docker exec engramvault python -m engramvault.cli.main backup --db /app/data/vault.db --keep 14`) and store `.engramvault.key` off-host separately from SQLite snapshots.

### 4. Input, Archive & Frontend Hardening
- **Upload & Archive Guards**: Extension allowlist, streaming upload ceiling (`ENGRAMVAULT_MAX_UPLOAD_MB`), and bounded ZIP extraction (`validate_zip_archive` + `read_safe_zip_member`) protecting against path traversal (`../`) and zip bombs across all ZIP adapters.
- **Strict CSP & XSS Hygiene**: 100% locally vendored frontend assets (zero runtime CDN dependencies), strict `Content-Security-Policy` (`script-src 'self'`, zero inline scripts or `on*` event handlers), DOMPurify sanitization on all rendered Markdown, strict hex/ID validation on custom themes, and allowlisted delegated `data-*` event handlers.
- **Privacy Exclusions**: Place `.no-vault`, `.no-engramvault`, or `.engramvaultignore` in confidential workspaces to exclude them from `ClaudeCodeSyncer` and `AntigravitySyncer`. Intentional conversation deletion (`DELETE /api/conversations/{id}`) clears stored `source_excerpt` values.
