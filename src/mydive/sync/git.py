"""Git-based sync module: mirror memory/skills files into a private Git repository."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from ..proc import hidden_process_kwargs
from .base import SyncClient


def _mask_url(url: str) -> str:
    return re.sub(r"(://)[^/@]+@", r"\1***@", str(url or ""))


class GitSyncClient(SyncClient):
    name = "git"
    label = "Git-репозиторий (GitHub, GitLab, Gitea, локальный bare-репозиторий)"

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.repo_url = str(self.options.get("repo_url", "") or "").strip()
        repo_dir = str(self.options.get("repo_dir", ".mydive/sync-repo") or ".mydive/sync-repo").strip()
        self.repo_dir = self.resolve_path(repo_dir)
        self.remote = str(self.options.get("remote", "origin") or "origin").strip()
        self.branch = str(self.options.get("branch", "main") or "main").strip()
        self.remote_dir = str(self.options.get("remote_dir", "mydive") or "").strip().strip("/")
        self.user_name = str(self.options.get("user_name", "MyDive Sync") or "MyDive Sync")
        self.user_email = str(self.options.get("user_email", "mydive-sync@local") or "mydive-sync@local")
        self.timeout_s = float(self.options.get("timeout_s", 60) or 60)

    def _run(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        check: bool = True,
        text: bool = True,
    ) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd or self.repo_dir),
            capture_output=True,
            timeout=self.timeout_s,
            env=env,
            **({"text": True, "encoding": "utf-8", "errors": "replace"} if text else {"text": False}),
            **hidden_process_kwargs(),
        )
        if check and proc.returncode != 0:
            stderr = proc.stderr if text else proc.stderr.decode("utf-8", errors="replace")
            stdout = proc.stdout if text else proc.stdout.decode("utf-8", errors="replace")
            raise RuntimeError(
                f"git {' '.join(args)} failed (exit {proc.returncode}): {(stderr or stdout).strip()[:400]}"
            )
        return proc

    def _ensure_repo(self) -> None:
        if (self.repo_dir / ".git").exists():
            return
        if not self.repo_url:
            raise RuntimeError("sync.git.repo_url is not configured")
        self.repo_dir.parent.mkdir(parents=True, exist_ok=True)
        self._run(["clone", self.repo_url, str(self.repo_dir)], cwd=self.repo_dir.parent)
        self._run(["remote", "set-url", self.remote, self.repo_url], check=False)

    def _relative_path(self, doc: str) -> str:
        filename = self.document_filename(doc)
        if not self.remote_dir:
            return filename
        parts = [part for part in self.remote_dir.split("/") if part not in {"", "."}]
        if any(part == ".." for part in parts):
            raise ValueError("sync.git.remote_dir must not contain '..'")
        return "/".join([*parts, filename])

    def _fetch_remote(self) -> bool:
        proc = self._run(["fetch", self.remote, self.branch], check=False)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").lower()
            if "couldn't find remote ref" in err or "no such remote ref" in err:
                return False
            raise RuntimeError(f"git fetch failed: {(proc.stderr or proc.stdout).strip()[:400]}")
        ref = self._run(["rev-parse", "--verify", f"{self.remote}/{self.branch}"], check=False)
        return ref.returncode == 0

    def pull(self, doc: str) -> bytes | None:
        self._ensure_repo()
        if not self._fetch_remote():
            return None
        rel = self._relative_path(doc)
        proc = self._run(["show", f"{self.remote}/{self.branch}:{rel}"], check=False, text=False)
        if proc.returncode != 0:
            return None
        return proc.stdout

    def upload(self, doc: str, data: bytes) -> None:
        self._ensure_repo()
        has_remote_branch = self._fetch_remote()
        if has_remote_branch:
            self._run(["checkout", "-B", self.branch, f"{self.remote}/{self.branch}"])
        else:
            self._run(["checkout", "-B", self.branch])
        rel = self._relative_path(doc)
        target = self.repo_dir / Path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(data))
        self._run(["add", "--", rel])
        diff = self._run(["diff", "--cached", "--quiet"], check=False)
        if diff.returncode == 0:
            return
        self._run(
            [
                "-c",
                f"user.name={self.user_name}",
                "-c",
                f"user.email={self.user_email}",
                "commit",
                "-m",
                f"Update MyDive {self.document_filename(doc)}",
            ]
        )
        self._run(["push", self.remote, self.branch])

    def status(self) -> dict[str, Any]:
        info = super().status()
        info.update(
            {
                "repo_url": _mask_url(self.repo_url),
                "repo_dir": str(self.repo_dir),
                "remote": self.remote,
                "branch": self.branch,
                "remote_dir": self.remote_dir,
                "exists": (self.repo_dir / ".git").exists(),
            }
        )
        return info
