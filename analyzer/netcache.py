"""Мережеві дані для етапу 2 з дисковим кешем (без api.github.com).

- RawCache: файли з raw.githubusercontent.com/<owner>/<repo>/<ref>/<path>.
  Кеш: <dir>/raw/<owner>/<repo>/<ref>/<path>; 404 -> негативний запис.
  Журнал: <dir>/index.jsonl (url, status, sha256, bytes, fetched_at) — дата знімка.
- GitRepos: bare-репозиторії <dir>/git-commits/<owner>__<repo>.git (`--depth=1 --filter=blob:none`:
  лише дерева коміту релізу, для `ls-tree`) і <dir>/git-refs/ (`--filter=tree:0`: лише коміти
  всіх гілок і тегів, для `branch/tag --contains`).

Для тегів і гілок вміст — на дату завантаження, не на дату релізу (обмеження; дата в index.jsonl).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

RAW = "https://raw.githubusercontent.com"
UA = "phd-stand-analyzer/0.2 (+https://github.com/qeqoos/phd-stand)"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class RawCache:
    """get(owner, repo, ref, path) -> str | None (None = 404 / помилка; статус у .last_status)."""

    def __init__(self, root: Path | None, offline: bool = False, timeout: int = 30, retries: int = 3):
        self.root = Path(root) if root else None
        self.offline = offline
        self.timeout = timeout
        self.retries = retries
        self.lock = threading.Lock()
        self.mem: dict[str, tuple[str, str | None]] = {}  # key -> (status, text)
        self.stats = {"hit": 0, "fetch": 0, "not_found": 0, "error": 0}
        self.index = {}
        if self.root:
            (self.root / "raw").mkdir(parents=True, exist_ok=True)
            idx = self.root / "index.jsonl"
            if idx.exists():
                for line in idx.read_text().splitlines():
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    self.index[rec["key"]] = rec

    @staticmethod
    def key(owner, repo, ref, path) -> str:
        return f"{owner.lower()}/{repo.lower()}/{ref}/{path.lstrip('/')}"

    def _file(self, key: str) -> Path:
        # ref може містити '/', шлях — теж; '..' не допускаємо
        safe = "/".join(p if p not in ("", ".", "..") else "_" for p in key.split("/"))
        return self.root / "raw" / safe

    def _record(self, key, url, status, data: bytes | None):
        rec = {"key": key, "url": url, "status": status, "fetched_at": now_iso()}
        if data is not None:
            rec.update(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
        self.index[key] = rec
        if self.root:
            with open(self.root / "index.jsonl", "a") as f:
                f.write(json.dumps(rec) + "\n")

    def status(self, owner, repo, ref, path) -> str:
        k = self.key(owner, repo, ref, path)
        return self.mem.get(k, (self.index.get(k, {}).get("status", ""), None))[0]

    def fetched_at(self, owner, repo, ref, path) -> str:
        return self.index.get(self.key(owner, repo, ref, path), {}).get("fetched_at", "")

    def get(self, owner, repo, ref, path) -> str | None:
        k = self.key(owner, repo, ref, path)
        with self.lock:
            if k in self.mem:
                self.stats["hit"] += 1
                return self.mem[k][1]
        rec = self.index.get(k)
        if rec and self.root:
            if rec["status"] == "ok" and self._file(k).exists():
                text = self._file(k).read_bytes().decode("utf-8", "replace")
                return self._remember(k, "ok", text, hit=True)
            if rec["status"] == "not_found":
                return self._remember(k, "not_found", None, hit=True)
        if self.offline:
            return self._remember(k, "offline", None)
        url = f"{RAW}/{owner}/{repo}/{urllib.parse.quote(ref, safe='/')}/{urllib.parse.quote(path.lstrip('/'), safe='/')}"
        status, data = "error", None
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = r.read()
                status = "ok"
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    status = "not_found"
                    break
                status = f"http_{e.code}"
                if e.code not in (429, 500, 502, 503, 504):
                    break
            except Exception as e:  # noqa: BLE001
                status = "error:" + type(e).__name__
            time.sleep(1.5 * (attempt + 1))
        with self.lock:
            self.stats["fetch"] += 1
            if status == "not_found":
                self.stats["not_found"] += 1
            elif status != "ok":
                self.stats["error"] += 1
            if status in ("ok", "not_found"):  # помилки не кешуємо на диск — повториться наступного разу
                if status == "ok" and self.root:
                    f = self._file(k)
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(data)
                self._record(k, url, status, data)
        return self._remember(k, status, data.decode("utf-8", "replace") if data is not None else None)

    def _remember(self, k, status, text, hit=False):
        with self.lock:
            self.mem[k] = (status, text)
            if hit:
                self.stats["hit"] += 1
        return text

    def snapshot_range(self) -> dict:
        ts = sorted(r["fetched_at"] for r in self.index.values() if r.get("fetched_at"))
        return {"first": ts[0] if ts else None, "last": ts[-1] if ts else None, "entries": len(ts)}


class FakeRaw(RawCache):
    """Для тестів: словник {(owner/repo/ref/path): text}."""

    def __init__(self, files: dict):
        super().__init__(None)
        self.files = dict(files)
        self.calls = []

    def get(self, owner, repo, ref, path):
        k = f"{owner}/{repo}/{ref}/{path}"
        self.calls.append(k)
        for kk, v in self.files.items():
            if kk.lower() == k.lower():
                self.mem[self.key(owner, repo, ref, path)] = ("ok", v)
                return v
        self.mem[self.key(owner, repo, ref, path)] = ("not_found", None)
        return None


# --------------------------------------------------------------------------- git

GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"}


def git(args: list, cwd: Path | None = None, timeout: int = 120):
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, env=GIT_ENV)
        return p.returncode, p.stdout, p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)[:200]


class GitRepos:
    """Bare-клони з partial clone filter. Блокування на репозиторій (потоки)."""

    def __init__(self, root: Path, sub: str = "git", filt: str = "blob:none"):
        # sub: окремі каталоги для shallow-клонів (коміт релізу) і повних refs (--contains).
        # filt: blob:none — дерева коміту без вмісту файлів (ls-tree без лінивих догрузок;
        # з tree:0 ліниве завантаження дерева тягне весь знімок: pnpm/pnpm ~40 МБ проти 0,5 МБ)
        self.root = Path(root) / sub
        self.filt = filt
        self.root.mkdir(parents=True, exist_ok=True)
        self.locks: dict[str, threading.Lock] = {}
        self.glock = threading.Lock()

    def _lock(self, name):
        with self.glock:
            return self.locks.setdefault(name, threading.Lock())

    def path(self, owner, repo) -> Path:
        return self.root / f"{owner.lower()}__{repo.lower()}.git"

    def ensure(self, owner, repo) -> Path | None:
        d = self.path(owner, repo)
        if (d / "HEAD").exists():
            return d
        rc, _, err = git(["init", "-q", "--bare", str(d)])
        if rc:
            return None
        git(["remote", "add", "origin", f"https://github.com/{owner}/{repo}"], cwd=d)
        git(["config", "remote.origin.promisor", "true"], cwd=d)
        git(["config", "remote.origin.partialclonefilter", self.filt], cwd=d)
        return d

    def fetch_commit(self, owner, repo, sha, timeout=180) -> str:
        """Коміт за SHA (без історії, без дерев). -> 'ok' | помилка."""
        with self._lock(f"{owner}/{repo}"):
            d = self.ensure(owner, repo)
            if d is None:
                return "init_failed"
            rc, _, _ = git(["cat-file", "-e", f"{sha}^{{commit}}"], cwd=d)
            if rc == 0:
                return "ok"
            rc, _, err = git(["fetch", "-q", "--depth=1", f"--filter={self.filt}", "origin", sha], cwd=d, timeout=timeout)
            return "ok" if rc == 0 else ("not_found" if "not our ref" in err or "couldn't find" in err.lower()
                                          else "error:" + err[:120])

    def ls_tree(self, owner, repo, sha, path: str) -> tuple[str, list]:
        """Файли в каталозі `path` на коміті -> (status, [(mode, type, name)])."""
        st = self.fetch_commit(owner, repo, sha)
        if st != "ok":
            return st, []
        d = self.path(owner, repo)
        with self._lock(f"{owner}/{repo}"):
            rc, out, err = git(["ls-tree", sha, path.rstrip("/") + "/"], cwd=d, timeout=180)
        if rc:
            return "error:" + err[:120], []
        res = []
        for line in out.splitlines():
            meta, _, name = line.partition("\t")
            mode, typ, _ = meta.split()
            res.append((mode, typ, name))
        return "ok", res

    def fetch_refs(self, owner, repo, timeout=300) -> str:
        """Усі гілки й теги (лише коміти, без дерев) — для --contains."""
        with self._lock(f"{owner}/{repo}"):
            d = self.ensure(owner, repo)
            if d is None:
                return "init_failed"
            rc, _, err = git(["fetch", "-q", f"--filter={self.filt}", "--no-tags", "origin",
                              "+refs/heads/*:refs/remotes/origin/*", "+refs/tags/*:refs/tags/*"],
                             cwd=d, timeout=timeout)
            return "ok" if rc == 0 else "error:" + err[:160]

    def contains(self, owner, repo, sha) -> dict:
        """Чи досяжний коміт з гілок / тегів. Викликати після fetch_refs."""
        d = self.path(owner, repo)
        with self._lock(f"{owner}/{repo}"):
            present = git(["cat-file", "-e", f"{sha}^{{commit}}"], cwd=d)[0] == 0
            br = tg = []
            if present:
                br = git(["branch", "-r", "--contains", sha, "--format=%(refname:short)"], cwd=d, timeout=300)[1].split()
                tg = git(["tag", "--contains", sha], cwd=d, timeout=300)[1].split()
        return {"present_after_refs": present, "branches": br, "tags": tg}
