#!/usr/bin/env python3
"""
m4n Agent Valley — Extended v16/v18.6.1 Route Pack (`app_v16_routes.py`)
Provides all 10 extended agent, provider, inbox, and interactive PTY endpoints
with CORS headers so both headless Colab and Capacitor Android APK work cleanly:
  GET  /api/agents
  GET  /api/providers
  POST /api/agent/route
  POST /api/agent/takeover
  POST /api/agent/abort
  POST /api/inbox/ingest
  POST /api/pty/start
  POST /api/pty/input
  POST /api/pty/stop
  GET  /api/pty/stream
"""
import errno
import json
import os
import pathlib
import queue
import select
import signal
import subprocess
import threading
import time
import urllib.parse
import uuid

try:
    import pty as _pty_mod
except ImportError:
    _pty_mod = None


DEFAULT_AGENTS_STATE = {
    "save_agy_quota": False,
    "characters": {
        "shiranui": {
            "name": "Shiranui",
            "role": "Strategist & Planner",
            "primary": {"harness": "majorana", "provider": "nvidia-nim", "model": "nvidia/llama-3.3-nemotron-super-49b-v1.5"},
        },
        "musashi": {
            "name": "Musashi",
            "role": "Builder & Architect",
            "primary": {"harness": "majorana", "provider": "groq", "model": "groq:llama-3.3-70b-versatile"},
        },
        "hayabusa": {
            "name": "Hayabusa",
            "role": "Fast Coder & Patcher",
            "primary": {"harness": "majorana", "provider": "cerebras", "model": "cerebras:llama-3.3-70b"},
        },
        "kitsune": {
            "name": "Kitsune",
            "role": "Researcher & Scout",
            "primary": {"harness": "majorana", "provider": "gemini", "model": "gemini:gemini-2.5-flash"},
        },
        "ahri": {
            "name": "Ahri",
            "role": "Auditor & Quality Gate",
            "primary": {"harness": "majorana", "provider": "mistral", "model": "mistral:mistral-large-latest"},
        },
        "inkSpirit": {
            "name": "Ink Mai",
            "role": "Overseer & Supervisor",
            "primary": {"harness": "majorana", "provider": "gemini", "model": "gemini:gemini-2.5-flash"},
        },
    },
}

PROVIDER_ENV_MAP = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "nvidia-nim": ("NVIDIA_API_KEY", "NIM_API_KEY"),
    "groq": ("GROQ_API_KEY", "GROQAPITOKEN"),
    "cerebras": ("CEREBRAS_API_KEY", "CEREAPI"),
    "mistral": ("MISTRAL_API_KEY", "MISTRALAPI"),
    "huggingface": ("HF_TOKEN", "HFAPI", "HUGGINGFACE_API_KEY"),
    "cloudflare": ("CLOUDFLARE_API_TOKEN", "RESTAPI"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}


def _safe_task_id(raw: str) -> str:
    clean = "".join(c for c in str(raw or "active") if c.isalnum() or c in ("-", "_", "."))
    return clean.strip(".") or "active"


def _copy_default_agents() -> dict:
    return json.loads(json.dumps(DEFAULT_AGENTS_STATE))


class _PtySession:
    def __init__(self, pty_id: str, proc: subprocess.Popen, cwd: str, master_fd: int | None):
        self.pty_id = pty_id
        self.proc = proc
        self.cwd = cwd
        self.master_fd = master_fd
        self.out_q: queue.Queue[str] = queue.Queue(maxsize=500)
        self.closed = threading.Event()
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _enqueue(self, text: str):
        if not text:
            return
        try:
            self.out_q.put_nowait(text)
        except queue.Full:
            try:
                self.out_q.get_nowait()
                self.out_q.put_nowait(text)
            except Exception:
                pass

    def _pump(self):
        try:
            if self.master_fd is not None:
                while not self.closed.is_set():
                    try:
                        r, _, _ = select.select([self.master_fd], [], [], 0.25)
                    except (OSError, ValueError):
                        break
                    if r:
                        try:
                            chunk = os.read(self.master_fd, 4096)
                            if not chunk:
                                break
                            self._enqueue(chunk.decode("utf-8", errors="replace"))
                        except OSError as exc:
                            if exc.errno in (errno.EIO, errno.EBADF):
                                break
                            break
                    elif self.proc.poll() is not None:
                        break
            elif self.proc.stdout is not None:
                while not self.closed.is_set():
                    chunk = self.proc.stdout.read(1024)
                    if not chunk:
                        break
                    self._enqueue(chunk.decode("utf-8", errors="replace"))
        finally:
            self.closed.set()

    def write(self, data: str) -> int:
        raw = data.encode("utf-8", errors="replace")
        if self.master_fd is not None:
            return os.write(self.master_fd, raw)
        if self.proc.stdin is not None:
            self.proc.stdin.write(raw)
            self.proc.stdin.flush()
            return len(raw)
        return 0

    def stop(self):
        self.closed.set()
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass
        if self.master_fd is not None:
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = None


class V16Routes:
    """Handles the 10 extended v16/v18.6.1 routes with guaranteed CORS headers."""

    def __init__(self, cold_dir: str, hot_dir: str):
        self.cold_dir = pathlib.Path(cold_dir)
        self.hot_dir = pathlib.Path(hot_dir)
        self._lock = threading.Lock()
        self._ptys: dict[str, _PtySession] = {}

    def _send_cors(self, handler):
        if hasattr(handler, "_send_cors_headers"):
            handler._send_cors_headers()
        else:
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            handler.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With, X-Colab-Runtime-Proxy-Token")

    def _send_json(self, handler, payload: dict, code: int = 200):
        raw = json.dumps(payload).encode("utf-8")
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json")
        self._send_cors(handler)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    def _read_body(self, handler) -> dict:
        try:
            length = int(handler.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        try:
            raw = handler.rfile.read(min(length, 2_000_000))
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def _read_secrets(self) -> dict:
        p = self.cold_dir / "config" / "secrets.json"
        if not p.exists():
            return {}
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _agents_file(self) -> pathlib.Path:
        return self.cold_dir / "config" / "agents_routing.json"

    def _load_agents(self) -> dict:
        base = _copy_default_agents()
        fp = self._agents_file()
        if fp.exists():
            try:
                saved = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if "save_agy_quota" in saved:
                        base["save_agy_quota"] = bool(saved["save_agy_quota"])
                    if isinstance(saved.get("characters"), dict):
                        for k, v in saved["characters"].items():
                            if isinstance(v, dict):
                                base["characters"][k] = {**base["characters"].get(k, {}), **v}
            except Exception:
                pass
        return base

    def _save_agents(self, state: dict):
        fp = self._agents_file()
        fp.parent.mkdir(parents=True, exist_ok=True)
        tmp = fp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, fp)

    def _resolve_worktree(self, task_id: str) -> pathlib.Path:
        tid = _safe_task_id(task_id)
        wt = self.hot_dir / "wt" / tid
        if wt.exists() and wt.is_dir():
            return wt
        hot_repos = self.hot_dir / "repos"
        if hot_repos.exists():
            for child in sorted(hot_repos.iterdir()):
                if child.is_dir():
                    return child
        wt.mkdir(parents=True, exist_ok=True)
        return wt

    def _build_providers_payload(self) -> dict:
        sec = self._read_secrets()
        providers = {
            "agy": {"configured": True, "quota": {"ok": True, "mode": "ready"}},
            "local-l4": {"configured": True, "quota": {"ok": True, "mode": "local"}},
        }
        for prov, env_names in PROVIDER_ENV_MAP.items():
            configured = any(
                bool((os.environ.get(k, "") or str(sec.get(k, "") or "")).strip())
                for k in env_names
            )
            providers[prov] = {"configured": configured, "quota": {"ok": configured}}
        return {"ok": True, "providers": providers}

    def _start_pty(self, task_id: str, harness: str) -> dict:
        cwd = self._resolve_worktree(task_id)
        pty_id = f"pty-{uuid.uuid4().hex[:10]}"
        env = dict(os.environ)
        env.setdefault("TERM", "xterm-256color")
        env["VALLEY_TASK_ID"] = _safe_task_id(task_id)
        env["VALLEY_HARNESS"] = str(harness or "majorana")
        shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"

        master_fd = None
        if _pty_mod is not None:
            try:
                master_fd, slave_fd = _pty_mod.openpty()
                proc = subprocess.Popen(
                    [shell, "-i"],
                    cwd=str(cwd),
                    env=env,
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    close_fds=True,
                    start_new_session=True,
                )
                os.close(slave_fd)
            except Exception:
                if master_fd is not None:
                    try:
                        os.close(master_fd)
                    except OSError:
                        pass
                    master_fd = None
                proc = subprocess.Popen(
                    [shell],
                    cwd=str(cwd),
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        else:
            proc = subprocess.Popen(
                [shell],
                cwd=str(cwd),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

        sess = _PtySession(pty_id, proc, str(cwd), master_fd)
        with self._lock:
            self._ptys[pty_id] = sess
        return {"ok": True, "pty_id": pty_id, "pid": proc.pid, "cwd": str(cwd)}

    def handle_get(self, handler) -> bool:
        parsed = urllib.parse.urlparse(handler.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/agents":
            data = self._load_agents()
            self._send_json(handler, {"ok": True, **data})
            return True

        if path == "/api/providers":
            self._send_json(handler, self._build_providers_payload())
            return True

        if path == "/api/pty/stream":
            pty_id = (qs.get("pty_id") or [""])[0].strip()
            with self._lock:
                sess = self._ptys.get(pty_id)
            if not sess:
                self._send_json(handler, {"ok": False, "error": f"Unknown pty_id: {pty_id}"}, 404)
                return True
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            self._send_cors(handler)
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Connection", "keep-alive")
            handler.end_headers()
            try:
                while not sess.closed.is_set() or not sess.out_q.empty():
                    try:
                        chunk = sess.out_q.get(timeout=0.5)
                        payload = json.dumps({"pty_id": pty_id, "chunk": chunk})
                        handler.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                        handler.wfile.flush()
                    except queue.Empty:
                        handler.wfile.write(b": keepalive\n\n")
                        handler.wfile.flush()
            except Exception:
                pass
            return True

        return False

    def handle_post(self, handler) -> bool:
        parsed = urllib.parse.urlparse(handler.path)
        path = parsed.path

        if path == "/api/agent/route":
            body = self._read_body(handler)
            char_key = str(body.get("character") or "shiranui").strip()
            with self._lock:
                state = self._load_agents()
                if "save_agy_quota" in body:
                    state["save_agy_quota"] = bool(body.get("save_agy_quota"))
                entry = state["characters"].get(char_key) or {"name": char_key, "role": "Specialist", "primary": {}}
                primary = dict(entry.get("primary") or {})
                for field in ("harness", "provider", "model"):
                    if body.get(field):
                        primary[field] = str(body[field]).strip()
                entry["primary"] = primary
                state["characters"][char_key] = entry
                self._save_agents(state)
            self._send_json(handler, {"ok": True, "character": char_key, "agents": state})
            return True

        if path == "/api/agent/takeover":
            body = self._read_body(handler)
            task_id = _safe_task_id(body.get("task_id") or "active")
            rel_file = str(body.get("file_path") or "plan.md").lstrip("/")
            content = str(body.get("content") or "")
            wt = self._resolve_worktree(task_id).resolve()
            target = (wt / rel_file).resolve()
            if not target.is_relative_to(wt):
                self._send_json(handler, {"ok": False, "error": "file_path escapes worktree"}, 403)
                return True
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            self._send_json(handler, {"ok": True, "task_id": task_id, "file_path": rel_file, "bytes": len(content)})
            return True

        if path == "/api/agent/abort":
            body = self._read_body(handler)
            task_id = _safe_task_id(body.get("task_id") or "active")
            self.hot_dir.mkdir(parents=True, exist_ok=True)
            flag = self.hot_dir / f"abort_{task_id}.flag"
            flag.write_text(str(int(time.time())), encoding="utf-8")
            stopped = 0
            with self._lock:
                for pid, sess in list(self._ptys.items()):
                    sess.stop()
                    self._ptys.pop(pid, None)
                    stopped += 1
            self._send_json(handler, {"ok": True, "task_id": task_id, "status": "BLOCKED", "ptys_stopped": stopped})
            return True

        if path == "/api/inbox/ingest":
            body = self._read_body(handler)
            task_id = _safe_task_id(body.get("task_id") or "active")
            inbox_dir = self.cold_dir / "inbox"
            inbox_dir.mkdir(parents=True, exist_ok=True)
            candidate = inbox_dir / "latest_plan.md"
            if not candidate.exists():
                mds = sorted(inbox_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
                candidate = mds[0] if mds else candidate
            if candidate.exists():
                content = candidate.read_text(encoding="utf-8", errors="replace")
                source = str(candidate)
            else:
                content = "# Seed Plan\n(No file in inbox yet — upload or write a plan here.)\n"
                source = str(candidate)
            wt = self._resolve_worktree(task_id)
            (wt / "plan.md").write_text(content, encoding="utf-8")
            self._send_json(handler, {"ok": True, "task_id": task_id, "source": source, "content": content})
            return True

        if path == "/api/pty/start":
            body = self._read_body(handler)
            task_id = str(body.get("task_id") or "active")
            harness = str(body.get("harness") or "majorana")
            res = self._start_pty(task_id, harness)
            self._send_json(handler, res)
            return True

        if path == "/api/pty/input":
            body = self._read_body(handler)
            pty_id = str(body.get("pty_id") or "").strip()
            data = str(body.get("data") or "")
            with self._lock:
                sess = self._ptys.get(pty_id)
            if not sess:
                self._send_json(handler, {"ok": False, "error": f"Unknown pty_id: {pty_id}"}, 404)
                return True
            written = sess.write(data)
            self._send_json(handler, {"ok": True, "pty_id": pty_id, "bytes": written})
            return True

        if path == "/api/pty/stop":
            body = self._read_body(handler)
            pty_id = str(body.get("pty_id") or "").strip()
            with self._lock:
                sess = self._ptys.pop(pty_id, None)
            if sess:
                sess.stop()
            self._send_json(handler, {"ok": True, "pty_id": pty_id, "stopped": bool(sess)})
            return True

        return False
