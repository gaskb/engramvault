import json
import logging
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from engramvault.config import DEFAULT_DATA_DIR
from engramvault.db.engine import Database
from engramvault.ingest.pipeline import ingest_source
from engramvault.sync.filter import SyncFilter

logger = logging.getLogger("engramvault.sync")

DEFAULT_CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"
DEFAULT_STATE_FILE = DEFAULT_DATA_DIR / "claude_code_sync_state.json"


def load_sync_state(state_file: Path) -> Dict[str, Any]:
    if state_file.exists():
        try:
            return json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            return {"version": 1, "synced_files": {}}
    return {"version": 1, "synced_files": {}}


def save_sync_state(state_file: Path, state: Dict[str, Any]):
    state_file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, ensure_ascii=False)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(state_file.parent), prefix=".sync_state_", delete=False
    ) as tmp:
        tmp.write(payload)
        tmp.flush()
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, state_file)


def post_multipart_file(
    url: str,
    file_path: Path,
    form_fields: Optional[Dict[str, str]] = None,
    timeout: int = 60,
    api_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Posts a file to an HTTP endpoint using standard multipart/form-data via httpx."""
    headers: Dict[str, str] = {}
    token = api_token or os.environ.get("ENGRAMVAULT_API_TOKEN") or os.environ.get("MEMORIA_API_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    file_bytes = file_path.read_bytes()
    resp = httpx.post(
        url,
        data=form_fields or {},
        files={"file": (file_path.name, file_bytes, "application/octet-stream")},
        headers=headers,
        timeout=float(timeout),
    )
    resp.raise_for_status()
    return resp.json()


class ClaudeCodeSyncer:
    """
    Scans ~/.claude/projects/ and synchronizes new or updated session files (.jsonl)
    to prevent losing chat histories when Claude Code deletes them after 30 days,
    respecting exclusion rules and sentinel files.
    """

    def __init__(
        self,
        projects_dir: Optional[Path | str] = None,
        state_file: Optional[Path | str] = None,
        remote_url: Optional[str] = None,
        db: Optional[Database] = None,
        api_token: Optional[str] = None,
        exclude_patterns: Optional[List[str]] = None,
        ignore_file: Optional[Path | str] = None,
    ):
        self.projects_dir = Path(projects_dir or DEFAULT_CLAUDE_PROJECTS_DIR)
        self.state_file = Path(state_file or DEFAULT_STATE_FILE)
        self.remote_url = (remote_url or "").rstrip("/")
        self.api_token = api_token or os.environ.get("ENGRAMVAULT_API_TOKEN") or os.environ.get("MEMORIA_API_TOKEN")
        self.db = db
        self.sync_filter = SyncFilter(patterns=exclude_patterns, ignore_file=ignore_file)

    @staticmethod
    def _resolve_encoded_project_path(encoded_name: str) -> Optional[Path]:
        """Reconstructs a real filesystem path from Claude Code's `-` encoded folder name, preserving hyphens."""
        if not encoded_name or not encoded_name.startswith("-"):
            return None
        parts = [p for p in encoded_name.lstrip("-").split("-") if p]
        if not parts:
            return None

        def _walk(curr: Path, idx: int) -> Optional[Path]:
            if idx == len(parts):
                return curr if curr.exists() else None
            # Try longest matching hyphenated segment first when directory exists
            for end in range(len(parts), idx, -1):
                candidate = curr / "-".join(parts[idx:end])
                if candidate.exists():
                    found = _walk(candidate, end)
                    if found is not None:
                        return found
            return None

        return _walk(Path("/"), 0)

    def _is_session_ignored(self, file_path: Path) -> bool:
        """Checks if a Claude Code session file belongs to an ignored workspace."""
        try:
            rel_parts = file_path.relative_to(self.projects_dir).parts
            project_folder_name = rel_parts[0] if len(rel_parts) > 1 else (file_path.parent.name if file_path.parent else "")
        except ValueError:
            project_folder_name = file_path.parent.name if file_path.parent else ""

        # 1. Match top-level project folder name against patterns (also covers subagents/*.jsonl)
        if project_folder_name and self.sync_filter.matches_pattern(project_folder_name):
            return True

        # 2. Decode cwd if present in session JSON lines
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                for idx, line in enumerate(f):
                    if idx > 200:
                        break
                    if "cwd" in line:
                        try:
                            data = json.loads(line)
                            cwd = data.get("cwd") or (data.get("message") or {}).get("cwd")
                            if cwd and self.sync_filter.is_workspace_ignored(cwd):
                                return True
                        except Exception:
                            pass
        except Exception:
            pass

        # 3. Reconstruct real path on disk (handling hyphenated folder names) and fallback naive path
        if project_folder_name.startswith("-"):
            resolved = self._resolve_encoded_project_path(project_folder_name)
            if resolved is not None and self.sync_filter.is_workspace_ignored(resolved):
                return True
            reconstructed = "/" + project_folder_name.lstrip("-").replace("-", "/")
            if self.sync_filter.is_workspace_ignored(reconstructed):
                return True

        return False

    def scan_changed_files(self, persist_ignored: bool = True) -> List[Path]:
        """Returns list of session files that are new or have changed since last sync and not ignored."""
        if not self.projects_dir.exists():
            return []

        state = load_sync_state(self.state_file)
        synced_map = state.get("synced_files", {})

        changed: List[Path] = []
        ignored_count = 0

        for file_path in self.projects_dir.glob("**/*.jsonl"):
            if not file_path.is_file():
                continue

            rel_key = str(file_path.relative_to(self.projects_dir))
            try:
                stat = file_path.stat()
            except OSError:
                continue
            current_mtime = stat.st_mtime
            current_size = stat.st_size
            prev = synced_map.get(rel_key)

            # Check if ignored by filter
            if self._is_session_ignored(file_path):
                ignored_count += 1
                if not prev or prev.get("mtime") != current_mtime or prev.get("size") != current_size:
                    synced_map[rel_key] = {
                        "mtime": current_mtime,
                        "size": current_size,
                        "ignored": True,
                    }
                continue

            if not prev or prev.get("mtime") != current_mtime or prev.get("size") != current_size:
                changed.append(file_path)

        if ignored_count > 0 and persist_ignored:
            save_sync_state(self.state_file, state)

        return sorted(changed, key=lambda f: f.stat().st_mtime if f.exists() else 0)

    def sync(self, dry_run: bool = False, max_batch_size: int = 50) -> Dict[str, Any]:
        """
        Executes sync of changed files to either remote instance or local database.
        """
        changed_files = self.scan_changed_files(persist_ignored=not dry_run)
        total_found = len(changed_files)

        if dry_run:
            return {
                "status": "dry_run",
                "changed_count": total_found,
                "files": [str(f.relative_to(self.projects_dir)) for f in changed_files[:20]],
            }

        if not changed_files:
            return {
                "status": "up_to_date",
                "changed_count": 0,
                "synced_count": 0,
            }

        state = load_sync_state(self.state_file)
        synced_map = state.setdefault("synced_files", {})

        synced_count = 0
        error_count = 0

        # Process in batches to keep archive payload manageable
        for i in range(0, len(changed_files), max_batch_size):
            batch = changed_files[i : i + max_batch_size]
            # Snapshot (mtime, size) BEFORE reading/uploading to prevent TOCTOU data loss (#73)
            pre_stats: Dict[Path, tuple[float, int]] = {}
            valid_batch: List[Path] = []
            for f in batch:
                try:
                    st = f.stat()
                    pre_stats[f] = (st.st_mtime, st.st_size)
                    valid_batch.append(f)
                except OSError:
                    continue
            if not valid_batch:
                continue

            if self.remote_url:
                with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp_zip:
                    tmp_zip_path = Path(tmp_zip.name)

                try:
                    with zipfile.ZipFile(tmp_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                        for f in valid_batch:
                            rel_name = str(f.relative_to(self.projects_dir))
                            zf.write(f, arcname=rel_name)

                    endpoint = f"{self.remote_url}/api/ingest"
                    resp = post_multipart_file(
                        endpoint,
                        tmp_zip_path,
                        form_fields={"provider": "claude_code"},
                        api_token=self.api_token,
                    )

                    status = resp.get("status")
                    if status == "success":
                        for f in valid_batch:
                            rel_key = str(f.relative_to(self.projects_dir))
                            mtime, size = pre_stats[f]
                            synced_map[rel_key] = {"mtime": mtime, "size": size}
                            synced_count += 1
                        save_sync_state(self.state_file, state)
                    elif status == "partial_conflict":
                        conflict_refs = {
                            str(c.get("external_ref") or "").strip()
                            for c in (resp.get("conflicts") or [])
                            if isinstance(c, dict) and str(c.get("external_ref") or "").strip()
                        }
                        if not conflict_refs:
                            error_count += len(valid_batch)
                        else:
                            batch_synced = 0
                            for f in valid_batch:
                                if f.stem in conflict_refs:
                                    logger.warning(
                                        "Conflitto append-only per sessione Claude Code '%s' (%s); saltata.",
                                        f.stem,
                                        f.name,
                                    )
                                    error_count += 1
                                else:
                                    rel_key = str(f.relative_to(self.projects_dir))
                                    mtime, size = pre_stats[f]
                                    synced_map[rel_key] = {"mtime": mtime, "size": size}
                                    synced_count += 1
                                    batch_synced += 1
                            if batch_synced > 0:
                                save_sync_state(self.state_file, state)
                    else:
                        error_count += len(valid_batch)
                except Exception as e:
                    logger.error(f"Errore durante l'invio del batch a {self.remote_url}: {e}")
                    error_count += len(valid_batch)
                finally:
                    tmp_zip_path.unlink(missing_ok=True)

            elif self.db:
                for f in valid_batch:
                    try:
                        ingest_source(f, self.db, provider="claude_code")
                        rel_key = str(f.relative_to(self.projects_dir))
                        mtime, size = pre_stats[f]
                        synced_map[rel_key] = {"mtime": mtime, "size": size}
                        synced_count += 1
                    except Exception as e:
                        logger.error(f"Errore durante l'ingest locale di {f}: {e}")
                        error_count += 1
                save_sync_state(self.state_file, state)
            else:
                raise ValueError("Né remote_url né db sono stati configurati per la sincronizzazione.")

        final_status = "success" if error_count == 0 else ("partial_error" if synced_count > 0 else "error")
        return {
            "status": final_status,
            "changed_count": total_found,
            "synced_count": synced_count,
            "error_count": error_count,
        }
