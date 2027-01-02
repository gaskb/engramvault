# Politica e Architettura di Sicurezza (`v3.0`)

[🇬🇧 English](SECURITY.md) · **Italiano** · [README](README.it.md) · [ARCHITECTURE](ARCHITECTURE.it.md)

---

## Versioni Supportate

| Versione | Supporto |
|---|---|
| `3.1.x` | ✅ Supportata |
| `3.0.x` | ✅ Supportata |
| `2.29.x` | ⚠️ Solo fix di sicurezza durante la transizione a `v3.0` |
| `< 2.29` | ❌ Non supportata |

---

## Segnalazione Vulnerabilità

Non aprire issue pubbliche per vulnerabilità di sicurezza. Segnala privatamente tramite **GitHub Security Advisories** (`Security → Advisories → Report a vulnerability`) fornendo passi di riproduzione, endpoint coinvolto e impatto stimato.

---

## Architettura di Sicurezza

### 1. Bootstrap Riservato al Proprietario & Sessioni Web
- I nuovi vault generano una credenziale monouso in `<db_path>.bootstrap` (permessi `0600`) salvo configurazione esplicita di `ENGRAMVAULT_WEB_PASSWORD`.
- Le sessioni Web UI usano cookie firmati HMAC con `HttpOnly`, `SameSite=Lax` (e `Secure` automatico su HTTPS).
- Il cambio della password admin ruota `security_signing_secret` invalidando le altre sessioni e rinnovando automaticamente il cookie della sessione browser attiva.
- **Rate Limiting Auth**: `POST /api/auth/login` e `POST /api/auth/bootstrap` applicano blocco per IP a finestra mobile (`429 Too Many Requests` + `Retry-After`, configurabile con `ENGRAMVAULT_AUTH_RATE_LIMIT_MAX`, `ENGRAMVAULT_AUTH_RATE_LIMIT_WINDOW_SEC`, `ENGRAMVAULT_AUTH_LOCKOUT_SEC`).

### 2. Credenziali Agenti Scoped e Revocabili (`agent_credentials`)
- Gestite in **Admin & Impostazioni → Sicurezza** (`/api/security/credentials`) e salvate esclusivamente come digest SHA-256 (`token_digest`). Il token in chiaro è mostrato una sola volta.
- Scope a privilegi minimi:
  - `memory:read` — Ricerca, `/context`, `/ask`, grafo, blocchi e lettura conversazioni.
  - `memory:write` — Proposte agenti (`remember`, `relation`) e sync/upload `append_only` (non può alterare/cancellare evidenze esistenti né sovrascrivere fatti verificati o Core Memory Blocks).
  - `memory:curate` — Approvazioni/modifiche Review Queue, `forget_fact` su record verificati e `update_block` sui Core Memory Blocks.
  - `admin` — Sicurezza, ciclo di vita credenziali, chiavi LLM e backup.
- I token in query string URL sono sempre rifiutati; usare `Authorization: Bearer <token>`.

### 3. Segreti Cifrati at-Rest & Backup della Master Key
- Chiavi API LLM, chiavi Jev e segreti di firma in `settings` sono cifrati con **Fernet** (`AES-128-CBC + HMAC-SHA256`, prefisso `enc:v1:`).
- Ordine di risoluzione: `ENGRAMVAULT_MASTER_KEY` → `ENGRAMVAULT_MASTER_KEY_FILE` → `<db_dir>/.engramvault.key` (`0600`).
- **Importante**: i backup SQLite (`VACUUM INTO`) intenzionalmente **non** includono `.engramvault.key`. Conserva la master key separatamente nel tuo password manager; `engramvault restore` rifiuta di sovrascrivere un database bloccato da un server attivo salvo `--force`, verifica `PRAGMA integrity_check` e segnala esplicitamente eventuali chiavi mancanti o errate.
- **Backup Schedulati Docker**: esegui `deploy/docker-backup.sh` via cron/timer systemd sull'host (o `docker exec engramvault python -m engramvault.cli.main backup --db /app/data/vault.db --keep 14`) conservando `.engramvault.key` separatamente dagli snapshot SQLite.

### 4. Hardening Input, Archivi & Frontend
- **Protezione Upload & ZIP**: allowlist estensioni, limite streaming (`ENGRAMVAULT_MAX_UPLOAD_MB`) ed estrazione ZIP limitata (`validate_zip_archive` + `read_safe_zip_member`) contro path traversal (`../`) e zip bomb su tutti gli adapter.
- **CSP Rigorosa & Igiene XSS**: asset frontend 100% locali senza CDN esterni, `Content-Security-Policy` con `script-src 'self'` (zero script inline e zero handler `on*`), sanitizzazione DOMPurify su tutto il Markdown, validazione hex/ID sui temi custom e dispatcher delegato `data-*` in allowlist.
- **Esclusione Privacy**: inserisci `.no-vault`, `.no-engramvault` o `.engramvaultignore` nei workspace riservati per escluderli dai syncer. La cancellazione intenzionale di una conversazione azzera anche i `source_excerpt` salvati.
