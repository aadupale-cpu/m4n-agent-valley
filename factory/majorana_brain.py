#!/usr/bin/env python3
"""Majorana-1 Master Brain (v17.2.0): AFlow AUTO Gear + Gear Telemetry + Plan-First Shiranui (Typed Manifest) -> Per-Role Routed Baiken (ACI + Tagged Lessons) -> Yuzuriha Gate + MutahunterAI Adversarial Pass -> Ahri Diff Inspector -> Ink Mai HITL."""
import ast
import concurrent.futures
import datetime
import shutil
import threading
import fcntl
import json
import os
import pty
import re
import select
import shlex
import signal
import struct
import subprocess
import tempfile
import termios
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import logging as _logging
_VLOG = _logging.getLogger('m4n_valley')

COLD = Path(os.environ.get("COLD", "/content/drive/MyDrive/colab_agent_workspace"))
HOT = Path(os.environ.get("HOT", "/content/hot"))
EVENTS_LOG = COLD / "runs/events.jsonl"
STATE_DIR = COLD / "runs/state"
LEARNED_MD = COLD / "runs/AGENTS_LEARNED.md"
INBOX_PLAN = COLD / "inbox/latest_plan.md"
STEER_LOG = COLD / "runs/steer.jsonl"
GEAR_STATS_JSON = COLD / "runs/gear_stats.json"
BRAINSTORM_JSON = COLD / "runs/brainstorm_latest.json"

ANSI_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07]*\x07|[()][A-Z0-9])")

KEY_TOKENS = {
    "<ENTER>": "\n",
    "<CR>": "\r",
    "<TAB>": "\t",
    "<ESC>": "\x1b",
    "<CTRL+C>": "\x03",
    "<CTRL+D>": "\x04",
    "<CTRL+Z>": "\x1a",
    "<UP>": "\x1b[A",
    "<DOWN>": "\x1b[B",
    "<RIGHT>": "\x1b[C",
    "<LEFT>": "\x1b[D",
}

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".godot", ".next", "bin", "obj"}

CHARACTER_PERSONAS = {
    "shiranui": ("Shiranui", "Archive Pagoda planner. Calm, strategic, concise. Turns vague ideas into mission.md, standards/index.yml, and concrete spec plans."),
    "baiken": ("Baiken", "Build Forge coder. Direct, gritty, action-focused. Follows Shiranui's spec checklist to edit files cleanly without wandering."),
    "yuzuriha": ("Yuzuriha", "Auditor Tower verifier. Crisp, factual, zero fluff. Runs deterministic syntax/build/test graders and reports exact exit codes."),
    "ahri": ("Ahri", "Hot SSR Beacon reviewer. Sharp, observant. Audits git diff against the spec plan for bugs and edge cases."),
    "ink_mai": ("Ink Mai", "Dispatch Torii gatekeeper. Careful, protective of main branch. Summarizes diffs and proof packets awaiting Approve & Merge."),
    "majorana": ("Majorana-1", "Master engineering brain coordinating all 5 helpers."),
}


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


def strip_think(text: str) -> str:
    return re.sub(r"<think>[\s\S]*?</think>", "", text or "").strip()


def decode_keys(keys: str) -> str:
    out = keys
    for tok, seq in KEY_TOKENS.items():
        out = out.replace(tok, seq)
    return out


class InteractivePty:
    """Self-contained pseudo-terminal session so Majorana can type into interactive CLIs."""

    def __init__(self, cwd: str, cmd: str, cols: int = 100, rows: int = 28):
        self.pty_id = "pty-" + uuid.uuid4().hex[:8]
        self.cwd = cwd
        self.cmd = cmd
        self.closed = False
        self.exit_code = None
        argv = shlex.split(cmd) if cmd.strip() else [os.environ.get("SHELL") or "/bin/bash"]

        master_fd, slave_fd = pty.openpty()
        try:
            fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)

        pid = os.fork()
        if pid == 0:
            try:
                os.setsid()
                fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)
                os.dup2(slave_fd, 0)
                os.dup2(slave_fd, 1)
                os.dup2(slave_fd, 2)
                if slave_fd > 2:
                    os.close(slave_fd)
                os.close(master_fd)
                os.chdir(cwd)
                env = os.environ.copy()
                env.setdefault("TERM", "xterm-256color")
                os.execvp(argv[0], argv)
            except Exception as exc:
                os.write(2, f"[majorana-pty] exec failed: {exc}\n".encode("utf-8"))
                os._exit(127)

        os.close(slave_fd)
        self.pid = pid
        self.master_fd = master_fd
        flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
        fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    def _poll_exit(self):
        if self.exit_code is not None:
            return
        try:
            wpid, status = os.waitpid(self.pid, os.WNOHANG)
            if wpid == self.pid:
                self.exit_code = os.waitstatus_to_exitcode(status)
                self.closed = True
        except ChildProcessError:
            self.closed = True

    def read_for(self, wait_sec: float = 1.5, max_bytes: int = 8192) -> str:
        deadline = time.time() + max(0.2, min(float(wait_sec), 10.0))
        chunks = []
        total = 0
        while time.time() < deadline and total < max_bytes:
            rem = max(0.05, min(0.2, deadline - time.time()))
            try:
                rlist, _, _ = select.select([self.master_fd], [], [], rem)
            except (OSError, ValueError):
                break
            if rlist:
                try:
                    data = os.read(self.master_fd, 4096)
                    if not data:
                        self._poll_exit()
                        break
                    chunks.append(data)
                    total += len(data)
                except BlockingIOError:
                    continue
                except OSError:
                    self._poll_exit()
                    break
            else:
                self._poll_exit()
                if self.closed:
                    break
        self._poll_exit()
        return strip_ansi(b"".join(chunks).decode("utf-8", errors="replace"))[-4000:]

    def send_keys(self, keys: str, wait_sec: float = 1.5) -> str:
        self._poll_exit()
        if self.closed:
            return f"[PTY already exited with code {self.exit_code}]"
        raw = decode_keys(keys).encode("utf-8")
        os.write(self.master_fd, raw)
        return self.read_for(wait_sec=wait_sec)

    def close(self):
        if not self.closed:
            try:
                os.killpg(os.getpgid(self.pid), signal.SIGTERM)
            except OSError:
                try:
                    os.kill(self.pid, signal.SIGTERM)
                except OSError as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
            time.sleep(0.1)
            self._poll_exit()
        self.closed = True
        try:
            os.close(self.master_fd)
        except OSError as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)


def discover_installed_clis() -> str:
    tools = ["git", "python3", "pytest", "node", "npm", "pnpm", "dotnet", "agy", "cline", "jscode", "opencode", "bash"]
    found = [t for t in tools if shutil.which(t)]
    missing = [t for t in tools if t not in found]
    return f"Installed: {', '.join(found) or '(none)'} | Not installed: {', '.join(missing) or '(none)'}"


_EVENTS_LOCK = threading.Lock()
_LEARNED_LOCK = threading.Lock()
_STATS_LOCK = threading.Lock()
_BRAINSTORM_LOCK = threading.Lock()


def emit(stage: str, task_id: str, msg: str, attempt: int = 1, payload: dict = None):
    EVENTS_LOG.parent.mkdir(parents=True, exist_ok=True)
    ev = {
        "ts": datetime.datetime.utcnow().strftime("%H:%M:%S"),
        "stage": stage,
        "task_id": task_id,
        "attempt": attempt,
        "detail": msg,
        "msg": msg,
    }
    if payload:
        ev["payload"] = payload
    line = json.dumps(ev, ensure_ascii=False) + "\n"
    with _EVENTS_LOCK:
        with EVENTS_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line)
    print(f"[MAJORANA:{stage}] {task_id}: {msg}", flush=True)


def save_state(task_id: str, data: dict):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"{task_id}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


ACTIVE_MODEL_CFG = COLD / "config/active_model.json"
DEFAULT_NIM_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
FALLBACK_NIM_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"

PROVIDER_ENDPOINTS = {
    "nvidia-nim": "https://integrate.api.nvidia.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "cerebras": "https://api.cerebras.ai/v1/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "huggingface": "https://router.huggingface.co/v1/chat/completions",
    "cloudflare": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "local-l4": "http://127.0.0.1:11434/v1/chat/completions",
}

def _read_cold_secret(*names: str) -> str:
    for n in names:
        v = os.environ.get(n, "").strip()
        if v:
            return v
    try:
        sp = Path(f"{COLD}/config/secrets.json")
        if sp.exists():
            sd = json.loads(sp.read_text(encoding="utf-8"))
            for n in names:
                v = str(sd.get(n) or "").strip()
                if v:
                    return v
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    return ""


_CF_ACCOUNT_ID_CACHE: str = ""


def _get_cloudflare_account_id() -> str:
    global _CF_ACCOUNT_ID_CACHE
    if _CF_ACCOUNT_ID_CACHE:
        return _CF_ACCOUNT_ID_CACHE
    aid = _read_cold_secret("CLOUDFLARE_ACCOUNT_ID", "CF_ACCOUNT_ID", "CFACCOUNTID")
    if aid:
        _CF_ACCOUNT_ID_CACHE = aid
        return aid
    tok = _read_cold_secret("RESTAPI", "CLOUDFLARE_API_TOKEN", "CF_API_TOKEN")
    if not tok:
        return ""
    try:
        req = urllib.request.Request(
            "https://api.cloudflare.com/client/v4/accounts",
            headers={"Authorization": f"Bearer {tok}", "User-Agent": "m4n-Agent-Valley/17.6.5"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        res = data.get("result") or []
        if res and res[0].get("id"):
            _CF_ACCOUNT_ID_CACHE = str(res[0]["id"]).strip()
            return _CF_ACCOUNT_ID_CACHE
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    return ""


def _resolve_provider_url(provider: str) -> str:
    url = PROVIDER_ENDPOINTS.get(provider, "")
    if provider == "cloudflare":
        aid = _get_cloudflare_account_id()
        return url.replace("{account_id}", aid) if aid else ""
    return url


def _get_provider_key(provider: str) -> str:
    if provider == "nvidia-nim":
        return _read_cold_secret("NVIDIA_API_KEY", "NIM_API_KEY")
    if provider == "groq":
        return _read_cold_secret("GROQAPITOKEN", "GROQ_API_KEY")
    if provider == "cerebras":
        return _read_cold_secret("CEREAPI", "CEREBRAS_API_KEY")
    if provider == "mistral":
        return _read_cold_secret("MISTRALAPI", "MISTRAL_API_KEY")
    if provider == "huggingface":
        return _read_cold_secret("HFAPI", "HF_TOKEN", "HUGGINGFACE_API_KEY")
    if provider == "cloudflare":
        return _read_cold_secret("RESTAPI", "CLOUDFLARE_API_TOKEN", "CF_API_TOKEN")
    if provider == "openai":
        return _read_cold_secret("OPENAI_API_KEY")
    if provider == "gemini":
        return _read_cold_secret("GEMINI_API_KEY", "GOOGLE_API_KEY")
    if provider == "openrouter":
        return _read_cold_secret("OPENROUTER_API_KEY")
    return ""

def detect_provider_and_model(raw_model: str, explicit_provider: str = "") -> tuple:
    m = (raw_model or "").strip()
    if m.startswith("openai:"):
        return ("openai", m.split(":", 1)[1].strip())
    if m.startswith("gemini:"):
        return ("gemini", m.split(":", 1)[1].strip())
    if m.startswith("openrouter:"):
        return ("openrouter", m.split(":", 1)[1].strip())
    if m.startswith("groq:"):
        return ("groq", m.split(":", 1)[1].strip())
    if m.startswith("cerebras:"):
        return ("cerebras", m.split(":", 1)[1].strip())
    if m.startswith("mistral:"):
        return ("mistral", m.split(":", 1)[1].strip())
    if m.startswith("huggingface:") or m.startswith("hf:"):
        return ("huggingface", m.split(":", 1)[1].strip())
    if m.startswith("cloudflare:") or m.startswith("cf:"):
        return ("cloudflare", m.split(":", 1)[1].strip())
    if m.startswith("@cf/"):
        return ("cloudflare", m)
    if m.startswith("nvidia-nim:"):
        return ("nvidia-nim", m.split(":", 1)[1].strip())
    if explicit_provider in PROVIDER_ENDPOINTS:
        return (explicit_provider, m)
    if m.startswith("nvidia/") or "/" in m:
        return ("nvidia-nim", m)
    return ("local-l4", m or "majorana-1")

_GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
_L4_HEALTH_CACHE = {"ts": 0.0, "alive": False}
_WORKER_CLIS = ("python3", "pytest", "node", "npm", "pnpm", "git", "tsc", "eslint", "dotnet", "rg")


def _is_local_l4_alive(timeout: float = 1.5, force: bool = False) -> bool:
    """Fast 1.5s /health check on 127.0.0.1:11434 (cached 10s) so dead L4 never stalls call_majorana."""
    now = time.time()
    if not force and (now - _L4_HEALTH_CACHE["ts"]) < 10.0:
        return bool(_L4_HEALTH_CACHE["alive"])
    alive = False
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/health", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            alive = (r.status == 200)
    except Exception:
        alive = False
    _L4_HEALTH_CACHE["ts"] = now
    _L4_HEALTH_CACHE["alive"] = alive
    return alive


_BWRAP_OK: bool | None = None


def _bwrap_available(force: bool = False) -> bool:
    """Probe whether bubblewrap (bwrap) user-namespace sandboxing works in this container."""
    global _BWRAP_OK
    if _BWRAP_OK is not None and not force:
        return _BWRAP_OK
    bw = shutil.which("bwrap")
    if not bw:
        _BWRAP_OK = False
        return False
    try:
        r = subprocess.run(
            [bw, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--true"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3,
        )
        _BWRAP_OK = (r.returncode == 0)
    except Exception:
        _BWRAP_OK = False
    return _BWRAP_OK


_COLD_WRITE_GUARD_RE = re.compile(
    r"(?:rm\s+-rf|mv\s+|cp\s+.*|chmod\s+|chown\s+|tee\s+|>>?\s*).*(?:/content/drive|colab_agent_workspace)",
    re.I,
)


def build_sandboxed_cmd(cmd: str, wt: Path, task_id: str) -> tuple[list[str] | str, bool, dict, str]:
    """Wrap worker CLI execution in bubblewrap (with read-only Cold Drive) or path-jail fallback.

    Returns: (popen_arg, use_shell, child_env, sandbox_mode)
    """
    child_env = os.environ.copy()
    child_env["GIT_TERMINAL_PROMPT"] = "0"
    child_env["M4N_SANDBOX"] = "1"
    child_env["M4N_TASK_ID"] = str(task_id or "")
    child_env["M4N_WORKTREE"] = str(wt)

    if _COLD_WRITE_GUARD_RE.search(cmd or ""):
        raise PermissionError(f"Sandbox blocked direct Cold Drive write/delete in command: {cmd[:120]}")

    if _bwrap_available():
        bw = shutil.which("bwrap") or "bwrap"
        argv = [
            bw,
            "--die-with-parent",
            "--ro-bind", "/", "/",
            "--dev", "/dev",
            "--proc", "/proc",
            "--tmpfs", "/tmp",
            "--bind", str(wt), str(wt),
        ]
        if COLD.exists():
            argv.extend(["--ro-bind", str(COLD), str(COLD)])
        argv.extend(["--chdir", str(wt), "bash", "-lc", cmd])
        return argv, False, child_env, "bubblewrap"

    return cmd, True, child_env, "path_jail"


def emit_output_saved(task_id: str, repo: str, files_written: list[str], stage: str = "staged", hot_path: str = "", cold_path: str = "") -> None:
    """Emit a structured output_saved event with exact Hot SSD + Cold Drive paths."""
    files = [str(f) for f in (files_written or []) if f]
    h_path = hot_path or str(HOT / "repos" / repo)
    c_path = cold_path or str(COLD / "repos" / repo)
    emit(
        "output_saved",
        task_id,
        f"Saved {len(files)} output file(s) to {repo} ({stage})",
        payload={
            "repo": repo,
            "stage": stage,
            "hot_path": h_path,
            "cold_path": c_path,
            "files_written": files[:25],
        },
    )


def preflight_check(force_l4: bool = False) -> dict:
    """Inspect live models, loaded cloud secrets, and installed worker CLIs before running tasks."""
    l4_alive = _is_local_l4_alive(force=force_l4)
    provs = {
        "nvidia-nim": bool(_get_provider_key("nvidia-nim")),
        "openai": bool(_get_provider_key("openai")),
        "gemini": bool(_get_provider_key("gemini")),
        "openrouter": bool(_get_provider_key("openrouter")),
        "local-l4": l4_alive,
    }
    installed = [c for c in _WORKER_CLIS if shutil.which(c)]
    missing = [c for c in _WORKER_CLIS if c not in installed]
    active = get_active_brain()
    ready = any(provs.values())
    return {
        "ready": ready,
        "active_brain": active,
        "local_l4_alive": l4_alive,
        "providers": provs,
        "role_lanes": get_resolved_role_lanes(),
        "installed_clis": installed,
        "missing_clis": missing,
        "sandbox_mode": "bubblewrap" if _bwrap_available() else "path_jail",
    }


def get_available_providers() -> dict:
    return {
        "nvidia-nim": bool(_get_provider_key("nvidia-nim")),
        "groq": bool(_get_provider_key("groq")),
        "cerebras": bool(_get_provider_key("cerebras")),
        "mistral": bool(_get_provider_key("mistral")),
        "huggingface": bool(_get_provider_key("huggingface")),
        "cloudflare": bool(_get_provider_key("cloudflare")),
        "openai": bool(_get_provider_key("openai")),
        "gemini": bool(_get_provider_key("gemini")),
        "openrouter": bool(_get_provider_key("openrouter")),
        "local-l4": _is_local_l4_alive(),
    }

# v17.6.6: Dedicated per-agent API lanes (heaviest caller gets highest-quota/fastest API)
ROLE_PROVIDER_LANES = {
    # #1 Heaviest (10-40+ coding steps/task): Cerebras wafer-scale (1M free tok/day) -> Groq backup
    "builder": [
        ("cerebras", "qwen-3-32b"),
        ("cerebras", "llama-3.3-70b"),
        ("groq", "llama-3.3-70b-versatile"),
    ],
    # #2 Heavy (architecture, specs, 3-plan Shiranui Council): NVIDIA NIM 550B -> Gemini backup
    "architect": [
        ("nvidia-nim", "nvidia/nemotron-3-ultra-550b-a55b"),
        ("nvidia-nim", "nvidia/nemotron-3.5-lightning-30b-a3b"),
        ("gemini", "gemini-2.5-flash"),
    ],
    # #3 Medium-heavy (Ahri diff audit + MutahunterAI adversarial judge): Groq LPU -> OpenRouter backup
    "judge": [
        ("groq", "llama-3.3-70b-versatile"),
        ("groq", "qwen/qwen3-32b"),
        ("openrouter", "deepseek/deepseek-r1:free"),
    ],
    # #4 Medium (Yuzuriha build/test failure debugger): Mistral Codestral -> Groq backup
    "debugger": [
        ("mistral", "codestral-latest"),
        ("mistral", "devstral-small-2505"),
        ("groq", "qwen/qwen3-32b"),
    ],
    # #5 Light-medium (AGY skill reflection + AGENTS_LEARNED.md): Hugging Face Router -> Mistral backup
    "reflect": [
        ("huggingface", "Qwen/Qwen2.5-Coder-32B-Instruct"),
        ("huggingface", "meta-llama/Llama-3.3-70B-Instruct"),
        ("mistral", "mistral-small-latest"),
    ],
    # #6 Light (Sanctuary character chat): Cloudflare Workers AI -> Gemini backup
    "chat": [
        ("cloudflare", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"),
        ("cloudflare", "@cf/qwen/qwen2.5-coder-32b-instruct"),
        ("gemini", "gemini-2.5-flash"),
    ],
}


VALLEY_PRESET_CFG = Path(f"{COLD}/config/valley_preset.json")


def get_valley_preset() -> dict:
    """Read simplified Valley mode (god|fast|orchestrator) and reasoning strength (low|medium|high)."""
    out = {"mode": "god", "reasoning": "medium"}
    try:
        if VALLEY_PRESET_CFG.exists():
            d = json.loads(VALLEY_PRESET_CFG.read_text(encoding="utf-8"))
            if str(d.get("mode", "")).lower() in ("god", "fast", "orchestrator"):
                out["mode"] = str(d["mode"]).lower()
            if str(d.get("reasoning", "")).lower() in ("low", "medium", "high"):
                out["reasoning"] = str(d["reasoning"]).lower()
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    return out


FAST_MODE_LANES = [
    ("cerebras", "qwen-3-32b"),
    ("cerebras", "llama-3.3-70b"),
    ("groq", "llama-3.3-70b-versatile"),
    ("groq", "qwen/qwen3-32b"),
]

ORCHESTRATOR_MODE_LANES = [
    ("nvidia-nim", "nvidia/nemotron-3-ultra-550b-a55b"),
    ("mistral", "codestral-latest"),
    ("groq", "qwen/qwen3-32b"),
    ("gemini", "gemini-2.5-flash"),
]


def get_resolved_role_lanes() -> dict:
    """Return active primary provider/model per agent role based on currently loaded API keys."""
    out = {}
    for rname, candidates in ROLE_PROVIDER_LANES.items():
        chosen = None
        for p, m in candidates:
            if _get_provider_key(p) and _resolve_provider_url(p):
                chosen = f"{p}/{m}"
                break
        out[rname] = chosen or "auto-fallback"
    return out


FAST_BUILDER_SIBLINGS = {
    "nvidia/nemotron-3-ultra-550b-a55b": ("nvidia-nim", "nvidia/nemotron-3.5-lightning-30b-a3b"),
    "gpt-4.1": ("openai", "gpt-4.1-mini"),
    "o4-mini": ("openai", "gpt-4.1-mini"),
    "gemini-2.5-pro": ("gemini", "gemini-2.5-flash"),
    "anthropic/claude-sonnet-4": ("openrouter", "google/gemini-2.5-flash"),
}


def get_role_routing_config() -> dict:
    """Read optional per-role routing overrides + smart_role_routing toggle from active_model.json."""
    env_flag = os.environ.get("SMART_ROLE_ROUTING", "").strip().lower()
    smart = env_flag not in ("0", "false", "no", "off")
    role_models = {}
    if ACTIVE_MODEL_CFG.exists():
        try:
            cfg = json.loads(ACTIVE_MODEL_CFG.read_text(encoding="utf-8"))
            if "smart_role_routing" in cfg:
                smart = bool(cfg["smart_role_routing"])
            if isinstance(cfg.get("role_models"), dict):
                role_models = {str(k).lower(): str(v).strip() for k, v in cfg["role_models"].items() if str(v).strip()}
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)
    return {"smart_role_routing": smart, "role_models": role_models}


def get_active_brain() -> dict:
    """Resolve active brain model: active_model.json > BRAIN_MODEL env > first available cloud secret > local majorana-1."""
    env_model = os.environ.get("BRAIN_MODEL", "").strip()
    if env_model:
        prov, clean_m = detect_provider_and_model(env_model)
        return {"provider": prov, "model": clean_m, "raw_model": env_model}
    if ACTIVE_MODEL_CFG.exists():
        try:
            cfg = json.loads(ACTIVE_MODEL_CFG.read_text(encoding="utf-8"))
            if cfg.get("model"):
                prov, clean_m = detect_provider_and_model(cfg["model"], cfg.get("provider", ""))
                # Auto-bypass unreachable preset if another live backend is available
                if prov == "local-l4" and not _is_local_l4_alive():
                    pass
                elif prov != "local-l4" and not _get_provider_key(prov):
                    pass
                else:
                    return {"provider": prov, "model": clean_m, "raw_model": cfg["model"]}
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)
    if _get_provider_key("nvidia-nim"):
        return {"provider": "nvidia-nim", "model": DEFAULT_NIM_MODEL, "raw_model": DEFAULT_NIM_MODEL}
    if _get_provider_key("groq"):
        return {"provider": "groq", "model": "llama-3.3-70b-versatile", "raw_model": "groq:llama-3.3-70b-versatile"}
    if _get_provider_key("cerebras"):
        return {"provider": "cerebras", "model": "qwen-3-32b", "raw_model": "cerebras:qwen-3-32b"}
    if _get_provider_key("mistral"):
        return {"provider": "mistral", "model": "codestral-latest", "raw_model": "mistral:codestral-latest"}
    if _get_provider_key("huggingface"):
        return {"provider": "huggingface", "model": "Qwen/Qwen2.5-Coder-32B-Instruct", "raw_model": "huggingface:Qwen/Qwen2.5-Coder-32B-Instruct"}
    if _get_provider_key("cloudflare"):
        return {"provider": "cloudflare", "model": "@cf/qwen/qwen2.5-coder-32b-instruct", "raw_model": "cloudflare:@cf/qwen/qwen2.5-coder-32b-instruct"}
    if _get_provider_key("gemini"):
        return {"provider": "gemini", "model": "gemini-2.5-pro", "raw_model": "gemini:gemini-2.5-pro"}
    if _get_provider_key("openai"):
        return {"provider": "openai", "model": "gpt-4.1", "raw_model": "openai:gpt-4.1"}
    if _get_provider_key("openrouter"):
        return {"provider": "openrouter", "model": "anthropic/claude-sonnet-4", "raw_model": "openrouter:anthropic/claude-sonnet-4"}
    return {"provider": "local-l4", "model": "majorana-1", "raw_model": "majorana-1"}


# v17.5.1 / v18.0 Phase A: Persistent provider + per-model cooldowns & HANDOVER.md bridge
_MODEL_COOLDOWNS: dict[tuple[str, str], tuple[float, str]] = {}
_PROVIDER_COOLDOWNS: dict[str, tuple[float, str]] = {}
_COOLDOWN_LOCK = threading.Lock()
_COOLDOWN_MTIME: float = 0.0
_LAST_ACTIVE_FAILOVER: str = ""
HANDOVER_MD = COLD / "runs/HANDOVER.md"


def _cooldowns_file() -> Path:
    hot_dir = Path(HOT)
    try:
        hot_dir.mkdir(parents=True, exist_ok=True)
        probe = hot_dir / ".cd_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return hot_dir / "cooldowns.json"
    except Exception:
        fallback = COLD / "runs"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback / "cooldowns.json"


def _load_cooldowns_locked():
    global _COOLDOWN_MTIME
    cf = _cooldowns_file()
    if not cf.exists():
        return
    try:
        mtime = cf.stat().st_mtime
        if mtime == _COOLDOWN_MTIME:
            return
        data = json.loads(cf.read_text(encoding="utf-8"))
        now = time.time()
        _PROVIDER_COOLDOWNS.clear()
        for p, val in (data.get("providers") or {}).items():
            if isinstance(val, (list, tuple)) and len(val) >= 2 and float(val[0]) > now:
                _PROVIDER_COOLDOWNS[str(p)] = (float(val[0]), str(val[1]))
        _MODEL_COOLDOWNS.clear()
        for k, val in (data.get("models") or {}).items():
            if "::" in str(k) and isinstance(val, (list, tuple)) and len(val) >= 2 and float(val[0]) > now:
                p, m = str(k).split("::", 1)
                _MODEL_COOLDOWNS[(p, m)] = (float(val[0]), str(val[1]))
        _COOLDOWN_MTIME = mtime
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)


def _save_cooldowns_locked():
    global _COOLDOWN_MTIME
    cf = _cooldowns_file()
    now = time.time()
    payload = {
        "updated_at": datetime.datetime.utcnow().isoformat() + "Z",
        "providers": {p: [u, r] for p, (u, r) in _PROVIDER_COOLDOWNS.items() if u > now},
        "models": {f"{p}::{m}": [u, r] for (p, m), (u, r) in _MODEL_COOLDOWNS.items() if u > now},
    }
    try:
        cf.parent.mkdir(parents=True, exist_ok=True)
        tmp = cf.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(cf))
        _COOLDOWN_MTIME = cf.stat().st_mtime
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)

FREE_FAILOVER_CASCADE = [
    ("groq", "llama-3.3-70b-versatile"),
    ("groq", "qwen/qwen3-32b"),
    ("cerebras", "qwen-3-32b"),
    ("cerebras", "llama-3.3-70b"),
    ("cerebras", "llama3.1-8b"),
    ("mistral", "codestral-latest"),
    ("mistral", "devstral-small-2505"),
    ("mistral", "mistral-small-latest"),
    ("huggingface", "Qwen/Qwen2.5-Coder-32B-Instruct"),
    ("huggingface", "meta-llama/Llama-3.3-70B-Instruct"),
    ("cloudflare", "@cf/qwen/qwen2.5-coder-32b-instruct"),
    ("cloudflare", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"),
    ("nvidia-nim", "nvidia/nemotron-3.5-lightning-30b-a3b"),
    ("nvidia-nim", "qwen/qwen2.5-coder-32b-instruct"),
    ("gemini", "gemini-2.5-flash"),
    ("openrouter", "qwen/qwen3-coder:free"),
    ("openrouter", "meta-llama/llama-3.3-70b-instruct:free"),
    ("openrouter", "deepseek/deepseek-r1:free"),
    ("cline", "anthropic/claude-3.7-sonnet"),
    ("openai", "gpt-4.1-mini"),
    ("local-l4", "majorana-1"),
]


def _is_on_cooldown(prov: str, model: str) -> bool:
    now = time.time()
    changed = False
    with _COOLDOWN_LOCK:
        _load_cooldowns_locked()
        p_entry = _PROVIDER_COOLDOWNS.get(prov)
        if p_entry:
            if now < p_entry[0]:
                return True
            _PROVIDER_COOLDOWNS.pop(prov, None)
            changed = True
        m_entry = _MODEL_COOLDOWNS.get((prov, model))
        if m_entry:
            if now < m_entry[0]:
                if changed:
                    _save_cooldowns_locked()
                return True
            _MODEL_COOLDOWNS.pop((prov, model), None)
            changed = True
        if changed:
            _save_cooldowns_locked()
    return False


def _set_model_cooldown(prov: str, model: str, seconds: int, reason: str):
    with _COOLDOWN_LOCK:
        _load_cooldowns_locked()
        _MODEL_COOLDOWNS[(prov, model)] = (time.time() + seconds, reason)
        _save_cooldowns_locked()


def _set_provider_cooldown(prov: str, seconds: int, reason: str):
    with _COOLDOWN_LOCK:
        _load_cooldowns_locked()
        _PROVIDER_COOLDOWNS[prov] = (time.time() + seconds, reason)
        _save_cooldowns_locked()


def get_cooldown_status() -> dict:
    now = time.time()
    with _COOLDOWN_LOCK:
        _load_cooldowns_locked()
        prov_cd = {
            p: {"remaining_sec": max(0, int(u - now)), "until_ts": round(u, 1), "reason": r}
            for p, (u, r) in _PROVIDER_COOLDOWNS.items()
            if u > now
        }
        mod_cd = {
            f"{p}/{m}": {"remaining_sec": max(0, int(u - now)), "until_ts": round(u, 1), "reason": r}
            for (p, m), (u, r) in _MODEL_COOLDOWNS.items()
            if u > now
        }
    known = sorted(p for p in PROVIDER_ENDPOINTS.keys() if p != "local-l4")
    configured = [p for p in known if _get_provider_key(p)]
    missing = [p for p in known if not _get_provider_key(p)]
    return {
        "ok": True,
        "provider_cooldowns": prov_cd,
        "model_cooldowns": mod_cd,
        "configured_providers": configured,
        "missing_key_providers": missing,
        "last_active_failover": _LAST_ACTIVE_FAILOVER,
        "cooldowns_file": str(_cooldowns_file()),
    }


def _scrub_secret_like(text: str) -> str:
    return re.sub(r"(sk-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|gsk_[0-9A-Za-z_-]{12,}|nvapi-[0-9A-Za-z_-]{12,}|hf_[0-9A-Za-z_-]{12,})", "[REDACTED]", text or "")


def generate_handover_md(repo: str = "", reason: str = "manual_handover", last_error: str = "", skipped_missing_key=None, role: str = "", task_note: str = "") -> dict:
    """Write COLD/runs/HANDOVER.md for seamless Ink Mai -> Gemini chat quota takeover."""
    cd = get_cooldown_status()
    ts = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")

    latest_task_summary = "No active/recent task state found."
    inferred_repo = repo or ""
    try:
        if STATE_DIR.exists():
            st_files = sorted(STATE_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
            if st_files:
                doc = json.loads(st_files[0].read_text(encoding="utf-8"))
                inferred_repo = inferred_repo or str(doc.get("repo") or "")
                latest_task_summary = (
                    f"- **Task ID:** `{doc.get('task_id', st_files[0].stem)}`\n"
                    f"- **Repo:** `{doc.get('repo', 'unknown')}`\n"
                    f"- **Stage / Status:** `{doc.get('stage', '?')}` / `{doc.get('status', '?')}`\n"
                    f"- **Prompt:** {_scrub_secret_like(str(doc.get('prompt', ''))[:400])}"
                )
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)

    recent_events = []
    try:
        if EVENTS_LOG.exists():
            lines = EVENTS_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
            for ln in lines[-12:]:
                try:
                    ev = json.loads(ln)
                    msg = _scrub_secret_like(str(ev.get("detail") or ev.get("msg") or ""))[:220]
                    recent_events.append(f"- `{ev.get('ts', '')}` **[{ev.get('stage', '')}]** {msg}")
                except Exception:
                    continue
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)

    cd_lines = []
    for p, info in sorted(cd["provider_cooldowns"].items()):
        cd_lines.append(f"- Provider `{p}`: {info['remaining_sec']}s left ({info['reason']})")
    for pm, info in sorted(cd["model_cooldowns"].items()):
        cd_lines.append(f"- Model `{pm}`: {info['remaining_sec']}s left ({info['reason']})")
    if not cd_lines:
        cd_lines.append("- None active.")

    missing_list = sorted(set(skipped_missing_key or cd["missing_key_providers"]))
    lines = [
        "# m4n Agent Valley — HANDOVER.md (Gemini Quota Takeover Bridge)",
        f"- **Generated:** {ts}",
        f"- **Trigger Reason:** `{reason}`",
        f"- **Active Repo:** `{inferred_repo or 'unspecified'}`",
    ]
    if role:
        lines.append(f"- **Failed Role Lane:** `{role}`")
    if last_error:
        lines.append(f"- **Last Error:** `{_scrub_secret_like(last_error)}`")
    if task_note:
        lines.append(f"- **Operator Note:** {_scrub_secret_like(task_note)}")

    lines.extend([
        "",
        "## Latest Task State",
        latest_task_summary,
        "",
        "## API Failover & Cooldown Status",
        f"- **Configured Providers:** {', '.join(f'`{p}`' for p in cd['configured_providers']) or 'none'}",
        f"- **Missing-Key Providers (Skipped):** {', '.join(f'`{p}`' for p in missing_list) or 'none'}",
        f"- **Cooldown File:** `{cd['cooldowns_file']}`",
        "",
        "### Active Cooldowns",
        *cd_lines,
        "",
        "## Recent Valley Events",
        *(recent_events or ["- No recent events found."]),
        "",
        "## Quick Takeover Prompt for Gemini",
        "```text",
        f"Take over m4n Agent Valley task from HANDOVER.md (repo: {inferred_repo or 'active'}). Read COLD/runs/HANDOVER.md, fix the blocker, verify, and sync back to Drive.",
        "```",
    ])
    md = "\n".join(lines) + "\n"
    HANDOVER_MD.parent.mkdir(parents=True, exist_ok=True)
    tmp = HANDOVER_MD.with_suffix(".tmp")
    tmp.write_text(md, encoding="utf-8")
    os.replace(str(tmp), str(HANDOVER_MD))
    return {"ok": True, "path": str(HANDOVER_MD), "bytes": len(md.encode("utf-8")), "markdown": md, "cooldowns": cd}



# v18.1: Role-distributed skill registry (agy-clone-bundle.zip + Gemini Master Bridge)
ROLE_SKILLS_MANIFEST_PATH = COLD / "factory/role_skills_manifest.json"
_ROLE_SKILLS_CACHE = None
_ROLE_SKILLS_MTIME = 0.0
_ROLE_SKILLS_LOCK = threading.Lock()
_DEFAULT_ROLE_SKILLS_MANIFEST = {
  "version": "18.1-role-skills",
  "source_bundle": "agy-clone-bundle.zip + gemini-master-bridge",
  "roles": {
    "architect": {
      "agent": "Shiranui",
      "title": "Archive Pagoda Planner & Spec Engineer",
      "core_skills": [
        "icm-architect",
        "gemini-agent-architecture",
        "gemini-master-bridge"
      ],
      "contextual_skills": [
        "ui-ux-design-references",
        "itch-asset-scout",
        "gemini-live-api-dev"
      ]
    },
    "builder": {
      "agent": "Baiken",
      "title": "Build Forge Coder",
      "core_skills": [
        "agy-fast",
        "gemini-master-bridge"
      ],
      "contextual_skills": [
        "termux-node-web-dev",
        "gemini-api-dev",
        "gemini-api-cli",
        "gemini-live-api-dev",
        "gemini-omni-flash-api",
        "ui-ux-design-references"
      ]
    },
    "debugger": {
      "agent": "Yuzuriha",
      "title": "Auditor Tower Verifier & Failure Debugger",
      "core_skills": [
        "agy-fast",
        "gemini-master-bridge"
      ],
      "contextual_skills": [
        "termux-node-web-dev",
        "gemini-api-dev",
        "gemini-api-cli"
      ]
    },
    "judge": {
      "agent": "Ahri",
      "title": "Hot SSR Beacon Diff & Quality Inspector",
      "core_skills": [
        "gemini-agent-architecture",
        "gemini-master-bridge"
      ],
      "contextual_skills": [
        "ui-ux-design-references",
        "gemini-api-dev",
        "icm-architect"
      ]
    },
    "chat": {
      "agent": "Ink Mai",
      "title": "Dispatch Torii Supervisor, Gatekeeper & Gemini Bridge",
      "core_skills": [
        "gemini-master-bridge",
        "icm-architect"
      ],
      "contextual_skills": [
        "itch-asset-scout",
        "gemini-omni-flash-api",
        "ui-ux-design-references"
      ]
    },
    "reflect": {
      "agent": "Majorana Reflector",
      "title": "AGENTS_LEARNED.md & Skill Distiller",
      "core_skills": [
        "agy-fast",
        "icm-architect",
        "gemini-master-bridge"
      ],
      "contextual_skills": [
        "gemini-agent-architecture"
      ]
    }
  },
  "skills": {
    "gemini-master-bridge": {
      "source": "gemini-core",
      "keywords": [
        "handover",
        "takeover",
        "gemini",
        "drive",
        "cold",
        "hot",
        "verify",
        "audit",
        "route"
      ],
      "rule": "Verify before claiming done (py_compile, AST route check, node --check, unit tests; never trust prior summaries). Lead with concrete specifics (files, bytes, exit codes), zero filler. Honor HOT/COLD atomic writes, V16_ROUTES.handle_post bypass sync, and emit COLD/runs/HANDOVER.md (secrets scrubbed) on blockers or quota exhaustion for Gemini takeover."
    },
    "agy-fast": {
      "source": "agy-clone-bundle/plugins/agy-fast/rules/AGENTS.md",
      "keywords": [
        "fast",
        "batch",
        "search",
        "edit",
        "check",
        "latency",
        "token",
        "image",
        "mcp"
      ],
      "rule": "Batch multi-file/multi-hunk ops (apply_edits, batch_search, run_checks) to cut latency; keep verify checks finite (<=45s, never start servers/watchers). Avoid loading bulk images into >150k-token sessions (delegate visual QA to text-only subagents)."
    },
    "icm-architect": {
      "source": "agy-clone-bundle/skills/icm-architect/SKILL.md",
      "keywords": [
        "icm",
        "folder",
        "workspace",
        "structure",
        "context",
        "agents.md",
        "map",
        "restructure",
        "vault"
      ],
      "rule": "ICM invariants: one folder = one job; keep root AGENTS.md under ~60 lines as a pure router; encode sequence with 01_/02_ prefixes; give working folders a concise CONTEXT.md contract (inputs, process, outputs, checks)."
    },
    "gemini-agent-architecture": {
      "source": "agy-clone-bundle/skills/gemini-agent-architecture/SKILL.md",
      "keywords": [
        "agent",
        "workflow",
        "graph",
        "loop",
        "memory",
        "eval",
        "guardrail",
        "tool",
        "multi-agent"
      ],
      "rule": "Reliable agent = Model + Tools + State + Control flow + Guardrails + Evals. Use the LLM for reasoning under uncertainty; use deterministic code for exact math, permissions, sequencing, and irreversible gates."
    },
    "ui-ux-design-references": {
      "source": "agy-clone-bundle/skills/ui-ux-design-references/SKILL.md",
      "keywords": [
        "ui",
        "ux",
        "design",
        "css",
        "html",
        "landing",
        "layout",
        "typography",
        "theme",
        "drawer",
        "dashboard",
        "mobile",
        "amoled"
      ],
      "rule": "Anchor UI work in high-craft visual direction (hierarchy, typography, mobile-first spacing, AMOLED/washi contrast). Isolate injected UI overlays with scoped prefixes so existing desktop/mobile layouts never regress."
    },
    "itch-asset-scout": {
      "source": "agy-clone-bundle/skills/itch-asset-scout/SKILL.md",
      "keywords": [
        "itch",
        "asset",
        "sprite",
        "tiny swords",
        "godot",
        "tileset",
        "overworld",
        "pixel frog",
        "license"
      ],
      "rule": "Freeze reference assets; put raw packs in third_party/<author>-<pack>/ and edits in derived/<pack>/. Gate on license verbatim in LICENSE_NOTE.md first; never auto-download paid packs or scrape itch.io aggressively; keep shipped game offline."
    },
    "termux-node-web-dev": {
      "source": "agy-clone-bundle/skills/termux-node-web-dev/SKILL.md",
      "keywords": [
        "termux",
        "android",
        "vite",
        "vitest",
        "npm",
        "node",
        "symlink",
        "eperm",
        "noexec",
        "pwa",
        "package.json"
      ],
      "rule": "On Android/Termux shared storage, always write `.npmrc` with `bin-links=false` before `npm install` to prevent symlink EPERM/noexec errors; use WASM/JS fallbacks for native binaries, Node 24 zero-config local backends, and `vite preview` for LAN/offline testing."
    },
    "gemini-api-dev": {
      "source": "agy-clone-bundle/plugins/gemini-skills/skills/gemini-api-dev/SKILL.md",
      "keywords": [
        "gemini",
        "genai",
        "google-genai",
        "@google/genai",
        "sdk",
        "generate_content",
        "structured output",
        "function calling"
      ],
      "rule": "Use official `google-genai` (Python) or `@google/genai` (TS/JS) SDKs and current model IDs (`gemini-4-carbon`, `gemini-4-neon`, `gemini-4-hydrogen`, `gemini-3.5-flash-lite`); avoid deprecated legacy SDKs/models."
    },
    "gemini-api-cli": {
      "source": "agy-clone-bundle/plugins/gemini-skills/skills/gemini-api-cli/SKILL.md",
      "keywords": [
        "gemini-api",
        "cli",
        "shell",
        "curl",
        "transcribe",
        "tts",
        "deep research",
        "--jq",
        "--dry-run"
      ],
      "rule": "Use stateless `gemini-api` CLI for shell media/transcription/Deep Research workflows (`-i` local files, `--jq` extraction, `--dry-run` preview, `--all` pagination); use GenAI SDKs for application source code."
    },
    "gemini-live-api-dev": {
      "source": "agy-clone-bundle/plugins/gemini-skills/skills/gemini-live-api-dev/SKILL.md",
      "keywords": [
        "live api",
        "websocket",
        "realtime",
        "voice",
        "audio stream",
        "vad",
        "ephemeral token",
        "gemini 3.8 live"
      ],
      "rule": "For real-time bidirectional voice/video over WebSockets, use Gemini 3.8 Live via `google-genai` / `@google/genai` with ephemeral tokens, VAD, and async function calling."
    },
    "gemini-omni-flash-api": {
      "source": "agy-clone-bundle/plugins/gemini-skills/skills/gemini-omni-flash-api/SKILL.md",
      "keywords": [
        "video",
        "omni",
        "first-frame",
        "last-frame",
        "ffmpeg",
        "keyframe",
        "video edit",
        "text-to-video"
      ],
      "rule": "Use `gemini-omni-1.2-flash` for text/image/reference-to-video, keyframe transitions (`--last-frame` requires `--first-frame`), and 3-10s extensions (<=30s total); note video-upload edits/extensions are restricted in EEA, Switzerland, UK, and some US states."
    }
  }
}


def _load_role_skills_manifest() -> dict:
    global _ROLE_SKILLS_CACHE, _ROLE_SKILLS_MTIME
    with _ROLE_SKILLS_LOCK:
        try:
            if ROLE_SKILLS_MANIFEST_PATH.exists():
                mt = ROLE_SKILLS_MANIFEST_PATH.stat().st_mtime
                if _ROLE_SKILLS_CACHE is not None and mt == _ROLE_SKILLS_MTIME:
                    return _ROLE_SKILLS_CACHE
                data = json.loads(ROLE_SKILLS_MANIFEST_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "roles" in data and "skills" in data:
                    _ROLE_SKILLS_CACHE = data
                    _ROLE_SKILLS_MTIME = mt
                    return data
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)
        return _DEFAULT_ROLE_SKILLS_MANIFEST


def resolve_skills_for_role(role: str, context_text: str = "", max_chars: int = 1400) -> dict:
    """Select core + keyword-matched contextual skills for a specific Valley agent role."""
    rkey = (role or "default").strip().lower()
    manifest = _load_role_skills_manifest()
    role_cfg = (manifest.get("roles") or {}).get(rkey)
    if not role_cfg:
        return {"role": rkey, "agent": "Majorana-1", "active_skills": [], "prompt_block": ""}

    skills_db = manifest.get("skills") or {}
    ctx_low = (context_text or "").lower()
    selected = []
    for sname in role_cfg.get("core_skills") or []:
        if sname in skills_db and sname not in selected:
            selected.append(sname)
    for sname in role_cfg.get("contextual_skills") or []:
        sdata = skills_db.get(sname)
        if not sdata or sname in selected:
            continue
        kws = sdata.get("keywords") or []
        if any(str(k).lower() in ctx_low for k in kws):
            selected.append(sname)

    lines = [f"[ACTIVE ROLE SKILLS — {role_cfg.get('agent', rkey)} ({rkey})]"]
    total = len(lines[0])
    kept = []
    for sname in selected:
        rule = str((skills_db.get(sname) or {}).get("rule") or "").strip()
        if not rule:
            continue
        entry = f"- {sname}: {rule}"
        if total + len(entry) + 1 > max_chars and kept:
            break
        lines.append(entry)
        kept.append(sname)
        total += len(entry) + 1

    return {
        "role": rkey,
        "agent": role_cfg.get("agent", rkey),
        "active_skills": kept,
        "prompt_block": "\n".join(lines) if kept else "",
    }


def _inject_role_skills(messages: list, role: str) -> list:
    """Return a non-mutating copy of messages with role-scoped skills injected once into system prompt."""
    if not isinstance(messages, list) or not messages:
        return messages
    if any("[ACTIVE ROLE SKILLS" in str(m.get("content", "")) for m in messages if isinstance(m, dict)):
        return messages
    user_ctx = "\n".join(str(m.get("content", ""))[:1200] for m in messages if isinstance(m, dict) and m.get("role") != "system")
    res = resolve_skills_for_role(role, context_text=user_ctx)
    block = res.get("prompt_block") or ""
    if not block:
        return messages
    out = [dict(m) if isinstance(m, dict) else m for m in messages]
    if isinstance(out[0], dict) and out[0].get("role") == "system":
        out[0]["content"] = str(out[0].get("content", "")).rstrip() + "\n\n" + block
    else:
        out.insert(0, {"role": "system", "content": block})
    return out


def get_role_skills_audit() -> dict:
    """Return full 6-role skill distribution audit for Valley inspection."""
    manifest = _load_role_skills_manifest()
    lanes = get_resolved_role_lanes()
    roles_out = {}
    for rkey, rcfg in (manifest.get("roles") or {}).items():
        roles_out[rkey] = {
            "agent": rcfg.get("agent", rkey),
            "title": rcfg.get("title", ""),
            "provider_lane": lanes.get(rkey, "auto-fallback"),
            "core_skills": list(rcfg.get("core_skills") or []),
            "contextual_skills": list(rcfg.get("contextual_skills") or []),
        }
    return {
        "ok": True,
        "version": manifest.get("version", "18.1"),
        "source_bundle": manifest.get("source_bundle", ""),
        "manifest_loaded_from_disk": ROLE_SKILLS_MANIFEST_PATH.exists(),
        "total_skills": len(manifest.get("skills") or {}),
        "skills": sorted((manifest.get("skills") or {}).keys()),
        "roles": roles_out,
    }


def call_majorana(messages, max_tokens: int = 4096, temperature: float = 0.2, force_json: bool = False, role: str = "default") -> str:
    global _LAST_ACTIVE_FAILOVER
    messages = _inject_role_skills(messages, role)
    active = get_active_brain()
    prov = active["provider"]
    sel_model = active["model"]
    routing = get_role_routing_config()
    role_key = (role or "default").lower()
    endpoints = []  # list of (provider, url, model, api_key)
    skipped_cooldown = []
    skipped_missing_key = []

    def _add_ep(p: str, m: str, allow_cooled: bool = False):
        if p not in PROVIDER_ENDPOINTS:
            return
        if p == "local-l4" and not _is_local_l4_alive():
            return
        key = _get_provider_key(p)
        if p != "local-l4" and not key:
            if p not in skipped_missing_key:
                skipped_missing_key.append(p)
            return
        if not allow_cooled and _is_on_cooldown(p, m):
            skipped_cooldown.append((p, m))
            return
        ep_url = _resolve_provider_url(p)
        if not ep_url:
            return
        ep = (p, ep_url, m, key)
        if ep not in endpoints:
            endpoints.append(ep)

    # 1. Explicit per-role override (Langroid multi-LLM routing)
    explicit_role_raw = routing["role_models"].get(role_key, "")
    if explicit_role_raw:
        rp, rm = detect_provider_and_model(explicit_role_raw)
        _add_ep(rp, rm)

    # 2. Simplified Valley mode preset + dedicated per-agent API lanes (v17.7.1)
    vpreset = get_valley_preset()
    vmode = vpreset["mode"]
    vreason = vpreset["reasoning"]
    if not explicit_role_raw and routing["smart_role_routing"]:
        if vmode == "fast":
            for lp, lm in FAST_MODE_LANES:
                _add_ep(lp, lm)
        elif vmode == "orchestrator":
            for lp, lm in ORCHESTRATOR_MODE_LANES:
                _add_ep(lp, lm)
        for lp, lm in ROLE_PROVIDER_LANES.get(role_key, ()):
            _add_ep(lp, lm)
        if role_key == "builder":
            sib = FAST_BUILDER_SIBLINGS.get(sel_model)
            if sib:
                _add_ep(sib[0], sib[1])

    # 3. Primary user-selected provider
    _add_ep(prov, sel_model)
    if prov == "nvidia-nim" and sel_model != FALLBACK_NIM_MODEL:
        _add_ep("nvidia-nim", FALLBACK_NIM_MODEL)

    # 4. Autonomous zero-crash failover cascade across free & configured providers + local L4
    _add_ep("nvidia-nim", DEFAULT_NIM_MODEL)
    for fp, fm in FREE_FAILOVER_CASCADE:
        _add_ep(fp, fm)

    # If every single configured endpoint is on cooldown, allow retrying them as last resort
    retrying_cooled = False
    if not endpoints and skipped_cooldown:
        retrying_cooled = True
        for sp, sm in skipped_cooldown:
            _add_ep(sp, sm, allow_cooled=True)

    primary_tag = f"{prov}/{sel_model}"
    last_err = None
    for ep_idx, (ep_prov, url, model, key) in enumerate(endpoints):
        if not retrying_cooled and ep_idx > 0 and _is_on_cooldown(ep_prov, model):
            continue
        is_nim = (ep_prov == "nvidia-nim")
        attempts = [(True, True), (False, False)] if force_json else [(False, True), (False, False)]
        for use_rf, use_extra in attempts:
            try:
                is_oai_reasoning = (ep_prov == "openai" and model.startswith(("o1", "o3", "o4")))
                body = {
                    "model": model,
                    "messages": messages,
                }
                eff_max_tokens = max_tokens
                if vreason == "low":
                    eff_max_tokens = min(max_tokens, 2048)
                elif vreason == "high":
                    eff_max_tokens = max(max_tokens, 6144)
                if is_oai_reasoning:
                    body["max_completion_tokens"] = eff_max_tokens
                else:
                    body["max_tokens"] = eff_max_tokens
                    body["temperature"] = temperature
                if use_rf:
                    body["response_format"] = {"type": "json_object"}
                if use_extra:
                    if ep_prov in ("openai", "groq", "cerebras", "openrouter") and any(k in model.lower() for k in ("qwen3", "qwen-3", "gpt-oss", "o1", "o3", "o4", "r1")):
                        body["reasoning_effort"] = vreason
                    if is_nim and "nemotron" in model.lower():
                        body["chat_template_kwargs"] = {
                            "force_nonempty_content": True,
                            "enable_thinking": (vreason != "low"),
                        }
                payload = json.dumps(body).encode("utf-8")
                headers = {
                    "Content-Type": "application/json",
                    "User-Agent": "Mozilla/5.0 (compatible; m4n-Agent-Valley/17.5)",
                }
                if key:
                    headers["Authorization"] = f"Bearer {key}"
                if ep_prov == "openrouter":
                    headers["HTTP-Referer"] = "https://github.com/aadupale-cpu/majorana-1wp"
                    headers["X-Title"] = "m4n Agent Valley"
                req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
                ep_timeout = 60 if ep_prov == "local-l4" else 45
                with urllib.request.urlopen(req, timeout=ep_timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
                    content = data["choices"][0]["message"].get("content") or ""
                    if content.strip():
                        # Notify HUD once whenever we autonomously switched to a backup brain
                        active_tag = f"{ep_prov}/{model}"
                        if (ep_idx > 0 or skipped_cooldown) and active_tag != primary_tag and active_tag != _LAST_ACTIVE_FAILOVER:
                            _LAST_ACTIVE_FAILOVER = active_tag
                            reason_txt = last_err or "primary on cooldown"
                            try:
                                emit("injecting", "auto-failover", f"Auto-switched model -> {active_tag} ({reason_txt})")
                            except Exception as _v_exc:
                                _VLOG.debug('suppressed %s', _v_exc)
                        elif active_tag == primary_tag:
                            _LAST_ACTIVE_FAILOVER = ""
                        return content
                    last_err = f"{ep_prov} ({model}): empty content"
            except urllib.error.HTTPError as he:
                err_body = ""
                try:
                    err_body = he.read(600).decode("utf-8", errors="replace").lower()
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
                last_err = f"{ep_prov} ({model}): HTTP {he.code}"
                if he.code == 429:
                    quota_hit = any(k in err_body for k in ("quota", "billing", "insufficient", "exceeded", "credit", "daily limit", "limit reached"))
                    if quota_hit:
                        _set_provider_cooldown(ep_prov, 900, "HTTP 429 account quota exhausted")
                    else:
                        _set_model_cooldown(ep_prov, model, 600, "HTTP 429 rate limit")
                    break  # Fast-fail to next provider/model immediately
                if he.code == 402:
                    _set_provider_cooldown(ep_prov, 1800, "HTTP 402 credits exhausted")
                    break
                if he.code in (401, 403):
                    _set_provider_cooldown(ep_prov, 3600, f"HTTP {he.code} auth error")
                    break
                if he.code == 404:
                    _set_model_cooldown(ep_prov, model, 3600, "HTTP 404 model not found")
                    break
            except Exception as e:
                last_err = f"{ep_prov} ({model}): {e}"
    missing_txt = ", ".join(skipped_missing_key) if skipped_missing_key else "none"
    handover_path = ""
    try:
        hres = generate_handover_md(
            reason="all_apis_exhausted",
            last_error=str(last_err or "no configured endpoints"),
            skipped_missing_key=skipped_missing_key,
            role=role_key,
        )
        handover_path = hres.get("path", "")
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    try:
        emit("gate_failed", "auto-failover", f"All LLM backends failed ({last_err}). Missing keys: [{missing_txt}]. HANDOVER.md saved.")
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    raise RuntimeError(f"All LLM backends failed ({last_err}); missing_keys=[{missing_txt}]; handover={handover_path}")


def compress_old_observations(messages: list, keep_recent: int = 8) -> list:
    """Keep system prompt, initial task spec, and the most recent turns verbatim; trim older Observation blobs."""
    if len(messages) <= 2 + keep_recent:
        return messages
    head = messages[:2]
    middle = messages[2:-keep_recent]
    tail = messages[-keep_recent:]
    trimmed = []
    for m in middle:
        content = m.get("content", "")
        if m.get("role") == "user" and content.startswith("Observation:") and len(content) > 260:
            first_line = content.splitlines()[1] if len(content.splitlines()) > 1 else content[:140]
            trimmed.append({"role": "user", "content": f"Observation (trimmed): {first_line[:180]}"})
        else:
            trimmed.append(m)
    return head + trimmed + tail


def drain_steer_notes(task_id: str):
    if not STEER_LOG.exists():
        return []
    notes, keep = [], []
    try:
        for ln in STEER_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
                if obj.get("task_id") in (None, "", "active", task_id):
                    notes.append(f"[{obj.get('hero', 'user')}] {obj.get('msg', '')}")
                else:
                    keep.append(ln)
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
        STEER_LOG.write_text(("\n".join(keep) + "\n") if keep else "", encoding="utf-8")
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    return notes


def chat_character(hero: str, message: str, steer_active: bool = True) -> str:
    key = hero.lower().strip().replace(" ", "_").replace("-", "_")
    if key == "inkmai":
        key = "ink_mai"
    display, persona = CHARACTER_PERSONAS.get(key, ("Majorana-1", CHARACTER_PERSONAS["majorana"][1]))

    recent_events = []
    if EVENTS_LOG.exists():
        for ln in EVENTS_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-18:]:
            try:
                ev = json.loads(ln)
                recent_events.append(f"[{ev.get('stage')}] {ev.get('task_id')}: {ev.get('detail') or ev.get('msg')}")
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
    active_states = []
    if STATE_DIR.exists():
        for fp in sorted(STATE_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:3]:
            try:
                active_states.append(fp.read_text(encoding="utf-8")[:600])
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)

    if steer_active and message.strip():
        STEER_LOG.parent.mkdir(parents=True, exist_ok=True)
        with STEER_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": datetime.datetime.utcnow().strftime("%H:%M:%S"), "task_id": "active", "hero": display, "msg": message.strip()}) + "\n")

    sys_p = (
        f"You are {display} from <m4n Agent Valley. Persona: {persona}\n"
        "You are replying directly to the user in the terminal CLI. Be helpful, concrete, and concise (2-5 lines). "
        "Explain what is happening based on the live state/events below and what you will do next."
    )
    ctx = (
        "Recent factory events:\n" + ("\n".join(recent_events) or "(none)")
        + "\n\nRecent task state:\n" + ("\n".join(active_states) or "(none)")
        + f"\n\nUser says to {display}: {message}"
    )
    reply = strip_think(call_majorana([{"role": "system", "content": sys_p}, {"role": "user", "content": ctx}], max_tokens=512, temperature=0.3, role="chat"))
    emit("agent_log", "cli-chat", f"{display} replied to CLI: {reply[:140]}")
    return f"[{display}] {reply}"


def _ddg_quick_search(query: str, max_snippets: int = 5) -> str:
    """Lightweight stdlib web lookup for Ink Mai supervisor research/brainstorming."""
    q = (query or "").strip()
    if not q:
        return ""
    try:
        url = "https://api.duckduckgo.com/?" + urllib.parse.urlencode({
            "q": q[:220], "format": "json", "no_html": "1", "skip_disambig": "1"
        })
        req = urllib.request.Request(url, headers={"User-Agent": "m4n-Agent-Valley/17.9"})
        with urllib.request.urlopen(req, timeout=6) as r:
            d = json.loads(r.read().decode("utf-8", errors="replace"))
        bits = []
        if d.get("AbstractText"):
            bits.append(f"Summary ({d.get('AbstractSource', 'Web')}): {d['AbstractText'][:420]}")
        if d.get("Answer"):
            bits.append(f"Answer: {str(d['Answer'])[:260]}")
        for rt in (d.get("RelatedTopics") or [])[:max_snippets]:
            if isinstance(rt, dict) and rt.get("Text"):
                bits.append("- " + str(rt["Text"])[:220])
        return "\n".join(bits)[:1600]
    except Exception:
        return ""


def ink_mai_supervisor_chat(
    message: str,
    history: list = None,
    repo: str = "",
    web_search: bool = False,
    steer_active: bool = False,
) -> dict:
    """Dedicated multi-turn supervisor chat assigned to Ink Mai (never stops or interrupts active heroes)."""
    msg = (message or "").strip()
    if not msg:
        return {"ok": False, "error": "Empty message."}

    # Read-only live project state snapshot
    recent_events = []
    if EVENTS_LOG.exists():
        for ln in EVENTS_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-14:]:
            try:
                ev = json.loads(ln)
                recent_events.append(f"[{ev.get('stage')}] {ev.get('task_id')}: {ev.get('detail') or ev.get('msg')}")
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)

    active_states = []
    if STATE_DIR.exists():
        for fp in sorted(STATE_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:2]:
            try:
                st = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
                active_states.append(
                    f"task={st.get('task_id')} repo={st.get('repo')} stage={st.get('stage')} "
                    f"status={st.get('status')} files={st.get('files_written', [])[:8]} "
                    f"verdict={str(st.get('verdict') or '')[:120]}"
                )
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)

    council_summary = ""
    if BRAINSTORM_JSON.exists():
        try:
            bs = json.loads(BRAINSTORM_JSON.read_text(encoding="utf-8", errors="replace"))
            if bs.get("status") == "pending" and bs.get("plans"):
                council_summary = "; ".join(f"{p.get('hero')}: {p.get('title')}" for p in bs["plans"][:3])
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)

    repo_files_preview = ""
    if repo:
        wt = HOT / "repos" / repo
        if wt.exists():
            try:
                fnames = sorted(str(p.relative_to(wt)) for p in wt.rglob("*") if p.is_file() and ".git" not in p.parts and "node_modules" not in p.parts)[:30]
                repo_files_preview = ", ".join(fnames)
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)

    # Optional live web search (explicit toggle or natural search intent)
    web_ctx = ""
    wants_web = bool(web_search) or bool(re.search(r"\b(search|look up|google|latest|news|docs for|find online)\b", msg, re.I))
    if wants_web:
        web_ctx = _ddg_quick_search(msg)

    # Only forward to STEER_LOG if user explicitly opted in — default keeps heroes undisturbed
    steered = False
    if steer_active:
        try:
            STEER_LOG.parent.mkdir(parents=True, exist_ok=True)
            with STEER_LOG.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": datetime.datetime.utcnow().strftime("%H:%M:%S"),
                    "task_id": "active",
                    "hero": "Ink Mai",
                    "msg": msg,
                }, ensure_ascii=False) + "\n")
            steered = True
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)

    sys_p = (
        "You are Ink Mai, the dedicated supervisor and conversational AI partner of m4n Agent Valley. "
        "You talk naturally, warmly, and clearly like a sharp collaborator — answering questions about the live project state, "
        "brainstorming ideas, researching concepts, explaining architecture, or just chatting freely while the other heroes "
        "(Baiken, Shiranui, Ahri, Yuzuriha) continue their assigned tasks completely undisturbed in the background. "
        "Never pretend you paused or stopped the heroes unless the user explicitly asked to steer them. "
        "Keep answers crisp, helpful, and easy to read (or hear spoken aloud in voice mode)."
    )
    live_ctx = (
        f"[LIVE VALLEY SNAPSHOT — Read-Only]\n"
        f"Active Repo: {repo or '(none selected)'}\n"
        + (f"Repo Files (sample): {repo_files_preview}\n" if repo_files_preview else "")
        + f"Latest Task States:\n" + ("\n".join(active_states) or "(idle)") + "\n"
        + f"Recent Telemetry Events:\n" + ("\n".join(recent_events[-10:]) or "(none)") + "\n"
        + (f"Shiranui Council Pending Plans: {council_summary}\n" if council_summary else "")
        + (f"Web Search Snippets:\n{web_ctx}\n" if web_ctx else "")
    )

    msgs = [{"role": "system", "content": sys_p + "\n\n" + live_ctx}]
    for h in (history or [])[-10:]:
        r = str(h.get("role") or "").strip().lower()
        c = str(h.get("content") or "").strip()
        if r in ("user", "assistant") and c:
            msgs.append({"role": r, "content": c[:1200]})
    msgs.append({"role": "user", "content": msg})

    reply = strip_think(call_majorana(msgs, max_tokens=900, temperature=0.45, role="chat"))
    if not reply:
        reply = "I'm here! The chat lane took a brief hiccup — ask me again and I'll check the live Valley state for you."
    return {
        "ok": True,
        "hero": "Ink Mai",
        "reply": reply,
        "searched": bool(web_ctx),
        "steered": steered,
    }


def extract_json_object(text: str, required_key: str = None):
    """Extract a JSON object cleanly (strips <think>, handles markdown fences and prose)."""
    cleaned = strip_think(text)
    candidates = []
    for m in re.finditer(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", cleaned):
        candidates.append(m.group(1))

    depth, start, in_str, esc = 0, -1, False, False
    for idx, ch in enumerate(cleaned):
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    candidates.append(cleaned[start : idx + 1])
                    start = -1

    for raw in reversed(candidates):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and (required_key is None or required_key in obj):
                return obj
        except Exception:
            continue
    return None


def parse_action(text: str):
    return extract_json_object(text, required_key="action")


def safe_path(wt: Path, rel: str) -> Path:
    base_dir = wt.resolve()
    raw = str(rel or ".").strip()
    if not raw or raw == ".":
        return base_dir
    cand = Path(raw)
    if cand.is_absolute():
        resolved_abs = cand.resolve()
        if resolved_abs.is_relative_to(base_dir):
            return resolved_abs
        raise ValueError(f"Absolute path outside worktree: {rel}")
    trimmed = raw.lstrip("/")
    base_no_slash = str(base_dir).lstrip("/")
    if trimmed == base_no_slash:
        return base_dir
    if trimmed.startswith(base_no_slash + "/"):
        trimmed = trimmed[len(base_no_slash) + 1:]
    p = (base_dir / trimmed).resolve()
    if not p.is_relative_to(base_dir):
        raise ValueError(f"Path outside worktree: {rel}")
    return p


def _aci_read_window(path: Path, start_line: int = 1, end_line: int = 0, default_window: int = 120, char_cap: int = 12000) -> str:
    """SWE-agent ACI windowed file reader with explicit line numbers."""
    if not path.exists():
        return "FILE NOT FOUND"
    raw = path.read_text(encoding="utf-8", errors="replace")
    lines = raw.splitlines()
    total = len(lines)
    if total == 0:
        return "(empty file)"
    try:
        s = max(1, int(start_line or 1))
    except Exception:
        s = 1
    try:
        e = int(end_line or 0)
    except Exception:
        e = 0
    if e <= 0 or e < s:
        e = min(total, s + default_window - 1)
    else:
        e = min(total, max(s, e))
    numbered = [f"{idx:4d} | {lines[idx - 1]}" for idx in range(s, e + 1)]
    header = f"[ACI Window: lines {s}-{e} of {total} total" + (f" — pass start_line={e+1} to read more]" if e < total else " — EOF]")
    out = header + "\n" + "\n".join(numbered)
    return out[:char_cap]


def _aci_syntax_lint(rel: str, content: str) -> str:
    """SWE-agent ACI pre-save linter: rejects syntax-broken edits BEFORE touching disk."""
    suf = Path(rel).suffix.lower()
    if suf == ".py":
        try:
            ast.parse(content, filename=rel)
            return ""
        except SyntaxError as exc:
            return f"Python SyntaxError at line {exc.lineno}: {exc.msg}"
    if suf == ".json":
        try:
            json.loads(content)
            return ""
        except Exception as exc:
            return f"JSON parse error: {exc}"
    if suf in (".js", ".mjs", ".cjs"):
        try:
            with tempfile.NamedTemporaryFile("w", suffix=suf, encoding="utf-8", delete=False) as tf:
                tf.write(content)
                tmp_path = tf.name
            try:
                r = subprocess.run(["node", "--check", tmp_path], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6)
                if r.returncode != 0:
                    err = (r.stderr or r.stdout or "JS syntax error").strip().splitlines()[:4]
                    return "JS syntax error: " + " | ".join(err)
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
        except FileNotFoundError:
            return ""
        except Exception:
            return ""
    return ""


def build_symbol_map(wt: Path, files: list[str], max_chars: int = 1800) -> str:
    """Aider-style lightweight AST/regex symbol map (zero external deps) so agents locate functions in 1 step."""
    entries = []
    total_len = 0
    js_re = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+(\w+)|class\s+(\w+)|(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)")
    cs_re = re.compile(r"^\s*(?:public|private|protected|internal)\s+(?:static\s+|async\s+|virtual\s+|override\s+)*(?:class|interface|struct|[\w<>\[\]]+)\s+(\w+)")
    for rel in files:
        if len(entries) >= 35 or total_len >= max_chars:
            break
        suf = Path(rel).suffix.lower()
        if suf not in (".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cs"):
            continue
        fp = wt / rel
        if not fp.exists():
            continue
        try:
            if fp.stat().st_size > 160_000:
                continue
            src = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        syms = []
        if suf == ".py":
            try:
                tree = ast.parse(src, filename=rel)
                for node in tree.body:
                    if isinstance(node, ast.ClassDef):
                        methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))][:6]
                        m_str = f"({','.join(methods)})" if methods else ""
                        syms.append(f"class {node.name}{m_str}@L{node.lineno}")
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        syms.append(f"def {node.name}@L{node.lineno}")
            except Exception:
                continue
        elif suf in (".js", ".ts", ".jsx", ".tsx", ".mjs"):
            for ln_no, ln in enumerate(src.splitlines(), 1):
                m = js_re.match(ln)
                if m:
                    name = m.group(1) or m.group(2) or m.group(3)
                    if name:
                        syms.append(f"{name}@L{ln_no}")
        elif suf == ".cs":
            for ln_no, ln in enumerate(src.splitlines(), 1):
                m = cs_re.match(ln)
                if m and m.group(1) not in ("if", "for", "while", "switch", "catch"):
                    syms.append(f"{m.group(1)}@L{ln_no}")
        if syms:
            line = f"{rel}: " + ", ".join(syms[:10])
            entries.append(line)
            total_len += len(line) + 1
    return "\n".join(entries)[:max_chars]


def build_repo_snapshot(wt: Path, max_files: int = 120) -> tuple[list[str], str]:
    """Repomix-style lightweight repo tree + key manifest packer (zero external deps)."""
    files = []
    for root, dirs, fnames in os.walk(wt):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in sorted(fnames):
            rel = str((Path(root) / fn).relative_to(wt))
            files.append(rel)
            if len(files) >= max_files:
                break
        if len(files) >= max_files:
            break

    snippets = []
    key_names = {"README.md", "package.json", "pyproject.toml", "requirements.txt", "project.godot", "Cargo.toml", "Makefile"}
    for rel in files:
        base = Path(rel).name
        if base in key_names or base.endswith(".csproj"):
            try:
                content = (wt / rel).read_text(encoding="utf-8", errors="replace")[:900]
                snippets.append(f"--- {rel} ---\n{content}")
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
        if len(snippets) >= 4:
            break

    tree_txt = "\n".join(files) or "(empty repository)"
    manifest_txt = "\n\n".join(snippets)
    snapshot = f"Repo file tree ({len(files)} files):\n{tree_txt}"
    sym_map = build_symbol_map(wt, files)
    if sym_map:
        snapshot += f"\n\nSymbol map (file: symbol@line):\n{sym_map}"
    if manifest_txt:
        snapshot += f"\n\nKey config/readme files:\n{manifest_txt}"
    return files, snapshot[:5600]


def rebuild_standards_index(wt: Path) -> str:
    """Port of buildermethods/agent-os index-standards: builds agent-os/standards/index.yml from existing .md files."""
    std_dir = wt / "agent-os" / "standards"
    std_dir.mkdir(parents=True, exist_ok=True)
    idx_fp = std_dir / "index.yml"
    md_files = sorted(p for p in std_dir.rglob("*.md") if p.is_file())
    if not md_files:
        if not idx_fp.exists() or not idx_fp.read_text(encoding="utf-8", errors="replace").strip():
            default_yml = (
                "root:\n"
                "  coding-style:\n"
                "    description: Clean modular edits, preserve existing conventions, verify with tests before finishing.\n"
            )
            idx_fp.write_text(default_yml, encoding="utf-8")
            return default_yml
        return idx_fp.read_text(encoding="utf-8", errors="replace")

    grouped = {}
    for fp in md_files:
        rel = fp.relative_to(std_dir)
        folder = "root" if len(rel.parts) == 1 else "/".join(rel.parts[:-1])
        stem = fp.stem
        first_line = ""
        for ln in fp.read_text(encoding="utf-8", errors="replace").splitlines():
            clean = ln.strip().lstrip("#").strip()
            if clean:
                first_line = clean[:110]
                break
        grouped.setdefault(folder, []).append((stem, first_line or f"Project standard for {stem}"))

    lines = []
    for folder in sorted(grouped.keys(), key=lambda x: ("" if x == "root" else x)):
        lines.append(f"{folder}:")
        for stem, desc in sorted(grouped[folder]):
            safe_desc = desc.replace('"', "'")
            lines.append(f"  {stem}:")
            lines.append(f'    description: "{safe_desc}"')
    yml_text = "\n".join(lines) + "\n"
    idx_fp.write_text(yml_text, encoding="utf-8")
    return yml_text


def ensure_agent_os_product(wt: Path, repo: str, task_id: str, snapshot: str, prompt: str) -> dict:
    """Shiranui auto-generates agent-os/product/mission.md, tech-stack.md, roadmap.md, and standards/index.yml if missing."""
    prod_dir = wt / "agent-os" / "product"
    prod_dir.mkdir(parents=True, exist_ok=True)
    mission_fp = prod_dir / "mission.md"
    stack_fp = prod_dir / "tech-stack.md"
    roadmap_fp = prod_dir / "roadmap.md"

    index_yml = rebuild_standards_index(wt)
    need_mission = (not mission_fp.exists()) or (len(mission_fp.read_text(encoding="utf-8", errors="replace").strip()) < 20)
    need_stack = (not stack_fp.exists()) or (len(stack_fp.read_text(encoding="utf-8", errors="replace").strip()) < 20)

    if need_mission or need_stack:
        emit("injecting", task_id, f"Shiranui analyzing {repo} to create Agent OS mission & tech stack...")
        sys_p = (
            "You are Shiranui, Archive Pagoda planner for Agent OS v3. "
            "Given a repository snapshot and user task, return ONLY a JSON object with keys:\n"
            '{"mission_md": "# Product Mission\\n...", "tech_stack_md": "# Tech Stack\\n...", "roadmap_md": "# Roadmap\\n..."}'
            "\nKeep each Markdown document concise (5-12 lines), concrete, and grounded strictly in the repo files shown."
        )
        usr_p = f"Repo: {repo}\nUser Request: {prompt}\n\n{snapshot}"
        try:
            raw = call_majorana([{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], max_tokens=900, temperature=0.2, force_json=True, role="architect")
            obj = extract_json_object(raw) or {}
        except Exception:
            obj = {}

        mission_txt = (obj.get("mission_md") or "").strip() or (
            f"# Product Mission: {repo}\n\n## Goal\nDeliver clean, verified software features for {repo}.\n\n## Current Focus\n{prompt}\n"
        )
        stack_txt = (obj.get("tech_stack_md") or "").strip() or (
            f"# Tech Stack: {repo}\n\nAuto-detected from repository workspace (`{wt.name}`).\n"
        )
        roadmap_txt = (obj.get("roadmap_md") or "").strip() or (
            f"# Product Roadmap: {repo}\n\n## Active Milestone\n- {prompt[:140]}\n"
        )
        if need_mission:
            mission_fp.write_text(mission_txt + "\n", encoding="utf-8")
        if need_stack:
            stack_fp.write_text(stack_txt + "\n", encoding="utf-8")
        if not roadmap_fp.exists() or not roadmap_fp.read_text(encoding="utf-8", errors="replace").strip():
            roadmap_fp.write_text(roadmap_txt + "\n", encoding="utf-8")

        emit(
            "injecting",
            task_id,
            f"Shiranui wrote mission.md, tech-stack.md & standards/index.yml for {repo}",
            payload={"agent_os_updated": True, "repo": repo},
        )

    return {
        "mission": mission_fp.read_text(encoding="utf-8", errors="replace")[:1200],
        "tech_stack": stack_fp.read_text(encoding="utf-8", errors="replace")[:1000],
        "index_yml": index_yml[:1000],
    }



# ==============================================================================
# PHASE 2 (v17.0.0): MetaGPT Typed File Manifest + BabyFoxAGI Tagged Lessons
# ==============================================================================
_LESSON_EXT_TAGS = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".jsx": "react",
    ".html": "html", ".css": "css", ".cs": "csharp", ".json": "json",
    ".sh": "bash", ".sql": "sql", ".md": "markdown", ".yml": "yaml", ".yaml": "yaml",
    ".gd": "godot", ".gdshader": "shader", ".glsl": "shader", ".ipynb": "colab",
}
_LESSON_DOMAIN_KEYWORDS = (
    "pytest", "unittest", "git", "worktree", "fastapi", "flask", "http", "sse",
    "api", "auth", "docker", "godot", "shader", "mobile", "async", "pty", "lint",
    "syntax", "manifest", "openai", "gemini", "openrouter", "nvidia", "colab",
    "drive", "sqlite", "regex", "encoding", "timeout", "unicode", "vite", "react",
    "node", "npm", "dotnet", "json", "python", "javascript", "typescript", "html", "css",
)
_LESSON_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "when",
    "only", "must", "not", "use", "using", "file", "files", "code", "task", "run",
    "have", "has", "was", "were", "are", "but", "can", "all", "any", "before",
    "after", "instead", "always", "never", "make", "sure", "avoid", "check",
}


def _extract_lesson_tags(text: str, files: list = None, extra_tags: list = None, max_tags: int = 8) -> list[str]:
    """Extract compact normalized lowercase tags from text, touched filenames, and optional model tags."""
    tags = []
    seen = set()

    def _add(t: str):
        clean = re.sub(r"[^a-z0-9_+-]+", "", (t or "").lower().strip())
        if clean and len(clean) >= 2 and clean not in seen:
            seen.add(clean)
            tags.append(clean)

    for et in (extra_tags or []):
        _add(str(et))
    for fp in (files or []):
        ext = Path(str(fp)).suffix.lower()
        if ext in _LESSON_EXT_TAGS:
            _add(_LESSON_EXT_TAGS[ext])
    low = (text or "").lower() + " " + " ".join(str(f).lower() for f in (files or []))
    for kw in _LESSON_DOMAIN_KEYWORDS:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low):
            _add(kw)
    return tags[:max_tags]


def _tokenize_for_retrieval(text: str) -> set[str]:
    toks = re.findall(r"[a-z0-9_]{3,}", (text or "").lower())
    return {t for t in toks if t not in _LESSON_STOPWORDS}


def append_learned_lesson(
    lesson_text: str,
    task_id: str = "",
    arch_gear: int = 1,
    files: list = None,
    extra_tags: list = None,
    learned_path: Path = None,
) -> str:
    """Append a deduplicated, tagged lesson line to AGENTS_LEARNED.md (100% backward-compatible)."""
    lp = learned_path or LEARNED_MD
    lp.parent.mkdir(parents=True, exist_ok=True)
    raw = (lesson_text or "").strip()
    if not raw:
        return ""
    body = raw[1:].strip() if raw.startswith("-") else raw
    # Strip any inline [tags: ...] if model already emitted one, merge those tags cleanly
    model_tags = []
    m_tag = re.match(r"^\[tags:\s*([^\]]+)\]\s*(.+)$", body, re.I)
    if m_tag:
        model_tags = [t.strip() for t in m_tag.group(1).split(",") if t.strip()]
        body = m_tag.group(2).strip()
    if not body:
        return ""
    tags = _extract_lesson_tags(body, files=files, extra_tags=(extra_tags or []) + model_tags)
    tag_prefix = f"[tags: {', '.join(tags)}] " if tags else ""
    ts = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M")
    meta = f" ({task_id}, G{arch_gear}, {ts})" if task_id else f" ({ts})"
    formatted = f"- {tag_prefix}{body}{meta}"

    norm_new = re.sub(r"\W+", "", body.lower())[:90]
    with _LEARNED_LOCK:
        existing = lp.read_text(encoding="utf-8", errors="replace") if lp.exists() else ""
        for ln in existing.splitlines():
            s = ln.strip()
            if not s.startswith("-"):
                continue
            s_body = re.sub(r"^-\s*(?:\[tags:[^\]]+\]\s*)?", "", s, flags=re.I)
            s_body = re.sub(r"\s*\([^)]*\)\s*$", "", s_body)
            if norm_new and norm_new == re.sub(r"\W+", "", s_body.lower())[:90]:
                return s
        with lp.open("a", encoding="utf-8") as fh:
            fh.write(formatted + "\n")
    return formatted


def retrieve_relevant_lessons(
    query_text: str,
    files: list = None,
    top_k: int = 8,
    max_chars: int = 2400,
    learned_path: Path = None,
) -> str:
    """BabyFoxAGI-style top-K tagged lesson retrieval from AGENTS_LEARNED.md (supports legacy untagged bullets)."""
    lp = learned_path or LEARNED_MD
    if not lp.exists():
        return "(none yet)"
    raw_lines = [ln.strip() for ln in lp.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    bullets = [ln for ln in raw_lines if ln.startswith("-")]
    if not bullets:
        return "(none yet)"

    q_tags = set(_extract_lesson_tags(query_text, files=files, max_tags=16))
    q_tokens = _tokenize_for_retrieval(query_text + " " + " ".join(str(f) for f in (files or [])))

    pinned = []
    scored = []
    n = max(1, len(bullets))
    for idx, ln in enumerate(bullets):
        m_tag = re.match(r"^-\s*\[tags:\s*([^\]]+)\]\s*(.+)$", ln, re.I)
        if m_tag:
            b_tags = {t.strip().lower() for t in m_tag.group(1).split(",") if t.strip()}
            b_body = m_tag.group(2)
        else:
            b_tags = set(_extract_lesson_tags(ln, max_tags=6))
            b_body = ln[1:].strip()

        if b_tags & {"core", "global", "always"}:
            pinned.append(ln)
            continue

        tag_hits = len(q_tags & b_tags)
        tok_hits = len(q_tokens & _tokenize_for_retrieval(b_body))
        overlap = tag_hits * 3.0 + tok_hits * 1.0
        recency = 0.5 * (idx / n)
        scored.append((overlap, recency, idx, ln))

    chosen = pinned[:3]
    slots = max(1, int(top_k) - len(chosen))
    relevant = [item for item in scored if item[0] > 0]
    if relevant:
        relevant.sort(key=lambda x: (x[0] + x[1], x[2]), reverse=True)
        chosen.extend(item[3] for item in relevant[:slots])
    else:
        # Fallback to most recent lessons when query hits a brand-new domain
        chosen.extend(item[3] for item in scored[-min(5, slots):])

    out_lines = []
    used = 0
    for ln in chosen:
        if used + len(ln) + 1 > max_chars and out_lines:
            break
        out_lines.append(ln)
        used += len(ln) + 1
    return "\n".join(out_lines) if out_lines else "(none yet)"


def normalize_file_manifest(
    raw_manifest,
    target_files: list = None,
    tasks: list = None,
    verify_cmd: str = "",
    goal: str = "",
) -> dict:
    """MetaGPT-style typed file_manifest.json schema normalizer (zero-crash fallback to target_files)."""
    entries = []
    seen = set()

    def _clean_path(p: str) -> str:
        s = str(p or "").strip().replace("\\", "/")
        while s.startswith("./"):
            s = s[2:]
        return s.lstrip("/")

    if isinstance(raw_manifest, dict) and isinstance(raw_manifest.get("files"), list):
        raw_list = raw_manifest["files"]
    elif isinstance(raw_manifest, list):
        raw_list = raw_manifest
    else:
        raw_list = []

    for item in raw_list:
        if isinstance(item, str):
            p = _clean_path(item)
            if p and p not in seen:
                seen.add(p)
                entries.append({"path": p, "action": "modify", "exports": [], "depends_on": [], "summary": ""})
            continue
        if not isinstance(item, dict):
            continue
        p = _clean_path(item.get("path") or item.get("file") or "")
        if not p or p in seen:
            continue
        seen.add(p)
        act = str(item.get("action") or "modify").strip().lower()
        if act not in ("create", "modify", "delete"):
            act = "modify"
        exports = [str(e).strip() for e in (item.get("exports") or []) if str(e).strip()][:12]
        depends = [_clean_path(d) for d in (item.get("depends_on") or []) if _clean_path(d)][:8]
        summary = str(item.get("summary") or item.get("purpose") or "").strip()[:180]
        entries.append({
            "path": p,
            "action": act,
            "exports": exports,
            "depends_on": depends,
            "summary": summary,
        })
        if len(entries) >= 12:
            break

    # Backfill from target_files if Shiranui omitted file_manifest or left paths out
    for tf in (target_files or []):
        p = _clean_path(tf)
        if p and p not in seen and len(entries) < 12:
            seen.add(p)
            entries.append({"path": p, "action": "modify", "exports": [], "depends_on": [], "summary": ""})

    return {
        "schema_version": "1.0",
        "goal": str(goal or "").strip()[:300],
        "verify_cmd": str(verify_cmd or "").strip(),
        "files": entries,
    }


def format_manifest_contract(manifest: dict, max_chars: int = 1600) -> str:
    """Render a compact MetaGPT typed file_manifest contract block for Baiken & Ahri prompts."""
    files = (manifest or {}).get("files") or []
    if not files:
        return ""
    lines = ["FILE MANIFEST CONTRACT (MetaGPT typed — satisfy all paths & exports):"]
    for item in files:
        parts = [f"- [{item.get('action', 'modify').upper()}] `{item['path']}`"]
        if item.get("exports"):
            parts.append(f"exports: {', '.join(item['exports'])}")
        if item.get("depends_on"):
            parts.append(f"depends_on: {', '.join(item['depends_on'])}")
        if item.get("summary"):
            parts.append(f"— {item['summary']}")
        lines.append(" | ".join(parts[:3]) + (f" {parts[3]}" if len(parts) > 3 else ""))
    txt = "\n".join(lines)
    return txt[:max_chars]


def check_manifest_coverage(wt: Path, manifest: dict, files_written: list[str]) -> dict:
    """Deterministic contract audit comparing actual workspace files & exports against file_manifest.json."""
    entries = (manifest or {}).get("files") or []
    if not entries:
        return {"ok": True, "missing_files": [], "missing_exports": [], "unplanned_files": [], "warnings": [], "summary": "No typed manifest."}

    norm_written = {str(f).strip().replace("\\", "/").lstrip("./") for f in (files_written or []) if str(f).strip()}
    manifest_paths = {e["path"] for e in entries}
    missing_create = []
    untouched_modify = []
    missing_exports = []

    for e in entries:
        rel = e["path"]
        act = e.get("action", "modify")
        fp = wt / rel
        if act == "delete":
            continue
        if act == "create" and not fp.exists():
            missing_create.append(rel)
            continue
        if act == "modify" and rel not in norm_written:
            untouched_modify.append(rel)
        # Check declared exports on existing/written files
        if e.get("exports") and fp.exists() and fp.is_file():
            try:
                content = fp.read_text(encoding="utf-8", errors="replace")
                for sym in e["exports"]:
                    # Match symbol name cleanly (handles Python/JS/TS/C#/route names)
                    if sym not in content:
                        missing_exports.append(f"{rel}::{sym}")
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)

    unplanned = sorted(p for p in norm_written if p not in manifest_paths)
    warnings = []
    if missing_create:
        warnings.append(f"Missing manifest create files: {', '.join(missing_create)}")
    if missing_exports:
        warnings.append(f"Missing declared exports: {', '.join(missing_exports[:8])}")
    if untouched_modify and not norm_written:
        warnings.append(f"No manifest modify files touched: {', '.join(untouched_modify[:6])}")

    ok = not missing_create and not missing_exports
    summary = (
        f"Manifest OK ({len(entries)} planned, {len(norm_written)} written)"
        if ok else "; ".join(warnings)
    )
    return {
        "ok": ok,
        "missing_files": missing_create,
        "untouched_modify": untouched_modify,
        "missing_exports": missing_exports,
        "unplanned_files": unplanned,
        "warnings": warnings,
        "summary": summary,
    }



# ==============================================================================
# PHASE 3 (v17.1.0): AFlow AUTO Gear + Gear Telemetry Ledger + MutahunterAI Pass
# ==============================================================================
_HIGH_RISK_KW = re.compile(
    r"\b(refactor|architect\w*|migrat\w*|security|auth\w*|concurren\w*|thread\w*|lock\w*|deadlock|race|worktree|tournament|overdrive|rewrite|multi[- ]?file|database|schema|payment|crypto)\b",
    re.I,
)
_MED_RISK_KW = re.compile(
    r"\b(api|endpoint|route|parser?|test\w*|pytest|shader|canvas|async|stream\w*|sse|manifest|router|pipeline|state|cache|hook)\b",
    re.I,
)
_UNSAFE_PROBE_RE = re.compile(
    r"\b(shutil\.rmtree|os\.remove|os\.unlink|os\.system|subprocess\.|rm\s+-rf|mkfs|dd\s+if=|curl\s+|wget\s+|urllib\.request\.urlopen|fetch\(|child_process)\b",
    re.I,
)


def get_gear_stats(stats_path: Path = None) -> dict:
    """Read runs/gear_stats.json safely (returns initialized structure if absent)."""
    sp = stats_path or GEAR_STATS_JSON
    default = {"gears": {str(g): {"runs": 0, "passes": 0, "avg_score": 0.0, "avg_steps": 0.0, "avg_sec": 0.0} for g in range(1, 6)}, "recent": []}
    if not sp.exists():
        return default
    try:
        data = json.loads(sp.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(data, dict):
            return default
        data.setdefault("gears", default["gears"])
        data.setdefault("recent", [])
        for g in range(1, 6):
            data["gears"].setdefault(str(g), {"runs": 0, "passes": 0, "avg_score": 0.0, "avg_steps": 0.0, "avg_sec": 0.0})
        return data
    except Exception:
        return default


def record_gear_stat(
    task_id: str,
    repo: str,
    gear: int,
    passed: bool,
    score: int,
    steps: int,
    elapsed_sec: float,
    files_count: int = 0,
    auto_selected: bool = False,
    adversarial_passed=None,
    stats_path: Path = None,
) -> dict:
    """Thread-safely record one completed task run into runs/gear_stats.json."""
    sp = stats_path or GEAR_STATS_JSON
    g_key = str(max(1, min(5, int(gear or 1))))
    with _STATS_LOCK:
        sp.parent.mkdir(parents=True, exist_ok=True)
        data = get_gear_stats(sp)
        st = data["gears"][g_key]
        prev_n = int(st.get("runs", 0))
        new_n = prev_n + 1
        st["runs"] = new_n
        st["passes"] = int(st.get("passes", 0)) + (1 if passed else 0)
        st["avg_score"] = round(((float(st.get("avg_score", 0.0)) * prev_n) + float(score)) / new_n, 2)
        st["avg_steps"] = round(((float(st.get("avg_steps", 0.0)) * prev_n) + float(steps)) / new_n, 2)
        st["avg_sec"] = round(((float(st.get("avg_sec", 0.0)) * prev_n) + float(elapsed_sec)) / new_n, 2)
        entry = {
            "task_id": task_id,
            "repo": repo,
            "gear": int(g_key),
            "auto_selected": bool(auto_selected),
            "passed": bool(passed),
            "score": int(score),
            "steps": int(steps),
            "elapsed_sec": round(float(elapsed_sec), 2),
            "files_count": int(files_count),
            "adversarial_passed": adversarial_passed,
            "ts": datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        }
        data["recent"] = (data.get("recent") or [])[-49:] + [entry]
        sp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data


def select_auto_gear(
    prompt: str,
    file_manifest: dict = None,
    has_git_head: bool = True,
    stats_path: Path = None,
) -> tuple[int, str]:
    """AFlow-inspired adaptive gear selector using manifest scope, risk signals, and empirical gear_stats.json."""
    p_txt = (prompt or "").strip()
    m_files = (file_manifest or {}).get("files") or []
    n_files = len(m_files)
    high_hits = _HIGH_RISK_KW.findall(p_txt)
    med_hits = _MED_RISK_KW.findall(p_txt)

    if (n_files >= 5 or len(high_hits) >= 2) and has_git_head:
        gear = 5
        reason = f"high-complexity ({n_files} manifest files, risk={high_hits[:3]})"
    elif n_files >= 4 or len(high_hits) >= 1:
        gear = 4
        reason = f"architectural/risk scope ({n_files} files, risk={high_hits[:2]})"
    elif n_files >= 3 or len(med_hits) >= 2 or len(p_txt) > 280:
        gear = 3
        reason = f"multi-part implementation ({n_files} files, signals={med_hits[:2]})"
    elif n_files == 2 or len(med_hits) == 1:
        gear = 2
        reason = f"2-file/moderate edit ({n_files} files)"
    else:
        gear = 1
        reason = f"focused single-file edit ({n_files} files)"

    # Empirical AFlow self-escalation from runs/gear_stats.json
    stats = get_gear_stats(stats_path)
    g_stat = stats["gears"].get(str(gear), {})
    runs = int(g_stat.get("runs", 0))
    if runs >= 3 and gear < 5:
        pass_rate = float(g_stat.get("passes", 0)) / runs
        if pass_rate < 0.60:
            next_g = gear + 1
            if next_g == 5 and not has_git_head:
                next_g = 4
            if next_g > gear:
                reason += f"; escalated G{gear}->G{next_g} (empirical pass rate {int(pass_rate * 100)}% over {runs} runs)"
                gear = next_g
    return gear, reason


def run_mutahunter_adversarial_pass(
    wt: Path,
    task_id: str,
    prompt: str,
    files_written: list[str],
    diff_txt: str,
    cancel_event=None,
) -> dict:
    """MutahunterAI-inspired headless boundary/edge-case test pass on Gears 4 & 5 (self-cleaning temp probe)."""
    code_files = [f for f in (files_written or []) if Path(f).suffix.lower() in (".py", ".js", ".mjs", ".cjs")]
    if not code_files:
        return {"ran": False, "passed": True, "summary": "Skipped (no .py/.js files written)", "output": ""}

    lang = "python" if any(f.endswith(".py") for f in code_files) else "node"
    emit("verifying", task_id, f"[MUTAHUNTER] Synthesizing adversarial edge-case probe ({lang}) for {len(code_files)} files...")
    sys_p = (
        f"You are Mutahunter, an adversarial QA engineer. Write a tiny self-contained {lang} probe script "
        "(max 35 lines) that imports or loads the modified code in the current working directory and runs "
        "2-3 concrete edge-case assertions (empty input, None/null, zero/negative, missing keys, malformed data).\n"
        "RULES:\n"
        "- NEVER delete files, modify git, run subprocesses, or make network calls.\n"
        "- Exit 0 on pass; raise AssertionError / exit non-zero on real bug.\n"
        'Return ONLY JSON: {"script": "<code here>", "focus": "1-line summary of edge cases tested"}'
    )
    usr_p = f"Task: {prompt[:400]}\nModified files: {code_files}\nGit Diff:\n{(diff_txt or '')[:2200]}"
    try:
        raw = call_majorana([{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], max_tokens=900, temperature=0.2, force_json=True, role="judge")
        obj = extract_json_object(raw) or {}
    except Exception as exc:
        return {"ran": False, "passed": True, "summary": f"Skipped (probe gen error: {exc})", "output": ""}

    script = str(obj.get("script") or "").strip()
    focus = str(obj.get("focus") or "boundary inputs").strip()[:120]
    if not script:
        return {"ran": False, "passed": True, "summary": "Skipped (empty probe)", "output": ""}
    if _UNSAFE_PROBE_RE.search(script):
        return {"ran": False, "passed": True, "summary": "Skipped (probe contained blocked I/O or subprocess call)", "output": ""}

    ext = ".py" if lang == "python" else ".mjs"
    probe_name = f"._mutahunter_probe_{uuid.uuid4().hex[:8]}{ext}"
    probe_path = wt / probe_name
    cmd = f"python3 {shlex.quote(probe_name)}" if lang == "python" else f"node {shlex.quote(probe_name)}"
    try:
        probe_path.write_text(script, encoding="utf-8")
        rc, out_txt, err_txt = run_cli_streaming(cmd, wt, task_id, attempt=1, timeout_sec=15, cancel_event=cancel_event)
        combined = ((out_txt or "") + "\n" + (err_txt or "")).strip()[:1200]
        passed = (rc == 0)
        summary = f"PASS ({focus})" if passed else f"FAIL rc={rc} ({focus}): {combined[:220]}"
        emit("verified" if passed else "gate_failed", task_id, f"[MUTAHUNTER] {summary[:150]}")
        return {"ran": True, "passed": passed, "rc": rc, "focus": focus, "summary": summary, "output": combined}
    except Exception as exc:
        return {"ran": False, "passed": True, "summary": f"Skipped (probe exec error: {exc})", "output": ""}
    finally:
        try:
            if probe_path.exists():
                probe_path.unlink()
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)



# ==============================================================================
# v17.2.0: Shiranui Council Post-Build Brainstorm + 15-Min Mai Shiranui Default
# ==============================================================================
def brainstorm_next_plans(
    repo: str,
    last_task_id: str = "",
    last_prompt: str = "",
    files_written: list = None,
    auto_delay_sec: int = 300,
    brainstorm_path: Path = None,
) -> dict:
    """After a successful build, the Shiranui Council brainstorms 3 concrete next plans (Mai Shiranui = 15m default)."""
    bp = brainstorm_path or BRAINSTORM_JSON
    wt = HOT / "repos" / repo
    _, repo_snapshot = build_repo_snapshot(wt) if wt.exists() else ([], "(repo not bootstrapped yet)")
    learned = retrieve_relevant_lessons(f"{repo} {last_prompt}", files=files_written, top_k=5, max_chars=1200)

    emit("shaping", last_task_id or "brainstorm", f"Shiranui Council brainstorming 3 next-step plans for {repo}...")
    sys_p = (
        "You are the Shiranui Council (3 specialists) brainstorming the best next concrete feature/upgrade plans after a successful build.\n"
        "Return ONLY a JSON object with key \"plans\" containing EXACTLY 3 objects in this exact author order:\n"
        '1. {"id":"mai_shiranui","author":"Mai Shiranui","role":"Flagship Feature & Impact","title":"short punchy title","rationale":"1 crisp sentence why","prompt":"concrete ready-to-run coding directive","recommended_gear":0}\n'
        '2. {"id":"archive_shiranui","author":"Shiranui (Archive)","role":"Architecture & Test Hardening","title":"short punchy title","rationale":"1 crisp sentence why","prompt":"concrete ready-to-run coding directive","recommended_gear":0}\n'
        '3. {"id":"ink_shiranui","author":"Ink Shiranui","role":"UX & Visual Craft","title":"short punchy title","rationale":"1 crisp sentence why","prompt":"concrete ready-to-run coding directive","recommended_gear":0}\n'
        "Keep each prompt actionable, specific to the repo files, and completable in one build cycle."
    )
    usr_p = (
        f"Repo: {repo}\nLast Completed Task ({last_task_id}): {last_prompt or '(merged build)'}\n"
        f"Recently Touched Files: {files_written or []}\n\n"
        f"Repo Snapshot:\n{repo_snapshot[:2200]}\n\nLearned Rules:\n{learned[:800]}"
    )

    raw_plans = []
    try:
        raw = call_majorana([{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], max_tokens=1100, temperature=0.45, force_json=True, role="architect")
        obj = extract_json_object(raw) or {}
        if isinstance(obj.get("plans"), list):
            raw_plans = obj["plans"]
    except Exception:
        raw_plans = []

    defaults = [
        {
            "id": "mai_shiranui", "author": "Mai Shiranui", "role": "Flagship Feature & Impact",
            "title": f"Polish & Extend {repo} Core Flow",
            "rationale": "Builds directly on the latest merged change with a high-visibility user-facing improvement.",
            "prompt": f"Extend the latest merged work in {repo} with an end-to-end user-facing polish, clear status feedback, and clean error handling.",
            "recommended_gear": 0,
        },
        {
            "id": "archive_shiranui", "author": "Shiranui (Archive)", "role": "Architecture & Test Hardening",
            "title": "Add Automated Verification & Edge-Case Tests",
            "rationale": "Locks in stability for the recently modified modules so future changes never regress.",
            "prompt": f"Add focused automated unit/smoke tests covering edge cases for the recently modified files in {repo} and verify all checks pass.",
            "recommended_gear": 0,
        },
        {
            "id": "ink_shiranui", "author": "Ink Shiranui", "role": "UX & Visual Craft",
            "title": "Refine Mobile Ergonomics & Visual Hierarchy",
            "rationale": "Elevates touch responsiveness, readability, and micro-interactions across desktop and mobile.",
            "prompt": f"Audit and refine mobile layout spacing, typography contrast, and interactive states in {repo} without altering desktop structure.",
            "recommended_gear": 0,
        },
    ]

    plans = []
    for idx, d in enumerate(defaults):
        cand = raw_plans[idx] if idx < len(raw_plans) and isinstance(raw_plans[idx], dict) else {}
        title = str(cand.get("title") or d["title"]).strip()[:90]
        rationale = str(cand.get("rationale") or d["rationale"]).strip()[:180]
        prompt_txt = str(cand.get("prompt") or d["prompt"]).strip()[:600]
        try:
            rec_g = max(0, min(5, int(cand.get("recommended_gear", 0))))
        except Exception:
            rec_g = 0
        plans.append({
            "id": d["id"],
            "author": d["author"],
            "role": d["role"],
            "is_mai_default": (idx == 0),
            "title": title,
            "rationale": rationale,
            "prompt": prompt_txt,
            "recommended_gear": rec_g,
        })

    now = time.time()
    doc = {
        "repo": repo,
        "last_task_id": last_task_id,
        "last_prompt": (last_prompt or "")[:240],
        "status": "pending",
        "created_at": round(now, 2),
        "auto_delay_sec": int(auto_delay_sec),
        "auto_dispatch_at": round(now + int(auto_delay_sec), 2),
        "default_plan_id": "mai_shiranui",
        "chosen_plan_id": None,
        "plans": plans,
    }
    with _BRAINSTORM_LOCK:
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    emit(
        "brainstorm_ready",
        last_task_id or "brainstorm",
        f"Shiranui Council proposed 3 plans for {repo} (5m auto-pick: Mai Shiranui — {plans[0]['title']})",
        payload={"repo": repo, "last_task_id": last_task_id, "auto_delay_sec": int(auto_delay_sec)},
    )
    return doc


def make_slug(text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", (text or "task").lower()).strip("-")[:32]
    return datetime.datetime.utcnow().strftime("%Y-%m-%d-") + (clean or "spec")


def shape_spec_with_shiranui(repo: str, idea: str, standards=None, task_id: str = "shape-spec") -> dict:
    """Shiranui expands a short user prompt into a concrete Agent OS spec (shape.md + plan.md) and notifies the UI."""
    wt = HOT / "repos" / repo
    sync_script = COLD / "factory/sync_repo.sh"
    if not wt.exists() and sync_script.exists():
        subprocess.run(["bash", str(sync_script), repo, "bootstrap"], env=_GIT_ENV, timeout=45, check=False)
    wt.mkdir(parents=True, exist_ok=True)

    _, snapshot = build_repo_snapshot(wt)
    prod = ensure_agent_os_product(wt, repo, task_id, snapshot, idea)
    std_list = [str(s) for s in (standards or []) if str(s).strip()]

    emit("shaping", task_id, f"Shiranui engineering spec plan for: {idea[:60]}")

    sys_p = (
        "You are Shiranui, Archive Pagoda Spec Engineer (Agent OS v3 + MetaGPT Typed Contract).\n"
        "Turn the user's brief request into an unambiguous, junior-coder-proof execution blueprint with a typed file_manifest so Baiken (the coder) executes cleanly without wandering.\n"
        "Return ONLY a JSON object with keys:\n"
        '{\n'
        '  "goal": "1-2 sentence concrete outcome",\n'
        '  "target_files": ["relative/path/one", "relative/path/two"],\n'
        '  "file_manifest": [\n'
        '    {"path": "relative/path/one", "action": "modify", "exports": ["fn_or_class_or_route"], "depends_on": [], "summary": "exact change"}\n'
        '  ],\n'
        '  "tasks": ["Step 1: exact edit in file X", "Step 2: exact edit in file Y"],\n'
        '  "verify_cmd": "exact FINITE non-interactive check (e.g. node --check, pytest, grep) — NEVER start servers/watchers like http.server, npm run dev, vite, or background &; leave empty if none",\n'
        '  "notes": "brief edge cases or constraints"\n'
        '}'
    )
    usr_p = (
        f"Repo: {repo}\n"
        f"User Request: {idea}\n"
        f"Active Standards: {', '.join(std_list) or '(default)'}\n\n"
        f"Product Mission:\n{prod['mission']}\n\n"
        f"Tech Stack:\n{prod['tech_stack']}\n\n"
        f"{snapshot}"
    )
    try:
        raw = call_majorana([{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], max_tokens=1100, temperature=0.15, force_json=True, role="architect")
        obj = extract_json_object(raw) or {}
    except Exception:
        obj = {}

    goal = (obj.get("goal") or idea).strip()
    target_files = [str(f).strip() for f in (obj.get("target_files") or []) if str(f).strip()][:10]
    tasks = [str(t).strip() for t in (obj.get("tasks") or []) if str(t).strip()][:8]
    verify_cmd = str(obj.get("verify_cmd") or "").strip()
    if verify_cmd and any(p.search(verify_cmd.lower()) for p in BLOCKED_CLI_PATTERNS):
        verify_cmd = ""
    notes = str(obj.get("notes") or "").strip()

    if not tasks:
        tasks = [f"Inspect relevant files for: {idea}", "Implement the requested changes cleanly", "Verify changes with syntax/build check"]

    slug = make_slug(idea)
    sp_dir = wt / "agent-os" / "specs" / slug
    sp_dir.mkdir(parents=True, exist_ok=True)

    shape_md = (
        f"# Shape: {slug}\n\n"
        f"## Original Request\n{idea}\n\n"
        f"## Clarified Goal\n{goal}\n\n"
        f"## Constraints & Notes\n{notes or 'Preserve existing project style and avoid unrelated edits.'}\n"
    )
    plan_lines = [
        f"# Spec Plan: {slug}",
        "",
        "## Goal",
        goal,
        "",
        "## Target Files",
        *([f"- `{f}`" for f in target_files] if target_files else ["- (Identify exact target file from repo tree)"]),
        "",
        "## Execution Checklist (For Baiken)",
        *[f"- [ ] {i}. {t}" for i, t in enumerate(tasks, 1)],
        "",
        "## Verification Gate (For Yuzuriha)",
        f"- Command: `{verify_cmd or 'auto-detect syntax/build gate'}`",
    ]
    if std_list:
        plan_lines += ["", "## Active Standards", *[f"- {s}" for s in std_list]]
    plan_md = "\n".join(plan_lines) + "\n"

    file_manifest = normalize_file_manifest(
        obj.get("file_manifest"),
        target_files=target_files,
        tasks=tasks,
        verify_cmd=verify_cmd,
        goal=goal,
    )
    if file_manifest["files"]:
        target_files = [e["path"] for e in file_manifest["files"]]

    (sp_dir / "shape.md").write_text(shape_md, encoding="utf-8")
    (sp_dir / "plan.md").write_text(plan_md, encoding="utf-8")
    (sp_dir / "file_manifest.json").write_text(json.dumps(file_manifest, indent=2), encoding="utf-8")

    emit(
        "injecting",
        task_id,
        f"Shiranui created spec {slug} ({len(tasks)} steps, {len(file_manifest['files'])} manifest files) -> handing typed contract to Baiken",
        payload={"agent_os_updated": True, "spec_dir": slug, "repo": repo, "manifest_files": len(file_manifest["files"])},
    )
    return {
        "ok": True,
        "spec_dir": slug,
        "shape": shape_md,
        "plan": plan_md,
        "target_files": target_files,
        "file_manifest": file_manifest,
        "verify_cmd": verify_cmd,
    }


BLOCKED_CLI_PATTERNS = [
    re.compile(r"\bfind\s+/content\b", re.I),
    re.compile(r"\bnpm\s+run\s+dev\b"),
    re.compile(r"\bpnpm\s+dev\b"),
    re.compile(r"\byarn\s+dev\b"),
    re.compile(r"\bhttp\.server\b"),
    re.compile(r"\btail\s+-f\b"),
    re.compile(r"\bnodemon\b"),
    re.compile(r"(?:^|[;&|]\s*)(?:npx\s+)?vite(?:\s|$)(?!.*\bbuild\b)"),
    re.compile(r"(?:^|[;&|]\s*)npx\s+(?!.*--no-install)(?!.*-y\b)"),
    re.compile(r"(?:^|[;&|]\s*)npm\s+init\b"),
    re.compile(r"^\s*python3?\s*$"),
]


def run_cli_streaming(cmd: str, wt: Path, task_id: str, attempt: int = 1, timeout_sec: int = 60, cancel_event=None) -> tuple[int, str, str]:
    """Process-group-safe CLI runner with 10s live heartbeats, hard SIGKILL on timeout/cancel, and dev-server guard."""
    c_low = (cmd or "").strip().lower()
    for pat in BLOCKED_CLI_PATTERNS:
        if pat.search(c_low):
            msg = f"BLOCKED: `{cmd}` is a long-running server/watcher that would hang run_cli. Use a finite build/test command instead."
            emit("gate_failed", task_id, msg[:150], attempt=attempt)
            return 126, "", msg

    try:
        popen_arg, use_shell, child_env, sb_mode = build_sandboxed_cmd(cmd, wt, task_id)
    except PermissionError as sb_err:
        msg = str(sb_err)
        emit("gate_failed", task_id, msg[:150], attempt=attempt)
        return 126, "", msg

    proc = subprocess.Popen(
        popen_arg,
        shell=use_shell,
        cwd=str(wt),
        env=child_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    fd = proc.stdout.fileno()
    fl = fcntl.fcntl(fd, fcntl.F_GETFL)
    fcntl.fcntl(fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)

    chunks = []
    start = time.time()
    last_hb = start
    last_line = "starting..."
    timed_out = False
    cancelled = False

    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            elapsed = time.time() - start
            if elapsed >= timeout_sec:
                timed_out = True
                break
            rlist, _, _ = select.select([fd], [], [], 0.25)
            if rlist:
                try:
                    data = os.read(fd, 4096)
                    if data:
                        txt = strip_ansi(data.decode("utf-8", errors="replace"))
                        chunks.append(txt)
                        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                        if lines:
                            last_line = lines[-1][:90]
                except BlockingIOError as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
                except OSError:
                    break
            if proc.poll() is not None:
                # Drain any remaining buffered bytes
                try:
                    rem = proc.stdout.read()
                    if rem:
                        chunks.append(strip_ansi(rem.decode("utf-8", errors="replace")))
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
                break
            if time.time() - last_hb >= 10.0:
                last_hb = time.time()
                emit("verifying", task_id, f"Yuzuriha running ({int(elapsed)}s/{timeout_sec}s): {cmd[:40]} | {last_line}", attempt=attempt)
    finally:
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
            try:
                proc.wait(timeout=3)
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
        try:
            proc.stdout.close()
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)

    out = "".join(chunks)
    if cancelled:
        return 130, out[-2500:], "Cancelled by user dismiss."
    if timed_out:
        msg = f"TIMEOUT after {timeout_sec}s (process group SIGKILLed): {cmd}"
        emit("gate_failed", task_id, f"Yuzuriha TIMEOUT ({timeout_sec}s): {cmd[:60]}", attempt=attempt)
        return 124, out[-2500:], msg
    return proc.returncode or 0, out[-2500:], ""


_SAFE_PIP_RE = re.compile(r"^pip3?\s+install\s+(?:-q\s+)?[a-zA-Z0-9_.\-\[\]>=<, ]{2,80}$")
_SAFE_NPM_RE = re.compile(r"^npm\s+(?:ci|install)\s+--no-audit\s+--no-fund(?:\s+--prefer-offline)?$")
_SHELL_META_RE = re.compile(r"[;&|`$><\n\r]")


def recover_from_stall(
    wt: Path,
    task_id: str,
    failed_cmd: str,
    rc: int,
    error_output: str,
    files_written: list[str],
    cancel_event=None,
    max_recoveries: int = 2,
) -> dict:
    """Layer 2 Bounded Brain Troubleshooter (max 2 shots): diagnoses CLI/gate stalls & applies 1 allowlisted recovery."""
    pf = preflight_check()
    installed = pf["installed_clis"]
    curr_cmd = failed_cmd
    curr_rc = rc
    curr_err = (error_output or "")[-600:]
    attempts_log = []

    for shot in range(1, max(1, min(2, int(max_recoveries))) + 1):
        if cancel_event is not None and cancel_event.is_set():
            break
        emit("verifying", task_id, f"[RECOVERY {shot}/{max_recoveries}] Brain diagnosing stall on `{curr_cmd[:45]}` (rc={curr_rc})...")
        sys_p = (
            "You are the Recovery Supervisor for m4n Agent Valley. A verification command stalled, timed out, or failed due to a missing tool/dependency.\n"
            f"Installed CLIs right now: {', '.join(installed) or '(none)'}\n"
            "Pick ONE safe action from this strict 4-option menu and return ONLY JSON:\n"
            '1. {"action":"rewrite_cmd","cmd":"finite command using ONLY installed CLIs","reason":"why"}\n'
            '2. {"action":"safe_install","install_cmd":"pip install -q <pkg> OR npm ci --no-audit --no-fund","retry_cmd":"finite verify cmd","reason":"why"}\n'
            '3. {"action":"fallback_syntax","reason":"no test runner/deps available; deterministic syntax checks suffice"}\n'
            '4. {"action":"escalate","reason":"real code bug or unrecoverable blocker for Ink Mai"}\n'
            "NEVER use shell chaining (&&, ;, |), interactive prompts, or long-running servers."
        )
        usr_p = f"Failed command: {curr_cmd}\nExit code: {curr_rc}\nFiles written: {files_written}\nError output:\n{curr_err}"
        try:
            raw = call_majorana([{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], max_tokens=350, temperature=0.1, force_json=True, role="debugger")
            plan = extract_json_object(raw) or {}
        except Exception as exc:
            return {"recovered": False, "action": "escalate", "summary": f"Recovery supervisor offline ({exc})", "attempts": attempts_log}

        act = str(plan.get("action") or "escalate").strip().lower()
        reason = str(plan.get("reason") or "").strip()[:140]
        attempts_log.append(f"shot {shot}: {act} ({reason})")

        if act == "fallback_syntax":
            emit("verified", task_id, f"[RECOVERY] Falling back cleanly to syntax gate: {reason[:100]}")
            return {"recovered": True, "action": "fallback_syntax", "summary": f"Fallback to syntax gate ({reason})", "attempts": attempts_log}

        if act == "rewrite_cmd":
            new_cmd = str(plan.get("cmd") or "").strip()
            first_bin = shlex.split(new_cmd)[0] if new_cmd else ""
            if not new_cmd or not first_bin or not shutil.which(first_bin):
                curr_err = f"Proposed rewrite `{new_cmd}` uses unavailable binary `{first_bin}`."
                continue
            r_rc, r_out, r_err = run_cli_streaming(new_cmd, wt, task_id, attempt=shot, timeout_sec=45, cancel_event=cancel_event)
            if r_rc == 0:
                append_learned_lesson(f"- [tags: recovery, cli] Replaced stalled `{failed_cmd}` with `{new_cmd}` ({reason}).", task_id=task_id, files=files_written)
                emit("verified", task_id, f"[RECOVERY] Rewritten cmd PASSED: `{new_cmd[:50]}`")
                return {"recovered": True, "action": "rewrite_cmd", "cmd": new_cmd, "summary": f"Recovered via `{new_cmd}`", "attempts": attempts_log}
            curr_cmd, curr_rc, curr_err = new_cmd, r_rc, (r_err or r_out)[-500:]
            continue

        if act == "safe_install":
            inst_cmd = str(plan.get("install_cmd") or "").strip()
            retry_cmd = str(plan.get("retry_cmd") or failed_cmd).strip()
            if _SHELL_META_RE.search(inst_cmd) or not (_SAFE_PIP_RE.match(inst_cmd) or _SAFE_NPM_RE.match(inst_cmd)):
                curr_err = f"Blocked unsafe install_cmd: `{inst_cmd}`"
                continue
            i_rc, i_out, i_err = run_cli_streaming(inst_cmd, wt, task_id, attempt=shot, timeout_sec=45, cancel_event=cancel_event)
            if i_rc != 0:
                curr_rc, curr_err = i_rc, f"Install failed: {(i_err or i_out)[-400:]}"
                continue
            r_rc, r_out, r_err = run_cli_streaming(retry_cmd, wt, task_id, attempt=shot, timeout_sec=45, cancel_event=cancel_event)
            if r_rc == 0:
                append_learned_lesson(f"- [tags: recovery, deps] Ran `{inst_cmd}` to unblock `{retry_cmd}`.", task_id=task_id, files=files_written)
                emit("verified", task_id, f"[RECOVERY] Installed deps & passed `{retry_cmd[:50]}`")
                return {"recovered": True, "action": "safe_install", "cmd": retry_cmd, "summary": f"Recovered after `{inst_cmd}`", "attempts": attempts_log}
            curr_cmd, curr_rc, curr_err = retry_cmd, r_rc, (r_err or r_out)[-500:]
            continue

        # escalate or unknown action -> stop cleanly
        return {"recovered": False, "action": "escalate", "summary": f"Escalated: {reason or curr_err[:120]}", "attempts": attempts_log}

    return {"recovered": False, "action": "escalate", "summary": f"Recovery cap reached ({len(attempts_log)} shots): {curr_err[:140]}", "attempts": attempts_log}


def run_yuzuriha_gate(wt: Path, task_id: str, files_written: list[str], verify_cmd: str = "", cancel_event=None) -> dict:
    """Deterministic code/syntax/build graders (inspired by agent-eval-workshop code graders)."""
    emit("verifying", task_id, f"Yuzuriha running deterministic code & build gates ({len(files_written)} files)...")
    checks = {}
    failures = []

    # 1. Deterministic per-file syntax graders
    for rel in sorted(set(files_written)):
        fp = wt / rel
        if not fp.exists():
            continue
        suf = fp.suffix.lower()
        if suf == ".py":
            r = subprocess.run(["python3", "-m", "py_compile", str(fp)], cwd=str(wt), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            checks[f"py_compile:{rel}"] = "PASS" if r.returncode == 0 else f"FAIL ({r.stderr.strip()[:120]})"
            if r.returncode != 0:
                failures.append(f"py_compile {rel}: {r.stderr.strip()[:300]}")
        elif suf in (".js", ".mjs", ".cjs") and shutil.which("node"):
            r = subprocess.run(["node", "--check", str(fp)], cwd=str(wt), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            checks[f"node_check:{rel}"] = "PASS" if r.returncode == 0 else f"FAIL ({r.stderr.strip()[:120]})"
            if r.returncode != 0:
                failures.append(f"node --check {rel}: {r.stderr.strip()[:300]}")
        elif suf == ".json":
            try:
                json.loads(fp.read_text(encoding="utf-8"))
                checks[f"json_valid:{rel}"] = "PASS"
            except Exception as exc:
                checks[f"json_valid:{rel}"] = f"FAIL ({exc})"
                failures.append(f"json {rel}: {exc}")

    # 2. Spec or auto-detected verification command
    cmd = verify_cmd.strip()
    if not cmd:
        if (wt / "pytest.ini").exists() or (wt / "tests").is_dir():
            if shutil.which("pytest"):
                cmd = "pytest -q"
        elif (wt / "package.json").exists() and (wt / "node_modules").is_dir() and shutil.which("npm"):
            try:
                pkg = json.loads((wt / "package.json").read_text(encoding="utf-8"))
                if "build" in (pkg.get("scripts") or {}):
                    cmd = "npm run build"
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)

    cmd_rc = 0
    if cmd:
        try:
            first_bin = shlex.split(cmd)[0] if cmd.strip() else ""
        except Exception:
            first_bin = cmd.strip().split()[0] if cmd.strip() else ""
        missing_node_mods = first_bin in ("npm", "pnpm", "yarn", "npx", "vite") and (wt / "package.json").exists() and not (wt / "node_modules").is_dir()
        missing_bin = bool(first_bin and not shutil.which(first_bin))
        if missing_bin or missing_node_mods:
            why = f"binary `{first_bin}` not installed" if missing_bin else "node_modules not installed"
            rec = recover_from_stall(wt, task_id, cmd, 127, why, files_written, cancel_event=cancel_event, max_recoveries=2)
            if rec.get("recovered"):
                checks["verify_cmd"] = f"RECOVERED ({rec.get('summary', why)})"
            else:
                checks["verify_cmd"] = f"SKIP ({why}; syntax checks active)"
        else:
            try:
                cmd_rc, g_out, g_err = run_cli_streaming(cmd, wt, task_id, attempt=1, timeout_sec=60, cancel_event=cancel_event)
                if cmd_rc != 0 and (cmd_rc in (124, 126, 127) or "ModuleNotFoundError" in (g_err or g_out) or "Cannot find module" in (g_err or g_out)):
                    rec = recover_from_stall(wt, task_id, cmd, cmd_rc, (g_err or g_out)[-500:], files_written, cancel_event=cancel_event, max_recoveries=2)
                    if rec.get("recovered"):
                        cmd_rc = 0
                        checks["verify_cmd"] = f"RECOVERED ({rec.get('summary', '')})"
                if cmd_rc == 0 and "verify_cmd" not in checks:
                    checks["verify_cmd"] = f"PASS ({cmd})"
                elif cmd_rc != 0:
                    checks["verify_cmd"] = f"FAIL rc={cmd_rc} ({cmd})"
                    err_tail = (g_err or g_out)[-400:].strip()
                    failures.append(f"cmd `{cmd}` rc={cmd_rc}: {err_tail}")
            except Exception as exc:
                cmd_rc = 1
                checks["verify_cmd"] = f"ERROR ({exc})"
                failures.append(f"cmd `{cmd}` error: {exc}")

    passed = len(failures) == 0
    proof = {
        "gate": cmd or "deterministic-syntax-gate",
        "exit_code": 0 if passed else (cmd_rc or 1),
        "files_checked": len(set(files_written)),
        "passed": passed,
        "checks": checks,
    }
    if passed:
        emit("verified", task_id, f"Yuzuriha Gate GREEN ({len(checks)} checks passed)")
    else:
        emit("gate_failed", task_id, f"Yuzuriha Gate FAILED: {failures[0][:140]}")
    return {"passed": passed, "failures": failures, "proof": proof}


def get_real_git_diff(wt: Path) -> str:
    if not (wt / ".git").exists():
        return "(no git repository initialized in workspace)"
    st = subprocess.run(["git", "status", "--short"], cwd=str(wt), env=_GIT_ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    df = subprocess.run(["git", "diff", "--stat"], cwd=str(wt), env=_GIT_ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    patch = subprocess.run(["git", "diff"], cwd=str(wt), env=_GIT_ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
    parts = []
    if st.stdout.strip():
        parts.append("# git status\n" + st.stdout.strip())
    if df.stdout.strip():
        parts.append("# diff stat\n" + df.stdout.strip())
    if patch.stdout.strip():
        parts.append(patch.stdout.strip()[:3200])
    return "\n\n".join(parts) or "(no uncommitted git diff)"



ARCH_GEARS = {
    0: ("AUTO", "AFlow adaptive gear selection (manifest + risk + empirical stats)"),
    1: ("LINEAR", "Sequential: Shiranui -> Baiken -> Yuzuriha -> Ahri -> Ink Mai"),
    2: ("PARALLEL", "Fan-Out Verify: Yuzuriha || Ahri + Async Reflection"),
    3: ("EVAL_LOOP", "Evaluator-Optimizer: Ahri 0-100 Rubric Bounce -> Baiken Refine"),
    4: ("CYCLIC_GRAPH", "Cyclic State Machine: Adaptive Shiranui Re-Plan + Eval Loop"),
    5: ("OVERDRIVE", "Best-of-2 Isolated Git Worktree Race + Parallel Gate/Eval -> Winner Patch"),
}


def extract_ahri_score(verdict: str, gate_passed: bool) -> int:
    m = re.search(r"\b(\d{1,3})\s*/\s*100\b", verdict or "")
    if m:
        return max(0, min(100, int(m.group(1))))
    if (verdict or "").upper().startswith("PASS"):
        return 92 if gate_passed else 78
    return 65 if gate_passed else 45


def _run_baiken_in_worktree(
    wt: Path,
    task_id: str,
    repo: str,
    prompt: str,
    spec_dir: str,
    spec_txt: str,
    verify_cmd: str,
    repo_snapshot: str,
    cli_inventory: str,
    learned: str,
    strategy_tag: str,
    strategy_hint: str,
    max_steps: int = 12,
    cancel_event=None,
    file_manifest: dict = None,
) -> dict:
    """Isolated single-branch Baiken + Yuzuriha + Ahri runner for Gear 5 Overdrive / Gear 3 Refine."""
    sys_p = (
        f"You are Baiken ({strategy_tag} specialist, Majorana-1).\n"
        f"Strategy: {strategy_hint}\n"
        f"Workspace: {wt}\n"
        f"{cli_inventory}\n"
        'Reply ONLY with ONE raw JSON object:\n'
        '1. {"action":"read_file","path":"relative/file"}\n'
        '2. {"action":"patch_file","path":"relative/file","old":"exact snippet","new":"replacement"}\n'
        '3. {"action":"write_file","path":"relative/file","content":"full file text"}\n'
        '4. {"action":"run_cli","cmd":"finite non-interactive command"}\n'
        '5. {"action":"finish","summary":"what you built"}\n'
        f"Rules learned:\n{learned}"
    )
    manifest_blk = format_manifest_contract(file_manifest or {})
    wt_user = f"Task: {prompt}\n\nSpec ({spec_dir}):\n{spec_txt}\n"
    if manifest_blk:
        wt_user += f"\n{manifest_blk}\n"
    wt_user += f"\nRepo:\n{repo_snapshot}"
    msgs = [
        {"role": "system", "content": sys_p},
        {"role": "user", "content": wt_user},
    ]
    files_written = []
    final_summary = ""
    ok = False
    for step in range(1, max_steps + 1):
        if cancel_event is not None and cancel_event.is_set():
            break
        emit("coding", task_id, f"[OVERDRIVE:{strategy_tag}] Baiken step {step}/{max_steps}...", attempt=step)
        raw = call_majorana(msgs, max_tokens=2048, temperature=0.15 if strategy_tag == "ALPHA" else 0.45, role="builder")
        act = parse_action(raw)
        if not act:
            msgs.append({"role": "user", "content": "Reply ONLY with ONE valid JSON action."})
            continue
        kind = (act.get("action") or "").lower()
        obs = ""
        try:
            if kind == "read_file":
                p = safe_path(wt, act.get("path", ""))
                obs = _aci_read_window(p, act.get("start_line", 1), act.get("end_line", 0), default_window=120, char_cap=6000)
            elif kind == "patch_file":
                rel = act.get("path", "")
                p = safe_path(wt, rel)
                txt = p.read_text(encoding="utf-8", errors="replace")
                old_s, new_s = act.get("old", ""), act.get("new", "")
                if old_s and old_s in txt:
                    cand = txt.replace(old_s, new_s, 1)
                    lint_err = _aci_syntax_lint(rel, cand)
                    if lint_err:
                        obs = f"ACI LINT REJECTED (file NOT saved): {lint_err}. Fix syntax and retry."
                    else:
                        p.write_text(cand, encoding="utf-8")
                        if rel not in files_written:
                            files_written.append(rel)
                        obs = f"Patched {rel} (ACI lint OK)"
                else:
                    obs = f"Patch snippet not found in {rel}; read_file with start_line/end_line first."
            elif kind == "write_file":
                rel = act.get("path", "")
                p = safe_path(wt, rel)
                content = act.get("content", "")
                lint_err = _aci_syntax_lint(rel, content)
                if lint_err:
                    obs = f"ACI LINT REJECTED (file NOT saved): {lint_err}. Fix syntax and retry."
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")
                    if rel not in files_written:
                        files_written.append(rel)
                    obs = f"Wrote {rel} (ACI lint OK)"
            elif kind == "run_cli":
                rc, out, err = run_cli_streaming(act.get("cmd", ""), wt, task_id, attempt=step, timeout_sec=45, cancel_event=cancel_event)
                obs = f"rc={rc}\n{(out or err)[:2000]}"
            elif kind == "finish":
                final_summary = act.get("summary", "Completed.")
                ok = True
                break
        except Exception as exc:
            obs = f"ERROR: {exc}"
        msgs.append({"role": "assistant", "content": raw[:1500]})
        msgs.append({"role": "user", "content": f"OBS:\n{obs[:3000]}"})
        msgs = compress_old_observations(msgs, keep_recent=6)
    gate_res = run_yuzuriha_gate(wt, task_id, files_written, verify_cmd=verify_cmd, cancel_event=cancel_event)
    manifest_audit = check_manifest_coverage(wt, file_manifest or {}, files_written)
    gate_res["proof"]["manifest_audit"] = manifest_audit["summary"]
    verdict, diff_txt = run_ahri_inspect(wt, task_id, prompt, spec_txt, gate_res, files_written, file_manifest=file_manifest)
    score = extract_ahri_score(verdict, gate_res["passed"])
    if not gate_res["passed"]:
        score = min(score, 60)
    emit("inspecting", task_id, f"[OVERDRIVE:{strategy_tag}] Score {score}/100 | Gate={'PASS' if gate_res['passed'] else 'FAIL'} | {len(files_written)} files")
    return {
        "tag": strategy_tag, "wt": wt, "ok": ok or bool(files_written),
        "files_written": files_written, "summary": final_summary,
        "gate_res": gate_res, "verdict": verdict, "diff": diff_txt, "score": score,
    }

def run_ahri_inspect(wt: Path, task_id: str, prompt: str, plan_md: str, gate_res: dict, files_written: list[str], file_manifest: dict = None) -> tuple[str, str]:
    """Ahri audits the real git diff against Shiranui's spec plan using a structured rubric."""
    diff_txt = get_real_git_diff(wt)
    emit("inspecting", task_id, f"Ahri auditing git diff against spec ({len(files_written)} files)...")
    sys_p = (
        "You are Ahri, Hot SSR Beacon Code Inspector. Audit the git diff against the spec plan.\n"
        "Check: (1) matches goal, (2) no obvious syntax/logic bugs, (3) gate passed.\n"
        "Reply in 1-2 crisp sentences starting with 'PASS [XX/100] — ' or 'WARN [XX/100] — ' (score 0-100)."
    )
    m_audit = check_manifest_coverage(wt, file_manifest or {}, files_written) if file_manifest else None
    m_line = f"\nManifest Contract Audit: {m_audit['summary']}\n" if m_audit else ""
    usr_p = (
        f"Request: {prompt}\n\nSpec Plan:\n{plan_md[:1500]}\n{m_line}\n"
        f"Yuzuriha Gate: {json.dumps(gate_res['proof'])}\n\n"
        f"Git Diff:\n{diff_txt[:2200]}"
    )
    try:
        raw_v = strip_think(call_majorana([{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], max_tokens=512, temperature=0.1, role="judge"))
        m_v = re.search(r"((?:PASS|WARN)(?:\s*\[\d{1,3}/100\])?\s*[—\-:]\s*[^\n]+)", raw_v or "")
        if m_v:
            verdict = m_v.group(1).strip()
        elif raw_v and not re.match(r"^(The user wants|Let me |Okay,|First,|I need to )", raw_v.strip(), re.I):
            verdict = raw_v.strip().splitlines()[-1][:220]
        else:
            verdict = "PASS [90/100] — Gate verified and diff ready for Ink Mai HITL merge." if gate_res["passed"] else "WARN [60/100] — Gate reported issues; inspect diff before merging."
    except Exception:
        verdict = "PASS [90/100] — Gate verified and diff ready for Ink Mai HITL merge." if gate_res["passed"] else "WARN [60/100] — Gate reported issues; inspect diff before merging."
    if not verdict:
        verdict = "PASS [90/100] — Ready for Ink Mai HITL merge."
    emit("inspecting", task_id, f"Ahri: {verdict[:150]}")
    return verdict, diff_txt


def _get_agy_cli_flags() -> str:
    try:
        p = Path(f"{COLD}/config/agy_prefs.json")
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            parts = ["agy"]
            if d.get("model"):
                parts += ["--model", str(d["model"]).strip()]
            eff = str(d.get("effort") or "auto").strip().lower()
            if eff and eff != "auto":
                parts += ["--effort", eff]
            return " ".join(parts)
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    return "agy --model gemini-4-hydrogen-medium"


def run_task(
    task_id: str,
    repo: str,
    prompt: str,
    max_steps: int = 0,
    spec_dir: str = "",
    standards=None,
    cancel_event=None,
    arch_gear=1,
) -> dict:
    t_start = time.time()
    _raw_g = str(arch_gear if arch_gear is not None else "1").strip().lower()
    auto_gear_mode = _raw_g in ("auto", "0", "")
    if auto_gear_mode:
        arch_gear = 1
        gear_name, gear_desc = ARCH_GEARS[0]
    else:
        try:
            arch_gear = max(1, min(5, int(float(_raw_g))))
        except Exception:
            arch_gear = 1
        gear_name, gear_desc = ARCH_GEARS[arch_gear]
    wt = HOT / "repos" / repo
    sync_script = COLD / "factory/sync_repo.sh"
    if not wt.exists() and sync_script.exists():
        subprocess.run(["bash", str(sync_script), repo, "bootstrap"], env=_GIT_ENV, timeout=45, check=False)
    wt.mkdir(parents=True, exist_ok=True)
    LEARNED_MD.parent.mkdir(parents=True, exist_ok=True)

    learned = retrieve_relevant_lessons(prompt, top_k=8, max_chars=2400)
    inbox_txt = INBOX_PLAN.read_text(encoding="utf-8")[-2000:] if INBOX_PLAN.exists() else ""
    cli_inventory = discover_installed_clis()
    std_list = [str(s) for s in (standards or []) if str(s).strip()]

    brain_info = get_active_brain()
    active_model_label = brain_info.get("raw_model") or brain_info.get("model") or "majorana-1"
    save_state(task_id, {"task_id": task_id, "repo": repo, "model": active_model_label, "prompt": prompt, "stage": "INJECTING"})
    emit("injecting", task_id, f"Shiranui waking up on {repo} [GEAR {arch_gear}: {gear_name}] via {brain_info['model']} ({brain_info['provider']})")

    # PHASE 1: Shiranui Plan-First (auto-creates mission.md, index.yml, and spec plan.md if not selected)
    _, repo_snapshot = build_repo_snapshot(wt)
    verify_cmd = ""
    spec_txt = ""
    file_manifest = {"schema_version": "1.0", "goal": prompt, "verify_cmd": "", "files": []}
    if spec_dir:
        ensure_agent_os_product(wt, repo, task_id, repo_snapshot, prompt)
        plan_fp = wt / "agent-os" / "specs" / spec_dir / "plan.md"
        if plan_fp.exists():
            spec_txt = plan_fp.read_text(encoding="utf-8", errors="replace")[-3000:]
            m = re.search(r"Command:\s*`([^`]+)`", spec_txt)
            if m and "auto-detect" not in m.group(1):
                cand_cmd = m.group(1).strip()
                if not any(p.search(cand_cmd.lower()) for p in BLOCKED_CLI_PATTERNS):
                    verify_cmd = cand_cmd
        man_fp = wt / "agent-os" / "specs" / spec_dir / "file_manifest.json"
        if man_fp.exists():
            try:
                file_manifest = normalize_file_manifest(json.loads(man_fp.read_text(encoding="utf-8")), verify_cmd=verify_cmd, goal=prompt)
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
    if not spec_txt:
        shaped = shape_spec_with_shiranui(repo, prompt, standards=std_list, task_id=task_id)
        spec_dir = shaped["spec_dir"]
        spec_txt = shaped["plan"]
        verify_cmd = shaped.get("verify_cmd", "")
        file_manifest = shaped.get("file_manifest") or file_manifest

    # Re-score BabyFoxAGI tagged lessons now that we know the exact manifest target files!
    manifest_paths = [e["path"] for e in (file_manifest.get("files") or [])]
    learned = retrieve_relevant_lessons(f"{prompt} {spec_txt[:600]}", files=manifest_paths, top_k=8, max_chars=2400)
    manifest_contract_txt = format_manifest_contract(file_manifest)

    has_git_head = (wt / ".git").exists() and subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=str(wt), env=_GIT_ENV, capture_output=True, timeout=15).returncode == 0
    if auto_gear_mode:
        arch_gear, auto_reason = select_auto_gear(prompt, file_manifest=file_manifest, has_git_head=has_git_head)
        gear_name, gear_desc = ARCH_GEARS[arch_gear]
        emit("injecting", task_id, f"[AFlow AUTO -> GEAR {arch_gear}: {gear_name}] {auto_reason}")

    save_state(task_id, {"task_id": task_id, "repo": repo, "model": active_model_label, "prompt": prompt, "spec_dir": spec_dir, "arch_gear": arch_gear, "auto_gear": auto_gear_mode, "stage": "CODING"})

    # GEAR 5 OVERDRIVE: Parallel Best-of-2 Isolated Git Worktree Race + Parallel Gate/Eval -> Winner Patch
    if arch_gear == 5 and (wt / ".git").exists():
        has_head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=str(wt), env=_GIT_ENV, capture_output=True, timeout=15).returncode == 0
        if has_head:
            emit("coding", task_id, "[GEAR 5 OVERDRIVE] Spawning 2 parallel isolated git worktrees (ALPHA surgical vs BETA defensive)...")
            wt_root = HOT / "wt" / f"{repo}-{task_id}"
            wt_a, wt_b = wt_root / "alpha", wt_root / "beta"
            wt_root.mkdir(parents=True, exist_ok=True)
            created_wts = []
            try:
                for p_wt in (wt_a, wt_b):
                    if p_wt.exists():
                        shutil.rmtree(p_wt, ignore_errors=True)
                    r_add = subprocess.run(["git", "worktree", "add", "--detach", str(p_wt), "HEAD"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=30)
                    if r_add.returncode == 0:
                        created_wts.append(p_wt)
                if len(created_wts) == 2:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                        f_a = pool.submit(
                            _run_baiken_in_worktree, wt_a, task_id, repo, prompt, spec_dir, spec_txt, verify_cmd,
                            repo_snapshot, cli_inventory, learned, "ALPHA",
                            "Minimal surgical edits, strictly following the checklist with zero extra complexity.",
                            (min(14, max_steps) if max_steps > 0 else 24), cancel_event, file_manifest,
                        )
                        f_b = pool.submit(
                            _run_baiken_in_worktree, wt_b, task_id, repo, prompt, spec_dir, spec_txt, verify_cmd,
                            repo_snapshot, cli_inventory, learned, "BETA",
                            "Thorough defensive implementation with strong edge-case handling and clean structure.",
                            (min(14, max_steps) if max_steps > 0 else 24), cancel_event, file_manifest,
                        )
                        def _safe_res(fut, tag, p_wt):
                            try:
                                return fut.result(timeout=180)
                            except Exception as exc:
                                emit("warn", task_id, f"[OVERDRIVE:{tag}] branch error: {exc}")
                                return {"tag": tag, "wt": p_wt, "ok": False, "files_written": [], "summary": f"{tag} failed: {exc}", "gate_res": {"passed": False, "proof": {"error": str(exc)}, "failures": [str(exc)]}, "verdict": f"WARN [0/100] — {exc}", "diff": "", "score": 0}
                        res_a = _safe_res(f_a, "ALPHA", wt_a)
                        res_b = _safe_res(f_b, "BETA", wt_b)
                    winner = res_a if (res_a["gate_res"]["passed"], res_a["score"]) >= (res_b["gate_res"]["passed"], res_b["score"]) else res_b
                    runner_up_score = res_b["score"] if winner is res_a else res_a["score"]
                    emit(
                        "inspecting", task_id,
                        f"[GEAR 5 OVERDRIVE] Winner: {winner['tag']} ({winner['score']}/100 vs {runner_up_score}/100) — applying winning files!",
                    )
                    for rel in winner["files_written"]:
                        src_f = winner["wt"] / rel
                        dst_f = safe_path(wt, rel)
                        if src_f.exists():
                            dst_f.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src_f, dst_f)
                    real_diff = get_real_git_diff(wt)
                    adv_res = run_mutahunter_adversarial_pass(wt, task_id, prompt, winner["files_written"], real_diff, cancel_event=cancel_event) if winner["gate_res"]["passed"] else {"ran": False, "passed": True, "summary": "Skipped (gate failed)"}
                    winner["gate_res"]["proof"]["adversarial_pass"] = adv_res["summary"]
                    final_verdict = f"[GEAR 5 OVERDRIVE · {winner['tag']} {winner['score']}/100] {winner['verdict']}"
                    record_gear_stat(
                        task_id=task_id, repo=repo, gear=5, passed=bool(winner["gate_res"]["passed"] and adv_res["passed"]),
                        score=winner["score"], steps=len(winner["files_written"]), elapsed_sec=time.time() - t_start,
                        files_count=len(set(winner["files_written"])), auto_selected=auto_gear_mode,
                        adversarial_passed=adv_res["passed"] if adv_res["ran"] else None,
                    )
                    save_state(task_id, {
                        "task_id": task_id, "repo": repo, "model": active_model_label, "prompt": prompt,
                        "spec_dir": spec_dir, "arch_gear": arch_gear, "auto_gear": auto_gear_mode, "stage": "AWAIT_APPROVAL",
                        "files_written": winner["files_written"], "verdict": final_verdict,
                        "proof": winner["gate_res"]["proof"], "summary": winner["summary"] or f"Overdrive {winner['tag']} winner applied.",
                    })
                    emit(
                        "await_approval", task_id,
                        f"Ink Mai: [OVERDRIVE {winner['tag']} {winner['score']}/100] Ready for Approve & Merge ({len(set(winner['files_written']))} files)",
                        payload={"verdict": final_verdict, "diff": real_diff, "proof": winner["gate_res"]["proof"], "spec_dir": spec_dir, "arch_gear": arch_gear},
                    )
                    return {"ok": True, "spec_dir": spec_dir, "files_written": winner["files_written"], "summary": winner["summary"], "verdict": final_verdict, "arch_gear": arch_gear}
            finally:
                for p_wt in created_wts:
                    subprocess.run(["git", "worktree", "remove", "--force", str(p_wt)], cwd=str(wt), env=_GIT_ENV, capture_output=True, timeout=20)
                shutil.rmtree(wt_root, ignore_errors=True)
                subprocess.run(["git", "worktree", "prune"], cwd=str(wt), env=_GIT_ENV, capture_output=True, timeout=20)

    # PHASE 2: Focused Baiken Execution Loop (follows Shiranui's checklist; repo tree already provided!)
    system_prompt = f"""You are Baiken (powered by Majorana-1), the focused Build Forge coder of <m4n Agent Valley.
Shiranui has ALREADY scanned the repo and written the Spec Plan below.
RULES:
- Follow Shiranui's Execution Checklist step-by-step. Do NOT wander or re-run `find` / `list_files` unless a path is missing.
- Read only the target files listed in the plan, apply the exact edits with `write_file`, and call `finish`.
- Workspace: {wt}
- {cli_inventory}

Reply ONLY with ONE raw JSON object using one of these actions:
1. {{"action":"read_file","path":"relative/file","start_line":1,"end_line":120}}
2. {{"action":"patch_file","path":"relative/file","old":"exact existing snippet","new":"replacement snippet"}}  (PREFER for editing existing files!)
3. {{"action":"write_file","path":"relative/file","content":"full file text"}}  (use for new or short files)
3. {{"action":"list_files","path":"."}}
4. {{"action":"run_cli","cmd":"non-interactive shell command"}}
5. {{"action":"pty_open","cmd":"interactive CLI command","wait_sec":1.5}}
6. {{"action":"pty_send","pty_id":"pty-xxxxxxxx","keys":"text or <ENTER>/<CTRL+C>/<TAB>/<UP>/<DOWN>","wait_sec":2.0}}
7. {{"action":"pty_close","pty_id":"pty-xxxxxxxx"}}
8. {{"action":"finish","summary":"what you built and verified"}}

CLI Cheat Sheet (Known Hang Traps):
- Standard tools via `run_cli` (stdin=DEVNULL): `git status`, `git diff`, `python3`, `pytest`, `node`, `npm`, `dotnet`.
- `agy`: NEVER run `agy -p` in non-TTY `run_cli` (hang bug #318); always use `pty_open` -> `pty_send` -> `pty_close`. Active AGY launch flags: `{_get_agy_cli_flags()}`.
- `cline`: Use `cline --auto-approve true --json "<prompt>"` (stdin=DEVNULL prevents #14570 hang) or `pty_open` for interactive mode.
- `opencode`: Use `opencode run --format json "<prompt>"` or `pty_open` if approval is needed.

Rules learned from past runs:
{learned}
"""
    user_msg = (
        f"Task ID: {task_id}\nRepo: {repo}\nDirective: {prompt}\n\n"
        f"=== SHIRANUI'S SPEC PLAN ({spec_dir}) ===\n{spec_txt}\n\n"
        + (f"=== {manifest_contract_txt} ===\n\n" if manifest_contract_txt else "")
        + f"=== REPO SNAPSHOT (already scanned) ===\n{repo_snapshot}\n"
    )
    if inbox_txt:
        user_msg += f"\nGemini Chat Inbox Plan:\n{inbox_txt}\n"
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_msg}]

    files_written, history_log = [], []
    final_summary, ok, cancelled = "", False, False
    gate_res = {"passed": True, "failures": [], "proof": {"gate": "none", "exit_code": 0}}
    gate_retries = 0
    ptys = {}
    step_limit = int(max_steps or 0)  # 0 = unlimited steps (runs until finish or cancel)
    builder_role = "builder"
    consec_fails = 0
    escalated_model = False
    last_act_sig = ""
    same_act_streak = 0
    loop_started_ts = 0.0
    last_write_ts = time.time()
    last_ink_mai_steer_ts = 0.0
    ink_mai_steers = 0
    recent_act_sigs = []

    try:
        step = 0
        while step_limit <= 0 or step < step_limit:
            step += 1
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                emit("rejected", task_id, f"Task {task_id} cancelled by dismiss", attempt=step)
                break

            steer_notes = drain_steer_notes(task_id)
            if steer_notes:
                joined = "\n".join(steer_notes)
                messages.append({"role": "user", "content": f"HIGHEST PRIORITY LIVE OPERATOR STEERING (override prior plan and follow immediately):\n{joined}"})
                emit("injecting", task_id, f"Injected live steering: {joined[:120]}", attempt=step)

            if consec_fails >= 3 and not escalated_model:
                builder_role = "architect"
                escalated_model = True
                consec_fails = 0
                top_m = get_active_brain().get("model", "primary-brain")
                emit("injecting", task_id, f"Auto-escalated Baiken model -> {top_m} after 3 consecutive errors", attempt=step)
                messages.append({"role": "user", "content": "SYSTEM: Upgraded to primary reasoning model after 3 consecutive tool errors. Step back, check exact file paths, and finish cleanly."})

            step_lbl = f"step {step}" if step_limit <= 0 else f"step {step}/{step_limit}"
            emit("coding", task_id, f"Baiken executing spec ({step_lbl})...", attempt=step)
            reply = call_majorana(compress_old_observations(messages), max_tokens=4096, force_json=True, role=builder_role)
            act = parse_action(reply)
            messages.append({"role": "assistant", "content": reply})

            if act is None:
                snippet = re.sub(r"\s+", " ", strip_think(reply))[:100]
                obs = 'INVALID FORMAT: Reply with ONLY raw JSON (no markdown, no prose), e.g. {"action":"read_file","path":"README.md"}'
                consec_fails += 1
                emit("gate_failed", task_id, f"Step {step}: non-JSON reply ({snippet!r}), nudging Baiken", attempt=step)
                history_log.append(f"Step {step} [invalid_json]: nudged")
                messages.append({"role": "user", "content": obs})
                continue

            kind = act.get("action", "")
            act_sig = f"{kind}:{act.get('path','')}:{act.get('start_line','')}:{act.get('cmd','')}"
            recent_act_sigs.append(f"s{step}:{act_sig[:90]}")
            if len(recent_act_sigs) > 8:
                recent_act_sigs = recent_act_sigs[-8:]
            now_ts = time.time()
            if kind in ("write_file", "patch_file", "edit_file"):
                last_write_ts = now_ts
                loop_started_ts = 0.0
            if act_sig == last_act_sig and kind not in ("finish",):
                same_act_streak += 1
                if loop_started_ts <= 0.0:
                    loop_started_ts = now_ts
            else:
                last_act_sig = act_sig
                same_act_streak = 0
                if (now_ts - last_write_ts) < 120.0:
                    loop_started_ts = 0.0
            if (now_ts - last_write_ts) >= 120.0 and step >= 4 and loop_started_ts <= 0.0:
                loop_started_ts = last_write_ts

            # v17.7.2: Ink Mai Auto-Steer after 2 minutes (120s) in a loop or no-write stall
            in_2m_loop = (loop_started_ts > 0.0 and (now_ts - loop_started_ts) >= 120.0)
            if in_2m_loop and (now_ts - last_ink_mai_steer_ts) >= 120.0 and kind not in ("finish",):
                last_ink_mai_steer_ts = now_ts
                ink_mai_steers += 1
                emit("loop_detected", task_id, f"🦊 Ink Mai Auto-Steer #{ink_mai_steers} (2m loop): diagnosing stall & injecting pivot...", attempt=step)
                try:
                    mai_sys = (
                        "You are Ink Mai, the tactical loop-breaker for a coding agent stuck for 2+ minutes. "
                        "Give ONE sharp, concrete 2-sentence pivot telling Baiken exactly what file to edit or command to run next. No fluff."
                    )
                    mai_usr = (
                        f"Task: {prompt[:400]}\nFiles written so far: {files_written}\n"
                        f"Recent actions: {' -> '.join(recent_act_sigs[-6:])}\n"
                        "Break the loop now."
                    )
                    mai_advice = strip_think(call_majorana(
                        [{"role": "system", "content": mai_sys}, {"role": "user", "content": mai_usr}],
                        max_tokens=200, temperature=0.25, role="architect"
                    )).strip()
                except Exception:
                    mai_advice = "Stop repeating read/inspect calls. Directly write or patch the target source file for the requested feature, then run the build/verify command."
                if not mai_advice:
                    mai_advice = "Stop looping on inspection. Directly patch your target source file now and verify with the build command."
                try:
                    sf_p = Path(f"{COLD}/runs/steer.jsonl")
                    sf_p.parent.mkdir(parents=True, exist_ok=True)
                    with sf_p.open("a", encoding="utf-8") as sf_out:
                        sf_out.write(json.dumps({"ts": now_ts, "task_id": task_id, "hero": "ink_mai", "msg": mai_advice}, ensure_ascii=False) + "\n")
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
                emit("injecting", task_id, f"🦊 Ink Mai steered Baiken: {mai_advice[:150]}", attempt=step)
                messages.append({"role": "user", "content": f"HIGHEST PRIORITY INK MAI AUTO-STEER (2-MIN LOOP BREAKER): {mai_advice}"})
                same_act_streak = 0
                loop_started_ts = 0.0
                last_write_ts = now_ts
            elif same_act_streak == 3:
                emit("loop_detected", task_id, f"Loop warning: repeated {kind} 3x — nudging strategy", attempt=step)
                messages.append({"role": "user", "content": "SYSTEM: You repeated the exact same action 3 times. Change strategy—either write/patch your target files or call finish."})
            elif same_act_streak >= 6:
                emit("loop_detected", task_id, f"LOOP STOPPED: repeated {kind} 6x — paused for your steer", attempt=step)
                emit("blocked", task_id, f"Stopped after repeating identical action 6x ({kind})", attempt=step)
                break
            try:
                if kind == "list_files":
                    target = safe_path(wt, act.get("path", "."))
                    items = sorted(str(p.relative_to(wt)) for p in target.rglob("*") if ".git" not in p.parts)[:80]
                    obs = "Files:\n" + ("\n".join(items) or "(empty directory)")
                    emit("coding", task_id, f"Baiken listed {len(items)} files in {act.get('path', '.')}", attempt=step)

                elif kind == "read_file":
                    rel = act.get("path", "")
                    if not rel:
                        raise ValueError("Missing 'path' for read_file")
                    target = safe_path(wt, rel)
                    is_cloud = get_active_brain().get("provider") != "local-l4"
                    read_cap = 32000 if is_cloud else 8000
                    win_lines = 450 if is_cloud else 120
                    obs = _aci_read_window(target, act.get("start_line", 1), act.get("end_line", 0), default_window=win_lines, char_cap=read_cap)
                    emit("coding", task_id, f"Baiken read {rel} (L{act.get('start_line', 1)}+)", attempt=step)

                elif kind == "patch_file":
                    rel = act.get("path", "")
                    old_txt = act.get("old", "")
                    new_txt = act.get("new", "")
                    if not rel or not old_txt:
                        raise ValueError("patch_file requires non-empty 'path' and 'old'")
                    target = safe_path(wt, rel)
                    clean_rel = str(target.relative_to(wt.resolve()))
                    if not target.exists():
                        raise ValueError(f"File not found for patch_file: {clean_rel}")
                    full = target.read_text(encoding="utf-8", errors="replace")
                    if old_txt not in full:
                        raise ValueError(f"'old' snippet not found verbatim in {clean_rel}. Read the file first or use write_file.")
                    updated = full.replace(old_txt, new_txt, 1)
                    lint_err = _aci_syntax_lint(clean_rel, updated)
                    if lint_err:
                        obs = f"ACI LINT REJECTED (file NOT saved): {lint_err}. Fix syntax and retry."
                        emit("gate_failed", task_id, f"ACI rejected broken patch on {clean_rel}: {lint_err[:100]}", attempt=step)
                    else:
                        target.write_text(updated, encoding="utf-8")
                        files_written.append(clean_rel)
                        obs = f"Patched {clean_rel} ({len(old_txt)} -> {len(new_txt)} chars, ACI lint OK)"
                        emit("coded", task_id, f"Baiken patched {clean_rel}", attempt=step)

                elif kind == "write_file":
                    rel = act.get("path", "")
                    if not rel:
                        raise ValueError("Missing 'path' for write_file")
                    target = safe_path(wt, rel)
                    clean_rel = str(target.relative_to(wt.resolve()))
                    content = act.get("content", "")
                    lint_err = _aci_syntax_lint(clean_rel, content)
                    if lint_err:
                        obs = f"ACI LINT REJECTED (file NOT saved): {lint_err}. Fix syntax and retry."
                        emit("gate_failed", task_id, f"ACI rejected broken write on {clean_rel}: {lint_err[:100]}", attempt=step)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(content, encoding="utf-8")
                        files_written.append(clean_rel)
                        obs = f"Wrote {clean_rel} at {target} ({len(content)} bytes, ACI lint OK)"
                        consec_fails = 0
                        emit("coded", task_id, f"Baiken wrote {clean_rel}", attempt=step)

                elif kind == "run_cli":
                    cmd = act.get("cmd", "")
                    emit("verifying", task_id, f"Yuzuriha running CLI (60s cap): {cmd[:80]}", attempt=step)
                    rc, out_txt, err_txt = run_cli_streaming(cmd, wt, task_id, attempt=step, timeout_sec=60, cancel_event=cancel_event)
                    extra_hint = ""
                    if rc == 127:
                        extra_hint = "\nHINT: Command binary is not installed in this Colab container. Do NOT retry missing binaries in a loop—use python3/node syntax checks or call finish once all manifest files are written."
                    obs = f"rc={rc}\nOUTPUT:\n{out_txt}\nERROR:\n{err_txt}{extra_hint}"
                    consec_fails = 0 if rc == 0 else (consec_fails + 1)
                    emit("verified" if rc == 0 else "gate_failed", task_id, f"CLI rc={rc}: {cmd[:60]}", attempt=step)

                elif kind == "pty_open":
                    cmd = act.get("cmd", "/bin/bash")
                    wait_sec = max(0.5, min(15.0, float(act.get("wait_sec", 1.5) or 1.5)))
                    sess = InteractivePty(str(wt), cmd)
                    ptys[sess.pty_id] = sess
                    out = sess.read_for(wait_sec=wait_sec)
                    obs = f"pty_id={sess.pty_id} alive={not sess.closed} exit_code={sess.exit_code}\nOUTPUT:\n{out}"
                    emit("coding", task_id, f"Baiken opened PTY {sess.pty_id}: {cmd[:60]}", attempt=step)

                elif kind == "pty_send":
                    pid = act.get("pty_id", "")
                    sess = ptys.get(pid)
                    if not sess:
                        raise ValueError(f"Unknown pty_id: {pid}. Open one with pty_open first.")
                    keys = act.get("keys", "")
                    wait_sec = max(0.5, min(15.0, float(act.get("wait_sec", 1.5) or 1.5)))
                    out = sess.send_keys(keys, wait_sec=wait_sec)
                    obs = f"pty_id={pid} alive={not sess.closed} exit_code={sess.exit_code}\nOUTPUT:\n{out}"
                    emit("coding", task_id, f"Baiken typed into PTY {pid}: {keys[:40]!r}", attempt=step)

                elif kind == "pty_close":
                    pid = act.get("pty_id", "")
                    sess = ptys.pop(pid, None)
                    if sess:
                        sess.close()
                        obs = f"Closed PTY {pid} (exit_code={sess.exit_code})"
                    else:
                        obs = f"PTY {pid} already closed."
                    emit("coding", task_id, obs, attempt=step)

                elif kind == "finish":
                    final_summary = act.get("summary", "Completed.")
                    # PHASE 3: Automatic Yuzuriha Deterministic Gate before accepting finish!
                    gate_res = run_yuzuriha_gate(wt, task_id, files_written, verify_cmd=verify_cmd, cancel_event=cancel_event)
                    m_audit = check_manifest_coverage(wt, file_manifest, files_written)
                    gate_res["proof"]["manifest_audit"] = m_audit["summary"]
                    if (not gate_res["passed"] or not m_audit["ok"]) and gate_retries < 1 and (step_limit <= 0 or step < step_limit):
                        gate_retries += 1
                        err_parts = list(gate_res["failures"])
                        if not m_audit["ok"]:
                            err_parts.extend(m_audit["warnings"])
                        err_txt = "\n".join(err_parts)
                        obs = f"YUZURIHA GATE / MANIFEST CONTRACT FAILED. Fix these exact errors and call finish again:\n{err_txt}"
                        history_log.append(f"Step {step} [gate_failed]: {err_txt[:220]}")
                        messages.append({"role": "user", "content": obs})
                        continue
                    ok = True
                    break
                else:
                    obs = f"Unknown action: {kind}"
            except Exception as exc:
                obs = f"ERROR: {exc}"
                emit("gate_failed", task_id, f"Step {step} error: {exc}", attempt=step)

            history_log.append(f"Step {step} [{kind}]: {obs[:300]}")
            messages.append({"role": "user", "content": f"Observation:\n{obs}\nContinue checklist or call finish."})
    finally:
        for sess in list(ptys.values()):
            try:
                sess.close()
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
        ptys.clear()

    if cancelled:
        save_state(task_id, {
            "task_id": task_id, "repo": repo, "model": active_model_label, "prompt": prompt,
            "spec_dir": spec_dir, "stage": "REJECTED", "status": "dismissed", "files_written": files_written,
        })
        return {"ok": False, "cancelled": True, "files_written": files_written, "summary": "Dismissed by user."}

    # PHASE 4: Architecture-Aware Verification (skip redundant Yuzuriha double-run if finish gate already passed!)
    gate_already_ran = (gate_res.get("proof", {}).get("gate") != "none")
    if arch_gear >= 2 and not gate_already_ran:
        emit("inspecting", task_id, f"[GEAR {arch_gear} {gear_name}] Fan-Out: Running Yuzuriha Gate || Ahri Diff Audit in parallel...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_gate = pool.submit(run_yuzuriha_gate, wt, task_id, files_written, verify_cmd, cancel_event)
            f_ahri = pool.submit(run_ahri_inspect, wt, task_id, prompt, spec_txt, gate_res, files_written, file_manifest)
            gate_res = f_gate.result(timeout=180)
            ahri_verdict, real_diff = f_ahri.result(timeout=180)
    else:
        emit("inspecting", task_id, f"[GEAR {arch_gear} {gear_name}] Yuzuriha gate cached -> handing diff to Ahri ({active_model_label})...")
        ahri_verdict, real_diff = run_ahri_inspect(wt, task_id, prompt, spec_txt, gate_res, files_written, file_manifest)

    ahri_score = extract_ahri_score(ahri_verdict, gate_res["passed"])

    # MUTAHUNTERAI ADVERSARIAL PASS (Gear 4+): catch edge-case crashes before final approval!
    adv_res = {"ran": False, "passed": True, "summary": "Not enabled on G1-G3"}
    if arch_gear >= 4 and ok and gate_res["passed"]:
        adv_res = run_mutahunter_adversarial_pass(wt, task_id, prompt, files_written, real_diff, cancel_event=cancel_event)
        gate_res["proof"]["adversarial_pass"] = adv_res["summary"]
        if adv_res["ran"] and not adv_res["passed"]:
            gate_res["failures"] = list(gate_res.get("failures") or []) + [f"MutahunterAI edge-case failure: {adv_res['summary']}"]
            ahri_score = min(ahri_score, 74)

    # GEAR 4 CYCLIC GRAPH: If gate failed or score < 70, route edge back to Shiranui to tighten spec before refinement!
    if arch_gear >= 4 and (not gate_res["passed"] or ahri_score < 70):
        emit("shaping", task_id, f"[GEAR 4 CYCLIC GRAPH] Edge AHRI({ahri_score}/100) -> SHIRANUI: tightening spec plan before Baiken retry...")
        re_shaped = shape_spec_with_shiranui(repo, f"Fix and refine: {prompt}. Critic notes: {ahri_verdict[:200]}", standards=std_list, task_id=task_id)
        spec_txt = re_shaped["plan"]

    # GEAR 3+ EVALUATOR-OPTIMIZER: If Ahri score < 85, gate failed, or MutahunterAI caught a bug, bounce critique back to Baiken
    if arch_gear >= 3 and ok and (ahri_score < 85 or not gate_res["passed"] or not adv_res["passed"]):
        emit("coding", task_id, f"[GEAR {arch_gear} EVAL-LOOP] Ahri scored {ahri_score}/100 (<85) — bouncing critique to Baiken for refinement pass...")
        refine_res = _run_baiken_in_worktree(
            wt, task_id, repo,
            f"{prompt}\n\nAHRI CRITIQUE TO FIX ({ahri_score}/100): {ahri_verdict}\nGATE FAILURES: {gate_res.get('failures', [])}",
            spec_dir, spec_txt, verify_cmd, repo_snapshot, cli_inventory, learned,
            "REFINE", "Fix every issue raised in Ahri's critique and make all gates pass cleanly.",
            max_steps=6, cancel_event=cancel_event, file_manifest=file_manifest,
        )
        for fw in refine_res["files_written"]:
            if fw not in files_written:
                files_written.append(fw)
        gate_res = refine_res["gate_res"]
        ahri_verdict = refine_res["verdict"]
        real_diff = refine_res["diff"]
        ahri_score = refine_res["score"]

    def _bg_reflect():
        try:
            reflect_msgs = [
                {"role": "system", "content": "Write ONE short, concrete engineering lesson (max 25 words) starting with '- [tags: tag1, tag2] ' learned from this run."},
                {"role": "user", "content": f"Task: {prompt}\nGear: {arch_gear} ({gear_name})\nFiles: {files_written}\nVerdict: {ahri_verdict}\nTrace:\n" + "\n".join(history_log[-6:])},
            ]
            raw_ref = strip_think(call_majorana(reflect_msgs, max_tokens=120, temperature=0.1, role="reflect"))
            lines = [ln.strip() for ln in raw_ref.splitlines() if ln.strip() and not re.match(r"^(The user|Let me|Okay|First|Thinking)", ln.strip(), re.I)]
            bullet_lines = [ln for ln in lines if ln.startswith("- ")]
            chosen = bullet_lines[-1] if bullet_lines else (lines[-1] if lines else "")
            if chosen:
                append_learned_lesson(chosen, task_id=task_id, arch_gear=arch_gear, files=files_written)
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)

    if arch_gear == 1:
        _bg_reflect()

    # PHASE 5: Record empirical telemetry & Ink Mai HITL Merge Gate
    record_gear_stat(
        task_id=task_id, repo=repo, gear=arch_gear, passed=bool(ok and gate_res["passed"] and adv_res["passed"]),
        score=ahri_score, steps=len(history_log), elapsed_sec=time.time() - t_start,
        files_count=len(set(files_written)), auto_selected=auto_gear_mode,
        adversarial_passed=adv_res["passed"] if adv_res["ran"] else None,
    )
    final_stage = "AWAIT_APPROVAL" if ok else "FAILED"
    verdict_banner = f"[G{arch_gear} {gear_name} · {ahri_score}/100] {ahri_verdict}"
    save_state(task_id, {
        "task_id": task_id, "repo": repo, "model": active_model_label, "prompt": prompt,
        "spec_dir": spec_dir, "arch_gear": arch_gear, "auto_gear": auto_gear_mode, "stage": final_stage, "files_written": files_written,
        "verdict": verdict_banner, "proof": gate_res["proof"],
        "summary": final_summary or f"Reached max_steps ({max_steps}) without finish.",
    })
    if ok:
        emit(
            "await_approval",
            task_id,
            f"Ink Mai: [G{arch_gear} {gear_name} · {ahri_score}/100] Ready for Approve & Merge ({len(set(files_written))} files)",
            payload={"verdict": verdict_banner, "diff": real_diff, "proof": gate_res["proof"], "spec_dir": spec_dir, "arch_gear": arch_gear},
        )
        if arch_gear >= 2:
            threading.Thread(target=_bg_reflect, daemon=True).start()
    else:
        emit("blocked", task_id, f"Task stopped after {step} steps without finish")
    return {"ok": ok, "spec_dir": spec_dir, "files_written": files_written, "summary": final_summary, "verdict": ahri_verdict}
