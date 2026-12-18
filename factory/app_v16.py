#!/usr/bin/env python3
"""
m4n Factory x Agent OS v3 — HTTP + SSE Server (Port 8765, v17.2.0)
Serves Kintsugi Agent Valley UI (`valley_v16.html`), real Shiranui Plan-First endpoints,
New Project Creator + GitHub auto-push, sandboxed File Explorer, and Live HTML Preview.
"""
import base64
import datetime
import glob
import hashlib
import http.server
import importlib.util
import json
import mimetypes
import os
import pathlib
import queue
import re
import shutil
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import logging as _logging
_VLOG = _logging.getLogger('m4n_valley')

COLD = os.environ.get("COLD", "/content/drive/MyDrive/colab_agent_workspace")
HOT = os.environ.get("HOT", "/content/hot")
PORT = 8765
IDLE_TIMEOUT_SEC = 900
LLM_BASE = "http://127.0.0.1:11434"
EVENTS_LOG = f"{COLD}/runs/events.jsonl"
PROPOSALS_DIR = f"{COLD}/runs/proposals"
PROFILES_DIR = f"{COLD}/profiles"
EVOLVE = f"{COLD}/factory/evolve.py"
SERVE_SCRIPT = f"{COLD}/factory/serve_model.sh"
SYNC_SCRIPT = f"{COLD}/factory/sync_repo.sh"

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".godot", ".next", "bin", "obj"}

TASK_Q: queue.Queue = queue.Queue()
CANCEL_EVENT = threading.Event()
STATE = {"task_id": None, "repo": None, "model": None, "switching_model": False}
LAST_ACTIVITY = time.time()


_BRAIN_MOD = None
_BRAIN_MOD_MTIME = 0.0
_BRAIN_MOD_LOCK = threading.Lock()


def load_brain_module():
    global _BRAIN_MOD, _BRAIN_MOD_MTIME
    mod_path = f"{COLD}/factory/majorana_brain.py"
    with _BRAIN_MOD_LOCK:
        mtime = os.path.getmtime(mod_path) if os.path.exists(mod_path) else 0.0
        if _BRAIN_MOD is not None and mtime == _BRAIN_MOD_MTIME:
            return _BRAIN_MOD
        spec = importlib.util.spec_from_file_location("majorana_brain", mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _BRAIN_MOD = mod
        _BRAIN_MOD_MTIME = mtime
        return mod


_AUTOSIM_MOD = None
_AUTOSIM_MOD_MTIME = 0.0
_AUTOSIM_MOD_LOCK = threading.Lock()


def load_autosim_module():
    global _AUTOSIM_MOD, _AUTOSIM_MOD_MTIME
    mod_path = f"{COLD}/factory/autosim_engine.py"
    with _AUTOSIM_MOD_LOCK:
        mtime = os.path.getmtime(mod_path) if os.path.exists(mod_path) else 0.0
        if _AUTOSIM_MOD is not None and mtime == _AUTOSIM_MOD_MTIME:
            return _AUTOSIM_MOD
        spec = importlib.util.spec_from_file_location("autosim_engine", mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _AUTOSIM_MOD = mod
        _AUTOSIM_MOD_MTIME = mtime
        return mod


_EVENT_LOCK = threading.Lock()
_GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def _parse_arch_gear(raw_val) -> int:
    s = str(raw_val if raw_val is not None else "1").strip().lower()
    if s in ("auto", "0", ""):
        return 0
    try:
        return max(1, min(5, int(float(s))))
    except Exception:
        return 1


def append_event(stage: str, task_id: str, msg: str, payload: dict = None):
    os.makedirs(os.path.dirname(EVENTS_LOG), exist_ok=True)
    ev = {"ts": datetime.datetime.utcnow().strftime("%H:%M:%S"), "stage": stage, "task_id": task_id, "detail": msg, "msg": msg}
    if payload:
        ev["payload"] = payload
    with _EVENT_LOCK:
        with open(EVENTS_LOG, "a", encoding="utf-8") as ef:
            ef.write(json.dumps(ev, ensure_ascii=False) + "\n")



OP_PROGRESS = {"active": False, "op": "", "label": "", "pct": 0, "stage": "idle", "detail": "", "ts": 0.0}


def set_op_progress(op: str, label: str, pct: int, stage: str = "working", detail: str = "", active: bool = True):
    """Update live operation progress and broadcast via SSE events.jsonl."""
    pct_clamped = max(0, min(100, int(pct)))
    OP_PROGRESS.update({
        "active": bool(active),
        "op": str(op),
        "label": str(label),
        "pct": pct_clamped,
        "stage": str(stage),
        "detail": str(detail or label),
        "ts": time.time(),
    })
    try:
        append_event("op_progress", op, f"{label} ({pct_clamped}%)", payload=dict(OP_PROGRESS))
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)



import html as _html_mod
import smtplib as _smtplib
from email.mime.multipart import MIMEMultipart as _MIMEMultipart
from email.mime.text import MIMEText as _MIMEText

GMAIL_PREFS_FILE = f"{COLD}/config/gmail_prefs.json"
_GMAIL_SENT_DEDUP: set[str] = set()
_GMAIL_LAST_STATUS = {"last_sent": "", "last_subject": "", "last_error": ""}


def _read_secrets_dict() -> dict:
    p = pathlib.Path(f"{COLD}/config/secrets.json")
    return read_json(str(p)) if p.exists() else {}


def _write_secrets_dict(d: dict):
    p = pathlib.Path(f"{COLD}/config/secrets.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


_KNOWN_SECRET_KEYS = (
    "GEMINI_API_KEY",
    "NVIDIA_API_KEY",
    "GROQ_API_KEY",
    "CEREBRAS_API_KEY",
    "MISTRAL_API_KEY",
    "HF_TOKEN",
    "CLOUDFLARE_API_TOKEN",
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
)
_GDRIVE_FOLDER_CACHE: dict[tuple[str, str], str] = {}
PAUSED_EVENT = threading.Event()


def _gdrive_token() -> str:
    return (os.environ.get("GDRIVE_ACCESS_TOKEN") or "").strip()


def _gdrive_is_mounted() -> bool:
    return str(COLD).startswith("/content/drive")


def _gdrive_api_json(method: str, url: str, body: bytes | None = None, content_type: str = "application/json") -> dict | None:
    tok = _gdrive_token()
    if not tok:
        return None
    headers = {"Authorization": f"Bearer {tok}"}
    if body is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except Exception as exc:
        _VLOG.debug("gdrive api %s failed: %s", method, exc)
        return None


def _gdrive_find_or_create_folder(name: str, parent_id: str | None = None) -> str | None:
    cache_key = (parent_id or "root", name)
    if cache_key in _GDRIVE_FOLDER_CACHE:
        return _GDRIVE_FOLDER_CACHE[cache_key]
    escaped = name.replace("\\", "\\\\").replace("'", "\\'")
    q_parts = ["trashed = false", "mimeType = 'application/vnd.google-apps.folder'", f"name = '{escaped}'"]
    if parent_id:
        q_parts.append(f"'{parent_id}' in parents")
    qs = urllib.parse.urlencode({"spaces": "drive", "pageSize": "5", "q": " and ".join(q_parts), "fields": "files(id,name)"})
    res = _gdrive_api_json("GET", f"https://www.googleapis.com/drive/v3/files?{qs}")
    files = (res or {}).get("files") or []
    if files:
        fid = files[0].get("id")
        if fid:
            _GDRIVE_FOLDER_CACHE[cache_key] = fid
            return fid
    meta: dict = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        meta["parents"] = [parent_id]
    created = _gdrive_api_json("POST", "https://www.googleapis.com/drive/v3/files?fields=id", json.dumps(meta).encode("utf-8"))
    fid = (created or {}).get("id")
    if fid:
        _GDRIVE_FOLDER_CACHE[cache_key] = fid
    return fid


def _gdrive_upsert_bytes(rel_parts: list[str], data: bytes, mime_type: str = "application/octet-stream") -> bool:
    if not _gdrive_token() or not rel_parts:
        return False
    parent_id = _gdrive_find_or_create_folder("colab_agent_workspace", None)
    if not parent_id:
        return False
    for folder_name in rel_parts[:-1]:
        parent_id = _gdrive_find_or_create_folder(folder_name, parent_id)
        if not parent_id:
            return False
    fname = rel_parts[-1]
    escaped = fname.replace("\\", "\\\\").replace("'", "\\'")
    q = f"trashed = false and name = '{escaped}' and '{parent_id}' in parents and mimeType != 'application/vnd.google-apps.folder'"
    qs = urllib.parse.urlencode({"spaces": "drive", "pageSize": "5", "q": q, "fields": "files(id,name)"})
    found = _gdrive_api_json("GET", f"https://www.googleapis.com/drive/v3/files?{qs}")
    existing_id = ((found or {}).get("files") or [{}])[0].get("id")
    boundary = f"m4n_drive_{int(time.time() * 1000)}"
    meta = {"name": fname} if existing_id else {"name": fname, "parents": [parent_id]}
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{json.dumps(meta)}\r\n"
        f"--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8") + data + f"\r\n--{boundary}--".encode("utf-8")
    url = (
        f"https://www.googleapis.com/upload/drive/v3/files/{urllib.parse.quote(existing_id)}?uploadType=multipart&fields=id"
        if existing_id
        else "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id"
    )
    res = _gdrive_api_json("PATCH" if existing_id else "POST", url, body, f"multipart/related; boundary={boundary}")
    return bool(res and res.get("id"))


def _gdrive_sync_repo_to_drive(repo: str, rel_files: list[pathlib.Path]) -> dict:
    if _gdrive_is_mounted() or not _gdrive_token():
        return {"attempted": False, "uploaded": 0}
    clean = safe_repo_name(repo)
    cold_repo = pathlib.Path(COLD) / "repos" / clean
    uploaded = 0
    for rel in rel_files[:120]:
        fp = cold_repo / rel
        if not fp.exists() or not fp.is_file():
            continue
        try:
            if fp.stat().st_size > 4_000_000:
                continue
            ctype, _ = mimetypes.guess_type(str(fp))
            parts = ["repos", clean] + list(rel.parts)
            if _gdrive_upsert_bytes(parts, fp.read_bytes(), ctype or "application/octet-stream"):
                uploaded += 1
        except Exception:
            continue
    repos_cfg = pathlib.Path(COLD) / "config" / "repos.json"
    if repos_cfg.exists():
        try:
            _gdrive_upsert_bytes(["config", "repos.json"], repos_cfg.read_bytes(), "application/json")
        except Exception:
            pass
    return {"attempted": True, "uploaded": uploaded}


def get_gmail_config() -> dict:
    sec = _read_secrets_dict()
    prefs = read_json(GMAIL_PREFS_FILE) if os.path.exists(GMAIL_PREFS_FILE) else {}
    app_pw = (
        os.environ.get("GMAIL_APP_PASSWORD")
        or sec.get("GMAIL_APP_PASSWORD")
        or sec.get("gmail_app_password")
        or ""
    ).strip().replace(" ", "")
    gmail_to = (
        prefs.get("gmail_to")
        or os.environ.get("GMAIL_TO")
        or sec.get("GMAIL_TO")
        or sec.get("gmail_to")
        or ""
    ).strip()
    gmail_user = (
        prefs.get("gmail_user")
        or os.environ.get("GMAIL_USER")
        or sec.get("GMAIL_USER")
        or sec.get("gmail_user")
        or gmail_to
    ).strip()
    valley_url = (
        prefs.get("valley_url")
        or os.environ.get("VALLEY_PUBLIC_URL")
        or sec.get("VALLEY_PUBLIC_URL")
        or ""
    ).strip()
    webhook_url = (
        prefs.get("webhook_url")
        if "webhook_url" in prefs else (
            os.environ.get("GMAIL_WEBHOOK_URL")
            or sec.get("GMAIL_WEBHOOK_URL")
            or ""
        )
    ).strip()
    enabled = bool(prefs.get("enabled", True))
    return {
        "enabled": enabled,
        "configured": bool(webhook_url or (app_pw and gmail_user and gmail_to)),
        "has_app_password": bool(app_pw),
        "has_webhook": bool(webhook_url),
        "webhook_url": webhook_url,
        "transport": "webhook" if webhook_url else ("smtp" if app_pw else "none"),
        "gmail_user": gmail_user,
        "gmail_to": gmail_to,
        "valley_url": valley_url,
        "app_password": app_pw,
        "last_sent": _GMAIL_LAST_STATUS["last_sent"],
        "last_subject": _GMAIL_LAST_STATUS["last_subject"],
        "last_error": _GMAIL_LAST_STATUS["last_error"],
    }


def _send_gmail_now(subject: str, html_body: str, plain_body: str, force: bool = False) -> dict:
    import ssl as _ssl_mod
    import urllib.request as _urlreq
    cfg = get_gmail_config()
    if not force and not cfg["enabled"]:
        return {"ok": False, "skipped": True, "reason": "Gmail notifications disabled"}
    if not cfg["configured"]:
        err = "Configure either an Apps Script Webhook URL or Google App Password in the Email modal."
        _GMAIL_LAST_STATUS["last_error"] = err
        return {"ok": False, "error": err}

    # Route 1: HTTPS Apps Script Webhook (port 443 — never blocked by Colab/GCP firewalls)
    if cfg.get("webhook_url"):
        try:
            payload = json.dumps({
                "to": cfg["gmail_to"],
                "subject": subject,
                "html": html_body,
                "plain": plain_body,
            }).encode("utf-8")
            req = _urlreq.Request(
                cfg["webhook_url"],
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "m4n-Agent-Valley/17.6.2"},
                method="POST",
            )
            with _urlreq.urlopen(req, timeout=20) as resp:
                resp_txt = resp.read().decode("utf-8", errors="ignore")[:300]
                if resp.status >= 400:
                    raise RuntimeError(f"Webhook HTTP {resp.status}: {resp_txt}")
            _GMAIL_LAST_STATUS.update({
                "last_sent": datetime.datetime.utcnow().isoformat() + "Z",
                "last_subject": subject,
                "last_error": "",
            })
            return {"ok": True, "sent_to": cfg["gmail_to"], "subject": subject, "transport": "webhook"}
        except Exception as wh_exc:
            if not cfg.get("has_app_password"):
                _GMAIL_LAST_STATUS["last_error"] = f"Webhook error: {wh_exc}"
                return {"ok": False, "error": f"Webhook error: {wh_exc}"}

    # Route 2 & 3: SMTP_SSL (port 465 first — bypasses Colab 587 STARTTLS drops), then 587 fallback
    msg = _MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"m4n Agent Valley <{cfg['gmail_user']}>"
    msg["To"] = cfg["gmail_to"]
    msg.attach(_MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(_MIMEText(html_body, "html", "utf-8"))
    raw_msg = msg.as_string()
    last_err = None
    ssl_ctx = _ssl_mod.create_default_context()

    for mode, port in (("ssl465", 465), ("tls587", 587)):
        try:
            if mode == "ssl465":
                with _smtplib.SMTP_SSL("smtp.gmail.com", port, timeout=15, context=ssl_ctx) as server:
                    server.ehlo()
                    server.login(cfg["gmail_user"], cfg["app_password"])
                    server.sendmail(cfg["gmail_user"], [cfg["gmail_to"]], raw_msg)
            else:
                with _smtplib.SMTP("smtp.gmail.com", port, timeout=15) as server:
                    server.ehlo()
                    server.starttls(context=ssl_ctx)
                    server.ehlo()
                    server.login(cfg["gmail_user"], cfg["app_password"])
                    server.sendmail(cfg["gmail_user"], [cfg["gmail_to"]], raw_msg)
            _GMAIL_LAST_STATUS.update({
                "last_sent": datetime.datetime.utcnow().isoformat() + "Z",
                "last_subject": subject,
                "last_error": "",
            })
            return {"ok": True, "sent_to": cfg["gmail_to"], "subject": subject, "transport": mode}
        except Exception as exc:
            last_err = exc
            # Don't retry 587 if credentials themselves were rejected
            if isinstance(exc, _smtplib.SMTPAuthenticationError):
                break

    err_str = str(last_err)
    if "unexpectedly closed" in err_str.lower() or "timed out" in err_str.lower() or "refused" in err_str.lower():
        err_str = f"Colab blocked SMTP 465/587 ({err_str}). Paste an Apps Script Webhook URL (port 443) above to bypass!"
    _GMAIL_LAST_STATUS["last_error"] = err_str
    return {"ok": False, "error": err_str}


def send_gmail_async(subject: str, html_body: str, plain_body: str, dedup_key: str = ""):
    if dedup_key and dedup_key in _GMAIL_SENT_DEDUP:
        return
    if dedup_key:
        _GMAIL_SENT_DEDUP.add(dedup_key)
    def _runner():
        res = _send_gmail_now(subject, html_body, plain_body)
        if res.get("ok"):
            append_event("injecting", "gmail-notify", f"Sent Gmail alert -> {res.get('sent_to')}: {subject[:70]}")
    threading.Thread(target=_runner, daemon=True).start()


def _gmail_shell(title: str, badge_text: str, badge_color: str, inner_html: str) -> str:
    cfg = get_gmail_config()
    btn_html = (
        f'<p style="margin:18px 0 0 0;"><a href="{_html_mod.escape(cfg["valley_url"])}" '
        f'style="display:inline-block;padding:10px 18px;border-radius:8px;background:#2a5c45;color:#ffffff;'
        f'text-decoration:none;font-weight:700;font-size:13px;">Open Agent Valley</a></p>'
    ) if cfg.get("valley_url") else ""
    return (
        '<!DOCTYPE html><html><body style="margin:0;padding:18px;background:#f7f4ec;font-family:Inter,Arial,sans-serif;color:#1f2937;">'
        '<div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #d5dfd2;border-radius:12px;overflow:hidden;">'
        '<div style="background:#1c2520;padding:16px 20px;color:#f5f0e4;">'
        f'<span style="display:inline-block;padding:3px 9px;border-radius:99px;background:{badge_color};color:#ffffff;font-size:11px;font-weight:700;letter-spacing:0.04em;">{_html_mod.escape(badge_text)}</span>'
        f'<h2 style="margin:8px 0 0 0;font-size:18px;color:#f5f0e4;">{_html_mod.escape(title)}</h2>'
        '</div>'
        f'<div style="padding:18px 20px;font-size:14px;line-height:1.55;">{inner_html}{btn_html}</div>'
        '<div style="padding:10px 20px;background:#f2f6f0;border-top:1px solid #d5dfd2;font-size:11px;color:#4b5563;">'
        'm4n Agent Valley v17.6.0 &middot; Automated Workshop Notification</div>'
        '</div></body></html>'
    )


def notify_gmail_hitl(state_doc: dict):
    tid = state_doc.get("task_id", "task")
    repo = state_doc.get("repo", "repo")
    files = state_doc.get("files_written") or []
    verdict = str(state_doc.get("verdict") or "Ready for review")
    summary = str(state_doc.get("summary") or "")
    zero_warn = ""
    if not files:
        zero_warn = (
            '<div style="padding:10px 14px;margin:0 0 14px 0;border-radius:8px;background:#fef2f2;'
            'border:1.5px solid #ef4444;color:#991b1b;font-weight:700;">'
            'Warning: 0 code files were changed in this run. Review carefully or click Reject so Evolve learns from it.</div>'
        )
    files_html = (
        '<ul style="margin:6px 0 12px 0;padding-left:20px;">'
        + "".join(f'<li><code>{_html_mod.escape(str(f))}</code></li>' for f in files[:25])
        + '</ul>'
    ) if files else '<p style="margin:6px 0 12px 0;color:#991b1b;">None (0 files written)</p>'
    inner = (
        zero_warn
        + f'<p style="margin:0 0 8px 0;"><strong>Project:</strong> {_html_mod.escape(repo)} &nbsp;|&nbsp; <strong>Task:</strong> {_html_mod.escape(tid)}</p>'
        + f'<p style="margin:0 0 10px 0;"><strong>Inspector Verdict:</strong> {_html_mod.escape(verdict)}</p>'
        + '<p style="margin:0 0 4px 0;"><strong>Files Changed:</strong></p>'
        + files_html
        + (f'<p style="margin:8px 0 0 0;"><strong>Summary:</strong> {_html_mod.escape(summary[:600])}</p>' if summary else "")
    )
    subj = f"[m4n Valley] {'WARNING 0 FILES — ' if not files else ''}HITL Ready: {repo} ({tid})"
    plain = f"HITL Ready for {repo} ({tid})\nVerdict: {verdict}\nFiles changed ({len(files)}): {', '.join(files) or 'None'}\nSummary: {summary[:400]}"
    html_body = _gmail_shell(f"HITL Ready: {repo}", "APPROVAL NEEDED", "#b9382c" if not files else "#c58a2a", inner)
    send_gmail_async(subj, html_body, plain, dedup_key=f"hitl:{tid}")


def notify_gmail_merged(state_doc: dict, repo: str, suffix: str = "", gh_url: str = ""):
    tid = state_doc.get("task_id", "task")
    files = state_doc.get("files_written") or []
    prompt = str(state_doc.get("prompt") or "")
    verdict = str(state_doc.get("verdict") or "Merged")
    summary = str(state_doc.get("summary") or "Changes committed and synced.")
    ts_str = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    files_html = (
        '<ul style="margin:6px 0 12px 0;padding-left:20px;">'
        + "".join(f'<li><code>{_html_mod.escape(str(f))}</code></li>' for f in files[:30])
        + '</ul>'
    ) if files else '<p style="margin:6px 0 12px 0;color:#6b7280;">No source files modified (config/dependency update only).</p>'
    gh_line = f'<p style="margin:0 0 10px 0;"><strong>GitHub Repo:</strong> <a href="{_html_mod.escape(gh_url)}" style="color:#2a5c45;">{_html_mod.escape(gh_url)}</a></p>' if gh_url else ""
    inner = (
        f'<p style="margin:0 0 8px 0;"><strong>Project:</strong> {_html_mod.escape(repo)} &nbsp;|&nbsp; <strong>Task:</strong> {_html_mod.escape(tid)} &nbsp;|&nbsp; <strong>Merged:</strong> {ts_str}</p>'
        + gh_line
        + (f'<p style="margin:0 0 10px 0;"><strong>Request:</strong> {_html_mod.escape(prompt[:300])}</p>' if prompt else "")
        + '<h3 style="margin:14px 0 6px 0;font-size:15px;color:#2a5c45;border-bottom:1px solid #d5dfd2;padding-bottom:4px;">Changelog Summary</h3>'
        + f'<p style="margin:0 0 10px 0;">{_html_mod.escape(summary[:800])}</p>'
        + f'<p style="margin:0 0 4px 0;"><strong>Changed Files ({len(files)}):</strong></p>'
        + files_html
        + f'<p style="margin:8px 0 0 0;font-size:12px;color:#4b5563;"><strong>Inspector Note:</strong> {_html_mod.escape(verdict[:300])}</p>'
    )
    subj = f"[m4n Valley] Changelog & Merge: {repo} ({tid}){suffix}"
    plain = (
        f"Merged Changelog for {repo} ({tid}) at {ts_str}\n"
        + (f"GitHub: {gh_url}\n" if gh_url else "")
        + f"Request: {prompt[:200]}\n"
        + f"Summary: {summary[:500]}\n"
        + f"Changed Files ({len(files)}): {', '.join(files) or 'None'}\n"
        + f"Inspector: {verdict[:250]}"
    )
    html_body = _gmail_shell(f"Merged & Changelog: {repo}", "MERGED", "#2a5c45", inner)
    send_gmail_async(subj, html_body, plain, dedup_key=f"merged:{tid}")


def notify_gmail_council(bs_doc: dict):
    if not bs_doc or bs_doc.get("status") != "pending":
        return
    repo = bs_doc.get("repo", "repo")
    tid = bs_doc.get("last_task_id", "council")
    plans = bs_doc.get("plans") or []
    cards = []
    plain_lines = [f"Shiranui Council proposed {len(plans)} next-step plans for {repo} (5-minute auto-pick: Mai Shiranui):"]
    for idx, pl in enumerate(plans, 1):
        who = str(pl.get("proposer") or pl.get("id") or f"Plan {idx}")
        title = str(pl.get("title") or "Next Step")
        desc = str(pl.get("description") or pl.get("prompt") or "")[:240]
        is_def = bool(pl.get("is_mai_default"))
        pill = ' <span style="background:#c58a2a;color:#fff;font-size:10px;padding:2px 7px;border-radius:99px;font-weight:700;">5M AUTO DEFAULT</span>' if is_def else ""
        cards.append(
            f'<div style="padding:10px 12px;margin:0 0 8px 0;border:1px solid #d5dfd2;border-radius:8px;background:#f8faf7;">'
            f'<div style="font-weight:700;color:#2a5c45;margin-bottom:3px;">{idx}. {_html_mod.escape(who)} — {_html_mod.escape(title)}{pill}</div>'
            f'<div style="font-size:13px;color:#374151;">{_html_mod.escape(desc)}</div></div>'
        )
        plain_lines.append(f"{idx}. {who} - {title}: {desc}")
    inner = (
        f'<p style="margin:0 0 12px 0;">Shiranui Council finished brainstorming your next moves for <strong>{_html_mod.escape(repo)}</strong>. '
        "Mai Shiranui's plan will auto-start in <strong>5 minutes</strong> unless you pick another plan or cancel in Agent Valley.</p>"
        + "".join(cards)
    )
    subj = f"[m4n Valley] Shiranui Council: 3 Plans Ready for {repo} (5m auto-pick)"
    html_body = _gmail_shell(f"Shiranui Council: {repo}", "5M AUTO-PICK", "#c58a2a", inner)
    send_gmail_async(subj, html_body, "\n".join(plain_lines), dedup_key=f"council:{tid}:{bs_doc.get('created_at', '')}")


def append_repo_changelog(wt: pathlib.Path, state_doc: dict):
    """Append to repo CHANGELOG.md only when real code/game files changed (never create changelog-only commits)."""
    try:
        tid = state_doc.get("task_id", "task")
        prompt = str(state_doc.get("prompt") or "").strip()
        files = state_doc.get("files_written") or []
        # Skip writing CHANGELOG.md if no real files changed in git worktree
        st_chk = subprocess.run(["git", "status", "--porcelain"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=15, check=False)
        dirty = [ln[3:].strip() for ln in (st_chk.stdout or "").splitlines() if len(ln) > 3]
        real_dirty = [p for p in dirty if not p.lower().endswith("changelog.md")]
        if not real_dirty and not files:
            return
        summary = str(state_doc.get("summary") or "Completed task.").strip()
        verdict = str(state_doc.get("verdict") or "").strip()
        ts_str = datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
        cl_path = wt / "CHANGELOG.md"
        header = f"# Changelog ({wt.name})\n\n" if not cl_path.exists() else ""
        files_line = ", ".join(f"`{f}`" for f in files[:20]) if files else "None (config/dependency update)"
        entry = (
            f"## [{tid}] - {ts_str}\n"
            + (f"- **Request:** {prompt[:200]}\n" if prompt else "")
            + f"- **Files:** {files_line}\n"
            + f"- **Summary:** {summary[:400]}\n"
            + (f"- **Inspector:** {verdict[:220]}\n" if verdict else "")
            + "\n"
        )
        with cl_path.open("a", encoding="utf-8") as cf:
            cf.write(header + entry)
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)


def record_zero_write_evolve_lesson(repo: str, tid: str):
    """Zero-burn Evolve learning: append a reusable lesson to AGENTS_LEARNED.md when a 0-file build is rejected."""
    try:
        learned_p = pathlib.Path(f"{COLD}/runs/AGENTS_LEARNED.md")
        learned_p.parent.mkdir(parents=True, exist_ok=True)
        rule = "- [coding, zero-write] Never call finish after only installing packages or reading files; always write or patch the actual target source files for the requested feature before finishing."
        existing = learned_p.read_text(encoding="utf-8") if learned_p.exists() else "# AGENTS_LEARNED\n\n"
        if "Never call finish after only installing packages" not in existing:
            with learned_p.open("a", encoding="utf-8") as lf:
                if not existing.endswith("\n"):
                    lf.write("\n")
                lf.write(rule + "\n")
            append_event("injecting", tid, f"Evolve auto-learned zero-write rule from rejected {repo} run")
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)




def analyze_multimodal_media(mime_type: str, data_b64: str, filename: str = "upload", user_prompt: str = "") -> dict:
    """Analyze uploaded image, video, or audio via Google Gemini native multimodal REST API."""
    mime = (mime_type or "application/octet-stream").strip().lower()
    if not (mime.startswith("image/") or mime.startswith("video/") or mime.startswith("audio/")):
        return {"ok": False, "error": f"Unsupported media type: {mime}"}
    raw_b64 = (data_b64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        return {"ok": False, "error": "Empty media payload"}
    if len(raw_b64) > 26_000_000:
        return {"ok": False, "error": "Media file too large (keep under ~18 MB for inline analysis)."}

    set_op_progress("media", f"Analyzing {filename}...", 20, stage="working", detail=f"Saving {mime} attachment")
    safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", os.path.basename(filename or "media"))[:64] or "media"
    ts_tag = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    media_dir = pathlib.Path(f"{COLD}/inbox/media")
    media_dir.mkdir(parents=True, exist_ok=True)
    saved_path = media_dir / f"{ts_tag}_{safe_name}"
    try:
        saved_path.write_bytes(base64.b64decode(raw_b64))
    except Exception as exc:
        set_op_progress("media", "Media decode failed", 100, stage="error", detail=str(exc), active=False)
        return {"ok": False, "error": f"Invalid base64 media: {exc}"}

    sec = _read_secrets_dict()
    api_key = (
        os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or sec.get("GEMINI_API_KEY")
        or sec.get("GOOGLE_API_KEY")
        or ""
    ).strip()
    if not api_key:
        set_op_progress("media", "Missing GEMINI_API_KEY", 100, stage="error", detail="Set GEMINI_API_KEY secret", active=False)
        return {"ok": False, "error": "GEMINI_API_KEY is required for native image/video/audio analysis.", "saved_path": str(saved_path)}

    set_op_progress("media", f"Gemini inspecting {safe_name}...", 55, stage="working", detail="Calling Gemini multimodal API")
    prompt_txt = (
        "You are Shiranui's multimodal vision/audio analyst for a coding agent factory. "
        "Inspect this attached media carefully and produce a crisp, actionable engineering brief "
        "(what is shown/heard, exact UI/visual/audio bugs or requested features, and concrete implementation notes for the coding agent). "
        "Keep it under 180 words, no filler."
    )
    if (user_prompt or "").strip():
        prompt_txt += f"\n\nUser note: {user_prompt.strip()[:600]}"

    payload = {
        "contents": [{
            "parts": [
                {"text": prompt_txt},
                {"inline_data": {"mime_type": mime, "data": raw_b64}},
            ]
        }]
    }
    # Dynamically discover live generateContent models on this GEMINI_API_KEY so 404 never happens
    candidate_models = []
    try:
        list_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(api_key)}"
        lreq = urllib.request.Request(list_url, headers={"User-Agent": "m4n-Agent-Valley/17.8.2"})
        with urllib.request.urlopen(lreq, timeout=8) as lresp:
            ldata = json.loads(lresp.read().decode("utf-8", errors="replace")).get("models", [])
        live_gem, live_gemma = [], []
        for m in ldata:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            mid = str(m.get("name") or "").replace("models/", "").strip()
            low = mid.lower()
            if not mid or any(bad in low for bad in ("embedding", "imagen", "veo", "tts", "aqa", "bisheng")):
                continue
            if "gemini" in low:
                live_gem.append(mid)
            elif "gemma" in low:
                live_gemma.append(mid)
        # Prefer flash models first (fast + multimodal), then pro, then gemma
        live_gem.sort(key=lambda s: (0 if "flash" in s.lower() else 1, -len(s)), reverse=False)
        live_gem = sorted(live_gem, key=lambda s: (0 if ("flash" in s.lower() and "lite" not in s.lower()) else (1 if "flash" in s.lower() else 2), s), reverse=False)
        # Put highest version numbers first within flash/pro
        flash_m = sorted([x for x in live_gem if "flash" in x.lower()], reverse=True)
        pro_m = sorted([x for x in live_gem if "pro" in x.lower()], reverse=True)
        other_m = [x for x in live_gem if x not in flash_m and x not in pro_m]
        candidate_models = (flash_m[:4] + pro_m[:3] + sorted(live_gemma, reverse=True)[:2] + other_m[:2])
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    for fb in ("gemini-2.5-flash", "gemini-2.5-pro", "gemini-flash-latest", "gemini-pro-latest", "gemini-2.0-flash", "gemma-3-27b-it"):
        if fb not in candidate_models:
            candidate_models.append(fb)

    last_err = None
    for model_id in candidate_models[:8]:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model_id)}:generateContent?key={urllib.parse.quote(api_key)}"
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "m4n-Agent-Valley/17.8.2"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            summary = "\n".join(str(p.get("text") or "") for p in parts if p.get("text")).strip()
            if summary:
                set_op_progress("media", f"Analyzed {safe_name}", 100, stage="done", detail=f"Model: {model_id}", active=False)
                append_event("injecting", "media-analyze", f"Analyzed {mime} ({safe_name}) via {model_id}")
                return {"ok": True, "summary": summary, "model": model_id, "mime_type": mime, "saved_path": str(saved_path)}
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8", errors="ignore")[:180]
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
            last_err = f"{model_id}: HTTP {he.code} {err_body}"
        except Exception as exc:
            last_err = f"{model_id}: {exc}"

    # Fallback for images via Groq Vision (GROQAPITOKEN) if Gemini key has no active multimodal model
    if mime.startswith("image/"):
        groq_key = (os.environ.get("GROQAPITOKEN") or os.environ.get("GROQ_API_KEY") or sec.get("GROQAPITOKEN") or "").strip()
        if groq_key:
            for g_mod in ("meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"):
                try:
                    g_payload = {
                        "model": g_mod,
                        "max_tokens": 500,
                        "messages": [{
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt_txt},
                                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{raw_b64}"}},
                            ],
                        }],
                    }
                    greq = urllib.request.Request(
                        "https://api.groq.com/openai/v1/chat/completions",
                        data=json.dumps(g_payload).encode("utf-8"),
                        headers={"Content-Type": "application/json", "Authorization": f"Bearer {groq_key}", "User-Agent": "m4n-Agent-Valley/17.8.2"},
                        method="POST",
                    )
                    with urllib.request.urlopen(greq, timeout=35) as gresp:
                        gdata = json.loads(gresp.read().decode("utf-8", errors="replace"))
                    summary = str(((gdata.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                    if summary:
                        set_op_progress("media", f"Analyzed {safe_name}", 100, stage="done", detail=f"Groq Vision: {g_mod}", active=False)
                        append_event("injecting", "media-analyze", f"Analyzed {mime} ({safe_name}) via groq/{g_mod}")
                        return {"ok": True, "summary": summary, "model": f"groq/{g_mod}", "mime_type": mime, "saved_path": str(saved_path)}
                except Exception as gexc:
                    last_err = f"{last_err} | groq/{g_mod}: {gexc}"

    set_op_progress("media", "Media analysis failed", 100, stage="error", detail=str(last_err or "error"), active=False)
    return {"ok": False, "error": f"Gemini multimodal call failed: {last_err}", "saved_path": str(saved_path)}


def run_agy_skill_reflection(repo_hint: str = "") -> dict:
    """AGY-style reflection: reflect on recent successes, failures, or workflow process (no failure required) and propose a reusable Skill."""
    set_op_progress("evolve", "Scanning recent actions, successes & workflow...", 15, "working", "Reading events.jsonl & task states", active=True)
    recent_events = []
    if os.path.exists(EVENTS_LOG):
        try:
            with open(EVENTS_LOG, "r", encoding="utf-8", errors="replace") as ef:
                for line in ef.readlines()[-65:]:
                    try:
                        ev = json.loads(line)
                        st = ev.get("stage", "")
                        if st == "op_progress":
                            continue
                        msg = str(ev.get("detail") or ev.get("msg") or "")[:160]
                        recent_events.append(f"[{st}] ({ev.get('task_id', '')}) {msg}")
                    except Exception as _v_exc:
                        _VLOG.debug('suppressed %s', _v_exc)
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)

    recent_states = []
    st_dir = pathlib.Path(f"{COLD}/runs/state")
    if st_dir.exists():
        for sp in sorted(st_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:4]:
            doc = read_json(str(sp))
            if doc.get("task_id"):
                recent_states.append(
                    f"Task {doc.get('task_id')} ({doc.get('repo', '')}, stage={doc.get('stage', '')}, "
                    f"files={len(doc.get('files_written') or [])}): prompt={str(doc.get('prompt', ''))[:100]} | "
                    f"verdict={str(doc.get('verdict', ''))[:140]} | summary={str(doc.get('summary', ''))[:160]}"
                )

    learned_p = pathlib.Path(f"{COLD}/runs/AGENTS_LEARNED.md")
    existing_rules = learned_p.read_text(encoding="utf-8", errors="replace")[-1200:] if learned_p.exists() else ""

    context_blob = (
        "RECENT TASK OUTCOMES:\n" + ("\n".join(recent_states) or "(none yet)") + "\n\n"
        "RECENT ACTIONS & TELEMETRY:\n" + ("\n".join(recent_events[-35:]) or "(fresh session)") + "\n\n"
        "ALREADY LEARNED RULES (avoid duplicates):\n" + (existing_rules or "(none)")
    )

    set_op_progress("evolve", "Distilling reusable Skill proposal...", 45, "working", "Calling brain for AGY-style reflection", active=True)
    skill_md = ""
    skill_slug = "workflow-skill"
    try:
        mod = load_brain_module()
        if hasattr(mod, "call_majorana"):
            sys_p = (
                "You are an AGY-style Engineering Reflection & Skill Distiller. "
                "You do NOT need a failure or broken gate to reflect. Reflect on whatever happened recently "
                "(successes, smooth workflows, slow steps, steering notes, tool habits, or failures) and propose "
                "ONE crisp, reusable Skill for this coding-agent workshop.\n"
                "Format your response cleanly with:\n"
                "## Skill: <Short Title> (<kebab-case-slug>)\n"
                "**When to use:** 1 sentence.\n"
                "**Workflow Steps:** 3-5 tight bullet points.\n"
                "**Guardrails:** 1-2 crisp rules to prevent wasted steps or regressions.\n"
                "**One-Line Learned Rule:** `- [tag1, tag2] <single actionable rule for AGENTS_LEARNED.md>`"
            )
            usr_p = f"Active repo: {repo_hint or 'workspace'}\n\n{context_blob}\n\nPropose one high-value reusable Skill now."
            raw = mod.call_majorana(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                max_tokens=750,
                temperature=0.3,
                role="reflect",
            )
            if hasattr(mod, "strip_think"):
                raw = mod.strip_think(raw)
            skill_md = (raw or "").strip()
    except Exception as exc:
        skill_md = ""
        append_event("injecting", "evolve", f"Reflection fallback used ({exc})")

    if not skill_md:
        skill_md = (
            "## Skill: Fast Inspect-Edit-Verify Loop (fast-inspect-edit-verify)\n"
            "**When to use:** Whenever modifying a medium or large single-file app or Vite repo.\n"
            "**Workflow Steps:**\n"
            "- Read the target entry file in 450-line windows once instead of repeated small greps.\n"
            "- Apply concrete code edits with patch_file/write_file before running the final build check.\n"
            "- Verify non-empty diff and passing build before handing off to Ahri.\n"
            "**Guardrails:**\n"
            "- Never call finish with 0 modified source files on a feature request.\n"
            "**One-Line Learned Rule:** `- [workflow, coding] Inspect target files in wide windows, patch source files directly, and verify a non-empty diff before calling finish.`"
        )

    m_slug = re.search(r"\(([a-z0-9][a-z0-9-]{2,40})\)", skill_md)
    if m_slug:
        skill_slug = m_slug.group(1)
    else:
        m_title = re.search(r"##\s*Skill:\s*([^\n(]+)", skill_md)
        if m_title:
            skill_slug = re.sub(r"[^a-z0-9]+", "-", m_title.group(1).lower()).strip("-")[:36] or "workflow-skill"

    set_op_progress("evolve", f"Saving skill proposal ({skill_slug})...", 85, "working", "Writing proposal to Cold Drive", active=True)
    ts_tag = datetime.datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    pid = f"skill-{ts_tag}-{skill_slug}"
    prop_dir = pathlib.Path(PROPOSALS_DIR)
    prop_dir.mkdir(parents=True, exist_ok=True)
    (prop_dir / f"{pid}.md").write_text(skill_md + "\n", encoding="utf-8")

    set_op_progress("evolve", f"Skill proposal ready: {skill_slug}", 100, "done", pid, active=False)
    append_event("injecting", "evolve", f"Evolve proposed reusable skill: {pid}")
    return {"ok": True, "proposal_id": pid, "skill_slug": skill_slug, "content": skill_md}


def apply_agy_skill_proposal(proposal_id: str) -> dict:
    """Save an approved skill proposal to COLD/skills/ and append its rule to AGENTS_LEARNED.md."""
    pid = re.sub(r"[^A-Za-z0-9_.-]+", "", str(proposal_id or "").strip())
    if not pid:
        return {"ok": False, "error": "proposal id is required"}
    prop_path = pathlib.Path(PROPOSALS_DIR) / f"{pid}.md"
    if not prop_path.exists():
        return {"ok": False, "error": f"Proposal not found: {pid}"}

    set_op_progress("evolve-apply", f"Saving skill {pid}...", 35, "working", "Writing to COLD/skills/", active=True)
    content = prop_path.read_text(encoding="utf-8", errors="replace").strip()

    skills_dir = pathlib.Path(f"{COLD}/skills")
    skills_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skills_dir / f"{pid}.md"
    skill_file.write_text(content + "\n", encoding="utf-8")

    # Extract One-Line Learned Rule or fallback to first bullet / title
    set_op_progress("evolve-apply", "Updating AGENTS_LEARNED.md...", 75, "working", "Appending tagged rule", active=True)
    rule_line = ""
    m_rule = re.search(r"One-Line Learned Rule:\*\*\s*`?(-\s*\[[^\n`]+)`?", content, re.I)
    if m_rule:
        rule_line = m_rule.group(1).strip()
    else:
        m_title = re.search(r"##\s*Skill:\s*([^\n]+)", content)
        title_txt = m_title.group(1).strip() if m_title else pid
        rule_line = f"- [skill, {pid}] Apply saved skill {title_txt} (see skills/{pid}.md)."

    learned_p = pathlib.Path(f"{COLD}/runs/AGENTS_LEARNED.md")
    learned_p.parent.mkdir(parents=True, exist_ok=True)
    existing = learned_p.read_text(encoding="utf-8") if learned_p.exists() else "# AGENTS_LEARNED\n\n"
    if rule_line not in existing:
        with learned_p.open("a", encoding="utf-8") as lf:
            if not existing.endswith("\n"):
                lf.write("\n")
            lf.write(rule_line + "\n")

    try:
        prop_path.unlink()
    except OSError as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)

    set_op_progress("evolve-apply", f"Skill {pid} saved & active!", 100, "done", f"skills/{pid}.md", active=False)
    append_event("merged", "evolve", f"Saved skill {pid} to Cold Drive & AGENTS_LEARNED.md")
    return {"ok": True, "skill_file": f"skills/{pid}.md", "rule": rule_line, "message": f"Saved skill {pid} and updated AGENTS_LEARNED.md"}


def touch_activity():
    global LAST_ACTIVITY
    LAST_ACTIVITY = time.time()


def read_json(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: str, data: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def safe_repo_name(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "-", (name or "").strip()).strip("-._")
    if not clean:
        raise ValueError("Invalid repository name")
    return clean[:64]


def safe_repo_file(repo: str, rel_path: str) -> pathlib.Path:
    base = pathlib.Path(ensure_hot_repo(repo)).resolve()
    target = (base / str(rel_path or "").lstrip("/")).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"Path escapes repo root: {rel_path}")
    return target



FREE_MODEL_CATALOG = {
    "nvidia-nim": [
        "nvidia/nemotron-3-ultra-550b-a55b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "deepseek-ai/deepseek-r1",
        "deepseek-ai/deepseek-v3.1",
        "qwen/qwen2.5-coder-32b-instruct",
        "meta/llama-3.3-70b-instruct",
        "mistralai/devstral-2-123b-instruct-2512",
    ],
    "cline": [
        "cline-free-pass",
        "cline/kat-coder-pro-free",
        "cline/grok-code-fast-1",
        "cline/qwen3-coder-free",
        "cline/deepseek-v3-free",
    ],
    "agy": [
        "gemini-pro-orchestrator",
        "gemini-4-neon-xhigh",
        "gemini-4-neon-high",
        "gemini-4-neon-medium",
        "gemini-4-neon-low",
        "gemini-4-carbon-high",
        "gemini-4-carbon-medium",
        "gemini-4-carbon-low",
        "gemini-4-hydrogen-xhigh",
        "gemini-4-hydrogen-high",
        "gemini-4-hydrogen-medium",
        "gemini-4-hydrogen-low",
        "claude-opus-5-5-high",
        "claude-sonnet-5-5-high",
        "claude-sonnet-5-5-low",
        "gemini-4-argon",
        "gemini-3.8-flash-high",
        "gemini-3.8-flash-low",
        "gemini-3.7-flash-high",
        "gemini-3.6-flash",
        "gemini-3.1-pro-high",
        "gpt-oss-120b",
    ],
    "groq": [
        "llama-3.3-70b-versatile",
        "qwen/qwen3-32b",
        "openai/gpt-oss-120b",
        "llama-3.1-8b-instant",
    ],
    "cerebras": [
        "qwen-3-32b",
        "llama-3.3-70b",
        "qwen-3-235b-a22b-instruct-2507",
        "llama3.1-8b",
    ],
    "mistral": [
        "codestral-latest",
        "devstral-small-2505",
        "mistral-small-latest",
        "mistral-large-latest",
    ],
    "huggingface": [
        "Qwen/Qwen2.5-Coder-32B-Instruct",
        "Qwen/Qwen3-32B",
        "meta-llama/Llama-3.3-70B-Instruct",
        "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
    ],
    "cloudflare": [
        "@cf/qwen/qwen2.5-coder-32b-instruct",
        "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
        "@cf/meta/llama-3.1-8b-instruct-fast",
    ],
    "openrouter": [
        "qwen/qwen3-coder:free",
        "deepseek/deepseek-r1:free",
        "deepseek/deepseek-chat-v3-0324:free",
        "meta-llama/llama-3.3-70b-instruct:free",
        "google/gemma-3-27b-it:free",
        "mistralai/devstral-small:free",
    ],
    "gemini": [
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
    ],
    "openai": [
        "gpt-4.1-mini",
        "gpt-4.1",
        "o4-mini",
    ],
    "local-l4": [
        "Majorana-1.gguf",
        "qwen-coder-7b-awq",
    ],
}


def scan_provider_free_models(provider: str) -> dict:
    prov = (provider or "nvidia-nim").strip().lower()
    fallback = list(FREE_MODEL_CATALOG.get(prov, FREE_MODEL_CATALOG["nvidia-nim"]))
    live_models = []
    source = "catalog"
    try:
        if prov == "openrouter":
            req = urllib.request.Request("https://openrouter.ai/api/v1/models", headers={"User-Agent": "m4n-agent-factory/17.3"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data", [])
            for item in data:
                mid = str(item.get("id") or "")
                pr = item.get("pricing") or {}
                if mid.endswith(":free") or (str(pr.get("prompt", "")) == "0" and str(pr.get("completion", "")) == "0"):
                    live_models.append(mid)
            if live_models:
                source = "live_api"
        elif prov == "nvidia-nim":
            key = os.environ.get("NVIDIA_API_KEY") or os.environ.get("NIM_API_KEY") or ""
            if key:
                req = urllib.request.Request(
                    "https://integrate.api.nvidia.com/v1/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "m4n-agent-factory/17.3"},
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data", [])
                live_models = [str(m.get("id")) for m in data if m.get("id")]
                if live_models:
                    source = "live_api"
        elif prov == "agy":
            if shutil.which("agy"):
                try:
                    cp = subprocess.run(["agy", "models"], capture_output=True, text=True, timeout=5)
                    txt = (cp.stdout or "") + "\n" + (cp.stderr or "")
                    found = re.findall(r"\b(?:gemini-[0-9a-z.-]+|claude-[0-9a-z.-]+|gpt-oss-[0-9a-z.-]+)\b", txt)
                    seen = set()
                    for slug in found:
                        if slug not in seen:
                            seen.add(slug)
                            live_models.append(slug)
                    if live_models:
                        for fm in fallback:
                            if fm not in seen:
                                live_models.append(fm)
                        source = "live_cli"
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
        elif prov == "groq":
            sec = _read_secrets_dict()
            key = (os.environ.get("GROQAPITOKEN") or os.environ.get("GROQ_API_KEY") or sec.get("GROQAPITOKEN") or sec.get("GROQ_API_KEY") or "").strip()
            if key:
                req = urllib.request.Request(
                    "https://api.groq.com/openai/v1/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "m4n-agent-factory/17.6"},
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data", [])
                live_models = [str(m.get("id")) for m in data if m.get("id") and "whisper" not in str(m.get("id")).lower()]
                if live_models:
                    source = "live_api"
        elif prov == "cerebras":
            sec = _read_secrets_dict()
            key = (os.environ.get("CEREAPI") or os.environ.get("CEREBRAS_API_KEY") or sec.get("CEREAPI") or sec.get("CEREBRAS_API_KEY") or "").strip()
            if key:
                req = urllib.request.Request(
                    "https://api.cerebras.ai/v1/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "m4n-agent-factory/17.6"},
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data", [])
                live_models = [str(m.get("id")) for m in data if m.get("id")]
                if live_models:
                    source = "live_api"
        elif prov == "mistral":
            sec = _read_secrets_dict()
            key = (os.environ.get("MISTRALAPI") or os.environ.get("MISTRAL_API_KEY") or sec.get("MISTRALAPI") or sec.get("MISTRAL_API_KEY") or "").strip()
            if key:
                req = urllib.request.Request(
                    "https://api.mistral.ai/v1/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "m4n-agent-factory/17.6"},
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data", [])
                live_models = [str(m.get("id")) for m in data if m.get("id")]
                if live_models:
                    source = "live_api"
        elif prov == "huggingface":
            sec = _read_secrets_dict()
            key = (os.environ.get("HFAPI") or os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_API_KEY") or sec.get("HFAPI") or "").strip()
            if key:
                req = urllib.request.Request(
                    "https://router.huggingface.co/v1/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "m4n-agent-factory/17.6"},
                )
                with urllib.request.urlopen(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data", [])
                live_models = [str(m.get("id")) for m in data if m.get("id")][:40]
                if live_models:
                    source = "live_api"
        elif prov == "cloudflare":
            sec = _read_secrets_dict()
            key = (os.environ.get("RESTAPI") or os.environ.get("CLOUDFLARE_API_TOKEN") or sec.get("RESTAPI") or "").strip()
            if key:
                source = "catalog"
        elif prov == "gemini":
            key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
            if key:
                req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models?key={key}")
                with urllib.request.urlopen(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace")).get("models", [])
                for m in data:
                    name = str(m.get("name") or "").replace("models/", "")
                    if "gemini" in name and "generateContent" in (m.get("supportedGenerationMethods") or []):
                        live_models.append(name)
                if live_models:
                    source = "live_api"
        elif prov == "local-l4":
            req = urllib.request.Request("http://127.0.0.1:11434/v1/models")
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace")).get("data", [])
            live_models = [str(m.get("id")) for m in data if m.get("id")]
            if live_models:
                source = "live_local"
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)
    seen, merged = set(), []
    for m in (fallback + live_models):
        if m and m not in seen:
            seen.add(m)
            merged.append(m)
    return {"ok": True, "provider": prov, "source": source, "count": len(merged), "models": merged[:80]}




CLEAN_AGENTS_LEARNED_SEED = """# Majorana-1 Learned Engineering Rules (Clean Zero-State Seed)

- NEVER run `agy -p` or `agy --print` via non-TTY `run_cli` (hangs indefinitely on Linux); always use `pty_open` + `pty_send` + `pty_close` for `agy`. (seed)
- For `cline` headless tasks, use `cline --auto-approve true --json "<prompt>"` with `stdin=DEVNULL` so it never hangs draining stdin EOF. (seed)
- For `opencode`, `opencode run --format json "<prompt>"` auto-rejects any tool requiring confirmation; switch to `pty_open` when interactive approval is needed. (seed)
- Always pass clean repo-relative paths to `write_file` and `patch_file` (e.g., `src/App.tsx`), never duplicated absolute paths. (seed)
- When unsure of a CLI binary's flags, run `<tool> --help` first via `run_cli` before guessing flags. (seed)
"""




def _scrub_token(text: str, token: str) -> str:
    if not text or not token:
        return text or ""
    return text.replace(token, "***TOKEN***")


def _detect_repo_profile(repo_dir: pathlib.Path) -> str:
    if (repo_dir / "project.godot").exists() or list(repo_dir.glob("*.csproj")):
        return "godot-csharp"
    pkg = repo_dir / "package.json"
    if pkg.exists():
        try:
            txt = pkg.read_text(encoding="utf-8", errors="replace").lower()
            if "vite" in txt or "react" in txt:
                return "vite-react"
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)
    if (repo_dir / "pyproject.toml").exists() or (repo_dir / "requirements.txt").exists():
        return "python"
    return "static-web"


def _run_git_with_progress(cmd, cwd, env, op_id, label_prefix, pct_start, pct_end, token="", timeout=150):
    """Run a git command with --progress and stream percentage updates to OP_PROGRESS."""
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    stderr_lines = []
    last_emit = 0.0
    deadline = time.time() + timeout
    buf = ""
    try:
        while True:
            ch = proc.stderr.read(1) if proc.stderr else ""
            if not ch:
                if proc.poll() is not None:
                    break
                if time.time() > deadline:
                    proc.kill()
                    raise RuntimeError(f"Git operation timed out after {timeout}s")
                time.sleep(0.05)
                continue
            if ch in ("\r", "\n"):
                line = buf.strip()
                buf = ""
                if line:
                    stderr_lines.append(line)
                    m = re.search(r"(\d{1,3})%", line)
                    now = time.time()
                    if m and (now - last_emit >= 0.35 or int(m.group(1)) == 100):
                        raw_pct = max(0, min(100, int(m.group(1))))
                        mapped = pct_start + int((pct_end - pct_start) * (raw_pct / 100.0))
                        clean_line = _scrub_token(line, token)[:90]
                        set_op_progress(op_id, f"{label_prefix}: {clean_line}", mapped, "cloning", clean_line, active=True)
                        last_emit = now
            else:
                buf += ch
        stdout_txt = proc.stdout.read() if proc.stdout else ""
        rc = proc.wait(timeout=15)
        return rc, stdout_txt, "\n".join(stderr_lines)
    except Exception:
        try:
            proc.kill()
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)
        raise


def pull_repo_from_github(url: str, name: str = "", branch: str = "", use_token: bool = True) -> dict:
    """Ink Mai: Clone or pull a public or private GitHub repository into HOT + mirror to COLD + register in repos.json with live progress."""
    raw_url = (url or "").strip()
    if not raw_url:
        raise ValueError("GitHub repository URL is required")

    if re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", raw_url):
        raw_url = f"https://github.com/{raw_url}.git"

    clean_url = re.sub(r"https://[^/@]+@", "https://", raw_url)
    derived = clean_url.rstrip("/").split("/")[-1]
    if derived.endswith(".git"):
        derived = derived[:-4]
    repo_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", (name or derived).strip()).strip("-")
    if not repo_name:
        raise ValueError("Could not derive a valid repository name from URL")

    token = get_github_token() if use_token else ""
    clone_url = clean_url
    if token and clean_url.startswith("https://github.com/"):
        clone_url = clean_url.replace("https://github.com/", f"https://x-access-token:{token}@github.com/", 1)

    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    hot_dir = pathlib.Path(HOT) / "repos" / repo_name
    cold_dir = pathlib.Path(COLD) / "repos" / repo_name
    hot_dir.parent.mkdir(parents=True, exist_ok=True)
    cold_dir.parent.mkdir(parents=True, exist_ok=True)

    set_op_progress("ink-mai-pull", f"Ink Mai preparing {repo_name}...", 8, "auth", clean_url, active=True)
    append_event("injecting", "ink-mai-pull", f"Ink Mai pulling {repo_name} from {clean_url}...")
    action = "cloned"
    try:
        if (hot_dir / ".git").exists():
            action = "pulled"
            subprocess.run(["git", "remote", "set-url", "origin", clone_url], cwd=str(hot_dir), env=git_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
            set_op_progress("ink-mai-pull", f"Fetching updates for {repo_name}...", 18, "cloning", "git fetch --progress", active=True)
            rc, out_txt, err_txt = _run_git_with_progress(["git", "fetch", "--all", "--prune", "--progress"], str(hot_dir), git_env, "ink-mai-pull", f"Fetching {repo_name}", 20, 55, token=token, timeout=120)
            if rc != 0:
                subprocess.run(["git", "remote", "set-url", "origin", clean_url], cwd=str(hot_dir), env=git_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
                raise RuntimeError(_scrub_token((err_txt or out_txt or "git fetch failed").strip()[:300], token))
            if branch:
                subprocess.run(["git", "checkout", branch], cwd=str(hot_dir), env=git_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            set_op_progress("ink-mai-pull", f"Fast-forwarding {repo_name}...", 60, "cloning", "git pull --ff-only", active=True)
            rp = subprocess.run(["git", "pull", "--ff-only"], cwd=str(hot_dir), env=git_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
            subprocess.run(["git", "remote", "set-url", "origin", clean_url], cwd=str(hot_dir), env=git_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
            if rp.returncode != 0 and "Already up to date" not in (rp.stdout or ""):
                raise RuntimeError(_scrub_token((rp.stderr or rp.stdout or "git pull failed").strip()[:300], token))
        else:
            if hot_dir.exists():
                shutil.rmtree(hot_dir, ignore_errors=True)
            cmd = ["git", "clone", "--depth", "1", "--progress"]
            if branch:
                cmd.extend(["--branch", branch])
            cmd.extend([clone_url, str(hot_dir)])
            set_op_progress("ink-mai-pull", f"Cloning {repo_name}...", 15, "cloning", clean_url, active=True)
            rc, out_txt, err_txt = _run_git_with_progress(cmd, None, git_env, "ink-mai-pull", f"Cloning {repo_name}", 15, 65, token=token, timeout=150)
            if rc != 0:
                raise RuntimeError(_scrub_token((err_txt or out_txt or "git clone failed").strip()[:300], token))
            subprocess.run(["git", "remote", "set-url", "origin", clean_url], cwd=str(hot_dir), env=git_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)

        # Mirror working files to COLD/repos/<repo_name> with live file-count progress
        set_op_progress("ink-mai-pull", f"Mirroring {repo_name} to Cold Drive...", 70, "mirroring", "Preparing Cold Drive mirror", active=True)
        if cold_dir.exists():
            shutil.rmtree(cold_dir, ignore_errors=True)
        cold_dir.mkdir(parents=True, exist_ok=True)
        skip_parts = {".git", "node_modules", "__pycache__", ".venv"}
        src_files = [f for f in hot_dir.rglob("*") if f.is_file() and not any(p in skip_parts for p in f.relative_to(hot_dir).parts)]
        total_copy = max(1, len(src_files))
        last_m_emit = 0.0
        for idx, sf in enumerate(src_files, 1):
            rel_f = sf.relative_to(hot_dir)
            dst_f = cold_dir / rel_f
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sf, dst_f)
            now = time.time()
            if idx == total_copy or (now - last_m_emit >= 0.35):
                pct_m = 70 + int(22 * (idx / total_copy))
                set_op_progress("ink-mai-pull", f"Mirroring to Drive ({idx}/{len(src_files)} files)...", pct_m, "mirroring", str(rel_f), active=True)
                last_m_emit = now

        file_list = [str(f.relative_to(hot_dir)) for f in src_files][:25]
        total_files = len(src_files)
        profile = _detect_repo_profile(hot_dir)

        set_op_progress("ink-mai-pull", f"Registering {repo_name} ({profile})...", 95, "indexing", "Updating repos.json", active=True)
        repos_cfg_path = pathlib.Path(COLD) / "config" / "repos.json"
        repos_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        rcfg = read_json(str(repos_cfg_path)) if repos_cfg_path.exists() else {}
        rcfg[repo_name] = {
            "github_url": clean_url,
            "branch": branch or "main",
            "profile": profile,
            "gate": "deterministic-syntax-gate",
            "pulled_by": "Ink Mai",
            "pulled_at": datetime.datetime.utcnow().isoformat(),
        }
        write_json(str(repos_cfg_path), rcfg)

        set_op_progress("ink-mai-pull", f"Pulled {repo_name} ({total_files} files)", 100, "done", f"Profile: {profile}", active=False)
        append_event("merged", "ink-mai-pull", f"Ink Mai {action} {repo_name} ({total_files} files, profile={profile})")
        append_event("output_saved", "ink-mai-pull", f"Ink Mai synced {repo_name} to Hot SSD + Cold Drive", payload={
            "repo": repo_name,
            "hot_path": str(hot_dir),
            "cold_path": str(cold_dir),
            "files_written": file_list,
            "stage": action,
        })
        return {
            "ok": True,
            "action": action,
            "repo": repo_name,
            "url": clean_url,
            "profile": profile,
            "files_count": total_files,
            "used_token": bool(token and clean_url.startswith("https://github.com/")),
            "hot_path": str(hot_dir),
            "cold_path": str(cold_dir),
        }
    except Exception as exc:
        set_op_progress("ink-mai-pull", f"Pull failed: {exc}", 0, "error", str(exc), active=False)
        raise


def delete_repo_completely(repo_name: str) -> dict:
    """Permanently delete a project repo from Hot SSD, Cold Drive, worktrees, and repos.json."""
    clean = safe_repo_name(repo_name)
    if not clean:
        raise ValueError("Invalid repository name")
    set_op_progress("delete-repo", f"Deleting repo {clean}...", 20, "working", "Removing Hot SSD files", active=True)
    removed = []
    for label, p in [
        (f"hot/repos/{clean}", pathlib.Path(HOT) / "repos" / clean),
        (f"cold/repos/{clean}", pathlib.Path(COLD) / "repos" / clean),
    ]:
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
            removed.append(label)
    set_op_progress("delete-repo", f"Cleaning worktrees for {clean}...", 65, "working", "Removing worktrees", active=True)
    wt_root = pathlib.Path(HOT) / "worktrees"
    if wt_root.exists():
        for wp in wt_root.iterdir():
            if wp.is_dir() and (wp.name == clean or wp.name.startswith(f"{clean}-") or wp.name.startswith(f"{clean}_")):
                shutil.rmtree(wp, ignore_errors=True)
                removed.append(f"hot/worktrees/{wp.name}")
    repos_cfg_path = pathlib.Path(COLD) / "config" / "repos.json"
    if repos_cfg_path.exists():
        rcfg = read_json(str(repos_cfg_path))
        if clean in rcfg:
            del rcfg[clean]
            write_json(str(repos_cfg_path), rcfg)
            removed.append(f"repos.json:{clean}")
    remaining = list_all_repos()
    set_op_progress("delete-repo", f"Deleted {clean}", 100, "done", f"{len(remaining)} repos remaining", active=False)
    append_event("output_saved", "delete-repo", f"Deleted repo {clean} from Hot SSD + Cold Drive", payload={"deleted_repo": clean, "remaining_repos": remaining})
    return {"ok": True, "deleted": clean, "removed_paths": removed, "remaining_repos": remaining}


_PROTECTED_FACTORY_FILES = {"app_v16.py", "valley_v16.html", "majorana_brain.py", "app_v16_routes.py", "models.json", "secrets.json", "repos.json"}


def delete_explorer_item(root_kind: str, repo: str, rel_path: str) -> dict:
    """Safely delete a file or folder inside an allowed File Explorer root."""
    if not rel_path or not str(rel_path).strip().strip("/"):
        raise ValueError("Refusing to delete root directory")
    base, _ = resolve_explorer_root(root_kind, repo)
    target = safe_explorer_file(root_kind, repo, rel_path)
    if target == base:
        raise ValueError("Refusing to delete explorer root")
    if ".git" in target.parts:
        raise ValueError("Refusing to delete .git internals")
    if root_kind.strip().lower() == "workspace" and target.name in _PROTECTED_FACTORY_FILES:
        raise ValueError(f"Protected factory file cannot be deleted here: {target.name}")
    if not target.exists():
        raise FileNotFoundError(f"Not found: {rel_path}")
    is_dir = target.is_dir()
    set_op_progress("delete-file", f"Deleting {target.name}...", 45, "working", str(rel_path), active=True)
    if is_dir:
        shutil.rmtree(target)
    else:
        target.unlink()
    set_op_progress("delete-file", f"Deleted {target.name}", 100, "done", str(rel_path), active=False)
    return {"ok": True, "deleted": rel_path, "name": target.name, "is_dir": is_dir, "root": root_kind, "repo": repo}


def reset_factory_fresh(delete_repos=None) -> dict:
    """Wipe run state, evolves, telemetry, and specified test repos (default: Spiderman) while preserving factory code, configs, secrets, and other repos."""
    targets = [str(r).strip() for r in (delete_repos if delete_repos is not None else ["Spiderman"]) if str(r).strip()]
    wiped = []
    CANCEL_EVENT.set()
    while not TASK_Q.empty():
        try:
            TASK_Q.get_nowait()
            TASK_Q.task_done()
        except Exception:
            break

    # 1. Remove target test repos from HOT, COLD, worktrees, and repos.json
    for rname in targets:
        safe_r = rname.strip("/").replace("..", "")
        if not safe_r:
            continue
        for p_dir in (pathlib.Path(HOT) / "repos" / safe_r, pathlib.Path(COLD) / "repos" / safe_r):
            if p_dir.exists():
                shutil.rmtree(p_dir, ignore_errors=True)
                wiped.append(str(p_dir))
        wt_root = pathlib.Path(HOT) / "wt"
        if wt_root.exists():
            for w in wt_root.glob(f"{safe_r}*"):
                shutil.rmtree(w, ignore_errors=True)
                wiped.append(str(w))

    repos_cfg_path = pathlib.Path(COLD) / "config" / "repos.json"
    if repos_cfg_path.exists():
        try:
            rcfg = read_json(str(repos_cfg_path))
            changed = False
            for rname in targets:
                if rname in rcfg:
                    del rcfg[rname]
                    changed = True
            if changed:
                write_json(str(repos_cfg_path), rcfg)
                wiped.append("repos.json:" + ",".join(targets))
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)

    # 2. Wipe run dirs (proposals/evolves, state, proofs)
    runs_dir = pathlib.Path(COLD) / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("proposals", "state", "proofs"):
        sub_p = runs_dir / sub
        if sub_p.exists():
            shutil.rmtree(sub_p, ignore_errors=True)
        sub_p.mkdir(parents=True, exist_ok=True)
        wiped.append(f"runs/{sub}/")

    # 3. Reset events, gear_stats, brainstorm, steer, inbox, AGENTS_LEARNED.md
    for fn in ("brainstorm_latest.json", "steer.jsonl"):
        fp = runs_dir / fn
        if fp.exists():
            fp.unlink(missing_ok=True)
            wiped.append(f"runs/{fn}")
    inbox_p = pathlib.Path(COLD) / "inbox" / "latest_plan.md"
    if inbox_p.exists():
        inbox_p.unlink(missing_ok=True)
        wiped.append("inbox/latest_plan.md")

    with _EVENT_LOCK:
        (runs_dir / "events.jsonl").write_text("", encoding="utf-8")
    wiped.append("runs/events.jsonl")

    zero_gears = {
        "gears": {str(g): {"runs": 0, "passes": 0, "avg_score": 0.0, "avg_steps": 0.0, "avg_sec": 0.0} for g in range(1, 6)},
        "recent": [],
    }
    (runs_dir / "gear_stats.json").write_text(json.dumps(zero_gears, indent=2), encoding="utf-8")
    wiped.append("runs/gear_stats.json")

    (runs_dir / "AGENTS_LEARNED.md").write_text(CLEAN_AGENTS_LEARNED_SEED, encoding="utf-8")
    wiped.append("runs/AGENTS_LEARNED.md (clean seed)")

    return {
        "ok": True,
        "wiped": wiped,
        "deleted_repos": targets,
        "preserved": ["factory code", "API keys & secrets", "models.json", "providers.json", "agents.json", "project-m"],
    }


def list_all_repos() -> list[str]:
    names = set()
    for base in (pathlib.Path(HOT) / "repos", pathlib.Path(COLD) / "repos"):
        if base.exists() and base.is_dir():
            for child in base.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    names.add(child.name)
    rcfg_p = pathlib.Path(COLD) / "config" / "repos.json"
    if rcfg_p.exists():
        for k in read_json(str(rcfg_p)).keys():
            if k and not str(k).startswith("."):
                names.add(str(k))
    return sorted(names)


def _cold_storage_label(subpath: str = "") -> str:
    suffix = f"/{subpath}" if subpath else ""
    if _gdrive_is_mounted():
        return f"Drive: colab_agent_workspace{suffix}"
    if _gdrive_token():
        return f"Colab Local + Drive Sync (colab_agent_workspace{suffix})"
    return f"Colab Ephemeral ({COLD}{suffix})"


def resolve_explorer_root(root_kind: str, repo: str) -> tuple[pathlib.Path, str]:
    rk = (root_kind or "hot").strip().lower()
    safe_repo = (repo or "my-vite-app").strip().strip("/").replace("..", "") or "my-vite-app"
    if rk == "workspace":
        base = pathlib.Path(COLD)
        base.mkdir(parents=True, exist_ok=True)
        return base.resolve(), _cold_storage_label()
    if rk == "cold":
        base = (pathlib.Path(COLD) / "repos" / safe_repo)
        base.mkdir(parents=True, exist_ok=True)
        return base.resolve(), _cold_storage_label(f"repos/{safe_repo}")
    if rk == "runs":
        base = (pathlib.Path(COLD) / "runs")
        base.mkdir(parents=True, exist_ok=True)
        return base.resolve(), _cold_storage_label("runs")
    if rk == "all":
        cold_repos = pathlib.Path(COLD) / "repos"
        hot_repos = pathlib.Path(HOT) / "repos"
        base = cold_repos if cold_repos.exists() else hot_repos
        base.mkdir(parents=True, exist_ok=True)
        return base.resolve(), _cold_storage_label("repos") if cold_repos.exists() else "Hot SSD: repos"
    base = pathlib.Path(ensure_hot_repo(safe_repo)).resolve()
    return base, f"Hot SSD: {base}"


def safe_explorer_file(root_kind: str, repo: str, rel_path: str) -> pathlib.Path:
    base, _ = resolve_explorer_root(root_kind, repo)
    clean_rel = str(rel_path or "").lstrip("/")
    target = (base / clean_rel).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"Path escapes explorer root: {rel_path}")
    return target



def get_github_token() -> str:
    for key in ("GITHUB_TOKEN", "GH_TOKEN", "GITHUB_PAT"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    return ""


def github_api(method: str, endpoint: str, token: str, body: dict = None) -> tuple[int, dict]:
    url = f"https://api.github.com{endpoint}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "m4n-Agent-Valley/16.5",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            err_body = {"message": str(e)}
        return e.code, err_body



def push_repo_to_cold_drive(repo: str, quiet: bool = False) -> dict:
    """Native Hot SSD -> Cold Google Drive working-tree mirror (+ optional bare .git sync)."""
    clean = safe_repo_name(repo)
    hot_dir = pathlib.Path(HOT) / "repos" / clean
    cold_dir = pathlib.Path(COLD) / "repos" / clean
    if not hot_dir.exists() or not hot_dir.is_dir():
        return {"ok": False, "error": f"Hot SSD repo not found: {hot_dir}"}

    if not quiet:
        set_op_progress("drive-push", f"Scanning {clean} on Hot SSD...", 12, "syncing", str(hot_dir), active=True)

    skip_parts = set(SKIP_DIRS) | {".git"}
    src_files = [
        f for f in hot_dir.rglob("*")
        if f.is_file() and not any(p in skip_parts for p in f.relative_to(hot_dir).parts)
    ]
    if not src_files:
        if not quiet:
            set_op_progress("drive-push", f"{clean} has 0 syncable files", 0, "error", str(hot_dir), active=False)
        return {"ok": False, "error": f"No syncable files found in {hot_dir}"}

    cold_dir.mkdir(parents=True, exist_ok=True)
    src_rels = set()
    total = len(src_files)
    copied = 0
    bytes_copied = 0
    last_emit = 0.0

    for idx, sf in enumerate(src_files, 1):
        rel = sf.relative_to(hot_dir)
        src_rels.add(rel)
        dst = cold_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        # Skip unchanged files (same size + mtime) for fast Drive FUSE sync
        s_st = sf.stat()
        need_copy = True
        if dst.exists():
            try:
                d_st = dst.stat()
                if d_st.st_size == s_st.st_size and abs(d_st.st_mtime - s_st.st_mtime) < 1.5:
                    need_copy = False
            except OSError as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
        if need_copy:
            shutil.copy2(sf, dst)
            copied += 1
            bytes_copied += s_st.st_size
        now = time.time()
        if not quiet and (idx == total or (now - last_emit >= 0.3)):
            pct = 15 + int(72 * (idx / max(1, total)))
            set_op_progress("drive-push", f"Pushing {clean} to Drive ({idx}/{total})...", pct, "syncing", str(rel), active=True)
            last_emit = now

    # Prune deleted files from Cold Drive mirror
    pruned = 0
    for cf in list(cold_dir.rglob("*")):
        if cf.is_file():
            rel = cf.relative_to(cold_dir)
            if any(p in skip_parts for p in rel.parts):
                continue
            if rel not in src_rels:
                try:
                    cf.unlink()
                    pruned += 1
                except OSError as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)

    # Also sync bare git mirror if one exists
    bare_pushed = False
    bare_repo = pathlib.Path(COLD) / "repos" / f"{clean}.git"
    if bare_repo.exists() and os.path.exists(SYNC_SCRIPT):
        pr = subprocess.run(["bash", SYNC_SCRIPT, clean, "push"], env=_GIT_ENV, timeout=45, check=False)
        bare_pushed = (pr.returncode == 0)

    # Ensure repo is registered in COLD/config/repos.json
    repos_cfg_path = pathlib.Path(COLD) / "config" / "repos.json"
    repos_cfg_path.parent.mkdir(parents=True, exist_ok=True)
    rcfg = read_json(str(repos_cfg_path)) if repos_cfg_path.exists() else {}
    if clean not in rcfg:
        rcfg[clean] = {
            "profile": _detect_repo_profile(hot_dir),
            "gate": "deterministic-syntax-gate",
            "synced_to_drive_at": datetime.datetime.utcnow().isoformat(),
        }
    else:
        rcfg[clean]["synced_to_drive_at"] = datetime.datetime.utcnow().isoformat()
    write_json(str(repos_cfg_path), rcfg)

    drive_rest = _gdrive_sync_repo_to_drive(clean, sorted(src_rels))

    if not quiet:
        sync_note = f" + {drive_rest['uploaded']} uploaded via Drive API" if drive_rest.get("attempted") else ""
        set_op_progress("drive-push", f"Pushed {clean} to Cold Drive ({total} files{sync_note})", 100, "done", str(cold_dir), active=False)
        append_event("merged", "drive-push", f"Ink Mai synced {clean} to Cold Drive ({copied} updated, {total} total files{sync_note})")
        append_event("output_saved", "drive-push", f"Cold Drive mirror updated for {clean}", payload={
            "repo": clean,
            "hot_path": str(hot_dir),
            "cold_path": str(cold_dir),
            "files_written": [str(r) for r in sorted(src_rels)][:25],
            "stage": "drive_pushed",
        })

    return {
        "ok": True,
        "repo": clean,
        "total_files": total,
        "copied_files": copied,
        "pruned_files": pruned,
        "bytes_copied": bytes_copied,
        "bare_pushed": bare_pushed,
        "drive_rest": drive_rest,
        "hot_path": str(hot_dir),
        "cold_path": str(cold_dir),
    }


def push_repo_to_github(repo: str, private: bool = True, create_if_missing: bool = True) -> dict:
    token = get_github_token()
    if not token:
        return {"ok": False, "error": "GITHUB_TOKEN not set in Colab environment/Secrets."}

    wt = pathlib.Path(ensure_hot_repo(repo))
    if not (wt / ".git").exists():
        subprocess.run(["git", "init", "-b", "main"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
        subprocess.run(["git", "add", "-A"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
        subprocess.run(["git", "commit", "-m", "Initial commit from m4n Agent Valley"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)

    # Ensure git user identity exists in Colab
    subprocess.run(["git", "config", "user.name", "m4n Agent Valley"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
    subprocess.run(["git", "config", "user.email", "agent@m4n.local"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)

    # Check existing origin remote
    rem = subprocess.run(["git", "remote", "get-url", "origin"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=20)
    remote_url = rem.stdout.strip() if rem.returncode == 0 else ""

    html_url = ""
    if not remote_url or "github.com" not in remote_url:
        st, me = github_api("GET", "/user", token)
        if st != 200 or not me.get("login"):
            return {"ok": False, "error": f"GitHub auth failed (HTTP {st}): {me.get('message', 'check token')}"}
        owner = me["login"]
        if create_if_missing:
            cst, created = github_api(
                "POST",
                "/user/repos",
                token,
                {"name": repo, "private": bool(private), "auto_init": False, "description": f"Built in m4n Agent Valley ({repo})"},
            )
            if cst not in (201, 422):
                return {"ok": False, "error": f"GitHub create repo failed (HTTP {cst}): {created.get('message', '')}"}
        remote_url = f"https://github.com/{owner}/{repo}.git"
        html_url = f"https://github.com/{owner}/{repo}"
        if rem.returncode == 0:
            subprocess.run(["git", "remote", "set-url", "origin", remote_url], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
        else:
            subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
    else:
        html_url = remote_url[:-4] if remote_url.endswith(".git") else remote_url

    # Stage & commit any local Hot SSD changes before pushing
    st_dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=20, check=False)
    if (st_dirty.stdout or "").strip():
        subprocess.run(["git", "add", "-A"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
        subprocess.run(["git", "commit", "-m", "m4n Agent Valley: sync local game updates"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)

    # Token-safe push via transient http.extraHeader (token is NEVER written to .git/config)
    b64 = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    auth_cfg = ["-c", f"http.extraHeader=Authorization: Basic {b64}"]
    branch_res = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=20)
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 and branch_res.stdout.strip() != "HEAD" else "main"
    push_cmd = ["git"] + auth_cfg + ["push", "-u", "origin", branch]
    pr = subprocess.run(push_cmd, cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=60)
    auto_reconciled = False
    if pr.returncode != 0:
        raw_err = (pr.stderr or pr.stdout or "")
        if any(k in raw_err.lower() for k in ("non-fast-forward", "rejected", "fetch first")):
            # Self-heal diverged remote: fetch + rebase (or -X ours merge keeping local Hot SSD build) + retry push
            subprocess.run(["git"] + auth_cfg + ["fetch", "origin", branch], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=45, check=False)
            rb = subprocess.run(["git"] + auth_cfg + ["pull", "--rebase", "--autostash", "origin", branch], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=60, check=False)
            if rb.returncode != 0:
                subprocess.run(["git", "rebase", "--abort"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=20, check=False)
                subprocess.run(["git", "merge", "--no-edit", "-X", "ours", f"origin/{branch}"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=45, check=False)
            pr = subprocess.run(push_cmd, cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=60)
            auto_reconciled = (pr.returncode == 0)
    if pr.returncode != 0:
        err = (pr.stderr or pr.stdout).replace(token, "***").replace(b64, "***")
        return {"ok": False, "error": f"git push failed: {err[:280]}"}

    return {"ok": True, "repo": repo, "branch": branch, "url": html_url, "remote": remote_url, "auto_reconciled": auto_reconciled}


def scaffold_new_repo(name: str, template: str = "html-vanilla", private: bool = True, push_github: bool = False) -> dict:
    repo = safe_repo_name(name)
    wt = pathlib.Path(f"{HOT}/repos/{repo}")
    wt.mkdir(parents=True, exist_ok=True)

    tpl = (template or "html-vanilla").lower().strip()
    profile_map = {
        "html-vanilla": "static-web",
        "vite-react": "vite-react",
        "python-cli": "python-cli",
        "godot-mono": "godot-csharp",
        "blank": "static-web",
    }
    profile = profile_map.get(tpl, "static-web")

    files = {}
    if tpl == "html-vanilla":
        files["index.html"] = (
            "<!doctype html>\n<html lang=\"en\">\n<head>\n  <meta charset=\"UTF-8\" />\n"
            f"  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\" />\n  <title>{repo}</title>\n"
            "  <link rel=\"stylesheet\" href=\"style.css\" />\n</head>\n<body>\n"
            f"  <main class=\"app\">\n    <h1>{repo}</h1>\n    <p id=\"status\">Ready to build in m4n Agent Valley.</p>\n"
            "    <button id=\"actionBtn\">Test Action</button>\n  </main>\n  <script src=\"app.js\"></script>\n</body>\n</html>\n"
        )
        files["style.css"] = (
            ":root { color-scheme: dark; }\nbody { margin: 0; font-family: system-ui, sans-serif; background: #0e1014; color: #f2ece1; display: grid; place-items: center; min-height: 100vh; }\n"
            ".app { padding: 28px 32px; border: 1px solid #d4a64a55; border-radius: 12px; background: #171a21; text-align: center; }\n"
            "button { margin-top: 12px; padding: 8px 16px; border: 0; border-radius: 8px; background: #d4a64a; color: #111; font-weight: 700; cursor: pointer; }\n"
        )
        files["app.js"] = (
            "document.getElementById('actionBtn')?.addEventListener('click', () => {\n"
            "  const el = document.getElementById('status');\n"
            "  if (el) el.textContent = 'Interactive JS wired at ' + new Date().toLocaleTimeString();\n"
            "});\n"
        )
    elif tpl == "python-cli":
        files["main.py"] = (
            f"#!/usr/bin/env python3\n\"\"\"{repo} CLI entrypoint.\"\"\"\n\ndef greet(name: str = 'world') -> str:\n    return f'Hello, {{name}} from {repo}!'\n\n"
            "if __name__ == '__main__':\n    print(greet())\n"
        )
        files["tests/test_main.py"] = (
            f"from main import greet\n\ndef test_greet():\n    assert '{repo}' in greet('m4n')\n"
        )
    elif tpl == "vite-react":
        files["package.json"] = json.dumps({
            "name": repo,
            "version": "0.1.0",
            "private": True,
            "scripts": {"dev": "vite", "build": "vite build"},
        }, indent=2) + "\n"
        files["index.html"] = f"<!doctype html>\n<html><head><meta charset=\"UTF-8\" /><title>{repo}</title></head><body><div id=\"root\"></div></body></html>\n"
        files["src/App.jsx"] = f"export default function App() {{\n  return <main><h1>{repo}</h1></main>;\n}}\n"
    elif tpl == "godot-mono":
        files["project.godot"] = f"; Engine configuration file.\nconfig_version=5\n\n[application]\nconfig/name=\"{repo}\"\n"

    files["README.md"] = f"# {repo}\n\nScaffolded in **m4n Agent Valley** using template `{tpl}`.\n"
    files[".gitignore"] = "__pycache__/\nnode_modules/\ndist/\n.env\n.DS_Store\n"
    files["agent-os/product/mission.md"] = f"# Product Mission: {repo}\n\n## Goal\nBuild and iterate on `{repo}` ({tpl}) with verified changes.\n"
    files["agent-os/product/tech-stack.md"] = f"# Tech Stack: {repo}\n\n- Template: `{tpl}`\n- Profile: `{profile}`\n"
    files["agent-os/standards/index.yml"] = (
        "root:\n  coding-style:\n    description: Keep edits focused, minimal, and verified before finishing.\n"
    )

    for rel, content in files.items():
        fp = wt / rel
        if not fp.exists():
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")

    # Initialize git & commit
    if not (wt / ".git").exists():
        subprocess.run(["git", "init", "-b", "main"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
    subprocess.run(["git", "config", "user.name", "m4n Agent Valley"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
    subprocess.run(["git", "config", "user.email", "agent@m4n.local"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
    subprocess.run(["git", "add", "-A"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
    subprocess.run(["git", "commit", "-m", f"Initial scaffold ({tpl})"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)

    # Register permanently in COLD/config/repos.json
    repos_cfg_path = f"{COLD}/config/repos.json"
    repos_cfg = read_json(repos_cfg_path)
    repos_cfg[repo] = {
        "profile": profile,
        "template": tpl,
        "gate": "deterministic-syntax-gate",
        "created_at": datetime.datetime.utcnow().isoformat(),
    }
    write_json(repos_cfg_path, repos_cfg)

    # Mirror to Cold Drive (local + Drive REST API v3 when headless)
    if os.path.exists(SYNC_SCRIPT):
        subprocess.run(["bash", SYNC_SCRIPT, repo, "push"], env=_GIT_ENV, timeout=45, check=False)
    try:
        push_repo_to_cold_drive(repo, quiet=True)
    except Exception as _v_exc:
        _VLOG.debug("scaffold cold mirror skipped: %s", _v_exc)

    gh_res = None
    if push_github:
        gh_res = push_repo_to_github(repo, private=private, create_if_missing=True)
        if gh_res.get("ok") and gh_res.get("url"):
            repos_cfg[repo]["github_url"] = gh_res["url"]
            write_json(repos_cfg_path, repos_cfg)

    msg = f"Shiranui created new {tpl} project '{repo}'" + (f" & pushed to {gh_res['url']}" if (gh_res and gh_res.get("ok")) else "")
    append_event("injecting", "new-project", msg, payload={"agent_os_updated": True, "repo": repo})
    return {"ok": True, "repo": repo, "profile": profile, "template": tpl, "github": gh_res}


def _provider_key_present(prov: str) -> bool:
    sec = _read_secrets_dict()
    if prov == "nvidia-nim":
        return bool((os.environ.get("NVIDIA_API_KEY", "") or sec.get("NVIDIA_API_KEY", "")).strip())
    if prov == "groq":
        return bool((os.environ.get("GROQAPITOKEN", "") or os.environ.get("GROQ_API_KEY", "") or sec.get("GROQAPITOKEN", "") or sec.get("GROQ_API_KEY", "")).strip())
    if prov == "cerebras":
        return bool((os.environ.get("CEREAPI", "") or os.environ.get("CEREBRAS_API_KEY", "") or sec.get("CEREAPI", "") or sec.get("CEREBRAS_API_KEY", "")).strip())
    if prov == "mistral":
        return bool((os.environ.get("MISTRALAPI", "") or os.environ.get("MISTRAL_API_KEY", "") or sec.get("MISTRALAPI", "") or sec.get("MISTRAL_API_KEY", "")).strip())
    if prov == "huggingface":
        return bool((os.environ.get("HFAPI", "") or os.environ.get("HF_TOKEN", "") or os.environ.get("HUGGINGFACE_API_KEY", "") or sec.get("HFAPI", "")).strip())
    if prov == "cloudflare":
        return bool((os.environ.get("RESTAPI", "") or os.environ.get("CLOUDFLARE_API_TOKEN", "") or sec.get("RESTAPI", "")).strip())
    if prov == "openai":
        return bool((os.environ.get("OPENAI_API_KEY", "") or sec.get("OPENAI_API_KEY", "")).strip())
    if prov == "gemini":
        return bool((os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "") or sec.get("GEMINI_API_KEY", "")).strip())
    if prov == "openrouter":
        return bool((os.environ.get("OPENROUTER_API_KEY", "") or sec.get("OPENROUTER_API_KEY", "")).strip())
    return True


def _detect_provider(model: str, explicit: str = "") -> str:
    m = (model or "").strip()
    if m.startswith("openai:"):
        return "openai"
    if m.startswith("gemini:"):
        return "gemini"
    if m.startswith("openrouter:"):
        return "openrouter"
    if m.startswith("groq:"):
        return "groq"
    if m.startswith("cerebras:"):
        return "cerebras"
    if m.startswith("mistral:"):
        return "mistral"
    if m.startswith("huggingface:") or m.startswith("hf:"):
        return "huggingface"
    if m.startswith("cloudflare:") or m.startswith("cf:") or m.startswith("@cf/"):
        return "cloudflare"
    if m.startswith("nvidia-nim:"):
        return "nvidia-nim"
    if explicit in ("nvidia-nim", "groq", "cerebras", "mistral", "huggingface", "cloudflare", "openai", "gemini", "openrouter", "local-l4"):
        return explicit
    if m.startswith("nvidia/") or "/" in m:
        return "nvidia-nim"
    return "local-l4"


def active_model_info() -> dict:
    cfg_path = f"{COLD}/config/active_model.json"
    cfg = read_json(cfg_path)
    providers = {
        "nvidia-nim": _provider_key_present("nvidia-nim"),
        "groq": _provider_key_present("groq"),
        "cerebras": _provider_key_present("cerebras"),
        "mistral": _provider_key_present("mistral"),
        "huggingface": _provider_key_present("huggingface"),
        "cloudflare": _provider_key_present("cloudflare"),
        "openai": _provider_key_present("openai"),
        "gemini": _provider_key_present("gemini"),
        "openrouter": _provider_key_present("openrouter"),
        "local-l4": False,
    }
    local_mid = None
    try:
        with urllib.request.urlopen(f"{LLM_BASE}/v1/models", timeout=1.5) as r:
            data = json.loads(r.read().decode())
            local_mid = data["data"][0]["id"] if data.get("data") else "majorana-1"
            providers["local-l4"] = True
    except Exception as _v_exc:
        _VLOG.debug('suppressed %s', _v_exc)

    sel_model = os.environ.get("BRAIN_MODEL", "").strip() or cfg.get("model", "")
    sel_prov = _detect_provider(sel_model, cfg.get("provider", "")) if sel_model else ""

    if sel_model and sel_prov != "local-l4" and providers.get(sel_prov):
        return {"up": True, "id": sel_model, "provider": sel_prov, "providers": providers}
    if sel_model and sel_prov == "local-l4" and providers["local-l4"]:
        return {"up": True, "id": local_mid or sel_model, "provider": "local-l4", "providers": providers}
    # Graceful fallback detection (never breaks if a secret is missing)
    if providers["nvidia-nim"]:
        return {"up": True, "id": "nvidia/nemotron-3-ultra-550b-a55b", "provider": "nvidia-nim", "providers": providers}
    if providers["gemini"]:
        return {"up": True, "id": "gemini:gemini-2.5-pro", "provider": "gemini", "providers": providers}
    if providers["openai"]:
        return {"up": True, "id": "openai:gpt-4.1", "provider": "openai", "providers": providers}
    if providers["openrouter"]:
        return {"up": True, "id": "openrouter:anthropic/claude-sonnet-4", "provider": "openrouter", "providers": providers}
    if providers["local-l4"]:
        return {"up": True, "id": local_mid or "majorana-1", "provider": "local-l4", "providers": providers}
    return {"up": False, "id": sel_model or None, "provider": sel_prov or "none", "providers": providers}


def has_pending_hitl() -> bool:
    for fp in glob.glob(f"{COLD}/runs/state/*.json"):
        try:
            if read_json(fp).get("stage") == "AWAIT_APPROVAL":
                return True
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)
    return False


def worker_loop():
    while True:
        job = TASK_Q.get()
        touch_activity()
        tid = job["task_id"]
        repo = job.get("repo", "my-vite-app")
        prompt = job.get("prompt", "")
        spec_dir = job.get("spec_dir", "")
        standards = job.get("standards", [])
        arch_gear = _parse_arch_gear(job.get("arch_gear", 1))
        decision = (job.get("hitl_decision") or "").lower().strip()
        STATE.update({"task_id": tid, "repo": repo, "model": "majorana-1"})
        try:
            state_dir = pathlib.Path(f"{COLD}/runs/state")
            state_dir.mkdir(parents=True, exist_ok=True)
            st_file = state_dir / f"{tid}.json"
            cur = read_json(str(st_file)) if st_file.exists() else {"task_id": tid, "repo": repo}

            if decision in ("approve", "approved", "merge"):
                wt = pathlib.Path(ensure_hot_repo(repo))
                pushed_drive = False
                pushed_gh = False
                gh_url = ""
                if (wt / ".git").exists():
                    subprocess.run(["git", "config", "user.name", "m4n Agent Valley"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                    subprocess.run(["git", "config", "user.email", "agent@m4n.local"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                    subprocess.run(["git", "add", "-A"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                    subprocess.run(["git", "commit", "-m", f"m4n Majorana: {tid}"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                    if os.path.exists(SYNC_SCRIPT):
                        pr = subprocess.run(["bash", SYNC_SCRIPT, repo, "push"], env=_GIT_ENV, timeout=45, check=False)
                        pushed_drive = (pr.returncode == 0)
                    # Auto-push to GitHub if GITHUB_TOKEN is available and origin points to GitHub
                    if get_github_token():
                        rem = subprocess.run(["git", "remote", "get-url", "origin"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=20)
                        if rem.returncode == 0 and "github.com" in rem.stdout:
                            gh_r = push_repo_to_github(repo, create_if_missing=False)
                            pushed_gh = bool(gh_r.get("ok"))
                            gh_url = gh_r.get("url", "")
                cur.update({
                    "stage": "MERGED",
                    "status": "merged",
                    "pushed": pushed_drive,
                    "pushed_github": pushed_gh,
                    "github_url": gh_url,
                    "merged_at": datetime.datetime.utcnow().isoformat(),
                })
                st_file.write_text(json.dumps(cur, indent=2), encoding="utf-8")
                notes = []
                if pushed_drive:
                    notes.append("Drive")
                if pushed_gh:
                    notes.append("GitHub")
                suffix = f" (pushed to {' + '.join(notes)})" if notes else ""
                append_event("merged", tid, f"Approved & merged {tid}{suffix}")
                append_event("output_saved", tid, f"Saved outputs for {repo}", payload={
                    "repo": repo,
                    "hot_path": f"{HOT}/repos/{repo}",
                    "cold_path": f"{COLD}/repos/{repo}",
                    "files_written": cur.get("files_written", [])[:25],
                    "stage": "merged",
                })
                trigger_shiranui_brainstorm(repo, last_task_id=tid, last_prompt=prompt, files_written=cur.get("files_written", []))
            elif decision in ("reject", "rejected", "dismiss"):
                cur.update({"stage": "REJECTED", "status": "rejected"})
                st_file.write_text(json.dumps(cur, indent=2), encoding="utf-8")
                append_event("rejected", tid, f"Rejected {tid}")
            else:
                CANCEL_EVENT.clear()
                ensure_hot_repo(repo)
                mod = load_brain_module()
                mod.run_task(tid, repo, prompt, max_steps=int(job.get("max_steps") or 0), spec_dir=spec_dir, standards=standards, cancel_event=CANCEL_EVENT, arch_gear=arch_gear)
                if st_file.exists():
                    post_st = read_json(str(st_file))
                    if post_st.get("stage") == "AWAIT_APPROVAL":
                        notify_gmail_hitl(post_st)
        except Exception as exc:
            print(f"[MAJORANA-WORKER] ERROR on {tid}: {exc}", flush=True)
            append_event("agent_stopped", tid, f"Agent stopped unexpectedly: {exc}")
            append_event("blocked", tid, f"Worker error: {exc}")
        finally:
            STATE.update({"task_id": None, "repo": None, "model": None})
            TASK_Q.task_done()


BRAINSTORM_FILE = f"{COLD}/runs/brainstorm_latest.json"
_BS_FILE_LOCK = threading.Lock()


def trigger_shiranui_brainstorm(repo_name: str, last_task_id: str = "", last_prompt: str = "", files_written=None):
    """Spawn a non-blocking Shiranui Council brainstorm right after a successful build merge."""
    def _run():
        try:
            mod = load_brain_module()
            if hasattr(mod, "brainstorm_next_plans"):
                bs_res = mod.brainstorm_next_plans(repo_name, last_task_id=last_task_id, last_prompt=last_prompt, files_written=files_written or [], auto_delay_sec=300)
                notify_gmail_council(bs_res if isinstance(bs_res, dict) else get_brainstorm_state())
        except Exception as exc:
            append_event("warn", last_task_id or "brainstorm", f"Shiranui brainstorm skipped: {exc}")
    threading.Thread(target=_run, daemon=True).start()


def get_brainstorm_state(bs_path: str = None) -> dict:
    fp = bs_path or BRAINSTORM_FILE
    if not os.path.exists(fp):
        return {"status": "none", "plans": [], "remaining_sec": 0}
    try:
        doc = read_json(fp)
        if doc.get("status") == "pending":
            created_ts = float(doc.get("created_at_ts") or 0)
            target_ts = float(doc.get("auto_dispatch_at", 0))
            # Clamp any legacy 15m (900s) brainstorm JSON on disk down to 5m (300s)
            if created_ts > 0 and (target_ts - created_ts) > 305:
                target_ts = created_ts + 300.0
                doc["auto_dispatch_at"] = round(target_ts, 2)
                doc["auto_delay_sec"] = 300
            rem = max(0, min(300, int(target_ts - time.time())))
        else:
            rem = 0
        doc["remaining_sec"] = rem
        return doc
    except Exception:
        return {"status": "none", "plans": [], "remaining_sec": 0}


def dispatch_brainstorm_plan(plan_id: str = "mai_shiranui", auto_triggered: bool = False, bs_path: str = None) -> dict:
    """Mark brainstorm chosen/auto_dispatched and enqueue the selected Shiranui plan onto TASK_Q."""
    fp = bs_path or BRAINSTORM_FILE
    with _BS_FILE_LOCK:
        if not os.path.exists(fp):
            return {"ok": False, "error": "No active brainstorm found."}
        doc = read_json(fp)
        if doc.get("status") != "pending":
            return {"ok": False, "error": f"Brainstorm already {doc.get('status')}."}
        plans = doc.get("plans") or []
        chosen = next((p for p in plans if p.get("id") == plan_id), None) or (plans[0] if plans else None)
        if not chosen:
            return {"ok": False, "error": "Plan not found."}
        repo = doc.get("repo") or "my-vite-app"
        tid = f"mai-auto-{int(time.time()) % 100000}" if auto_triggered else f"plan-{int(time.time()) % 100000}"
        doc["status"] = "auto_dispatched" if auto_triggered else "chosen"
        doc["chosen_plan_id"] = chosen["id"]
        doc["dispatched_task_id"] = tid
        pathlib.Path(fp).write_text(json.dumps(doc, indent=2), encoding="utf-8")

    gear = _parse_arch_gear(chosen.get("recommended_gear", 0))
    TASK_Q.put({
        "repo": repo,
        "model": active_model_info().get("model", "majorana-1"),
        "task_id": tid,
        "prompt": chosen["prompt"],
        "spec_dir": "",
        "standards": [],
        "arch_gear": gear,
    })
    who = "15m timer elapsed -> auto-dispatching Mai Shiranui's plan" if auto_triggered else f"Dispatching {chosen['author']}'s plan"
    append_event("injecting", tid, f"{who}: {chosen['title']}")
    return {"ok": True, "task_id": tid, "plan": chosen, "auto_triggered": auto_triggered}


def check_brainstorm_auto_dispatch(bs_path: str = None) -> bool:
    """If a pending brainstorm hit its 15-min deadline and the factory is idle, auto-run Mai Shiranui's plan."""
    if STATE["task_id"] or STATE["switching_model"] or not TASK_Q.empty() or has_pending_hitl():
        return False
    st = get_brainstorm_state(bs_path)
    if st.get("status") == "pending" and st.get("remaining_sec", 1) <= 0:
        res = dispatch_brainstorm_plan(st.get("default_plan_id") or "mai_shiranui", auto_triggered=True, bs_path=bs_path)
        return bool(res.get("ok"))
    return False


def watchdog_loop():
    while True:
        time.sleep(10)
        if STATE["task_id"] or STATE["switching_model"] or has_pending_hitl():
            touch_activity()
            continue
        try:
            if check_brainstorm_auto_dispatch():
                touch_activity()
                continue
        except Exception as _v_exc:
            _VLOG.debug('suppressed %s', _v_exc)
        if time.time() - LAST_ACTIVITY > IDLE_TIMEOUT_SEC:
            print("[WATCHDOG] 15-min idle timeout reached.", flush=True)
            touch_activity()


def ensure_hot_repo(repo_name: str) -> str:
    hot_dir = f"{HOT}/repos/{repo_name}"
    if not os.path.exists(hot_dir) and os.path.exists(SYNC_SCRIPT):
        subprocess.run(["bash", SYNC_SCRIPT, repo_name, "bootstrap"], env=_GIT_ENV, timeout=45, check=False)
    os.makedirs(hot_dir, exist_ok=True)
    return hot_dir


def get_agent_os_state(repo_name: str) -> dict:
    repos = read_json(f"{COLD}/config/repos.json")
    default_prof = repos.get(repo_name, {}).get("profile", "vite-react")
    profiles = sorted([os.path.basename(p) for p in glob.glob(f"{PROFILES_DIR}/*") if os.path.isdir(p)])
    hot_dir = ensure_hot_repo(repo_name)
    os_dir = os.path.join(hot_dir, "agent-os")

    product = {}
    for fn in ("mission.md", "roadmap.md", "tech-stack.md"):
        fp = os.path.join(os_dir, "product", fn)
        product[fn] = open(fp, "r", encoding="utf-8").read() if os.path.exists(fp) else ""

    idx_fp = os.path.join(os_dir, "standards", "index.yml")
    index_yml = open(idx_fp, "r", encoding="utf-8").read() if os.path.exists(idx_fp) else ""

    standards = []
    for fp in sorted(glob.glob(os.path.join(os_dir, "standards", "*.md"))):
        name = os.path.basename(fp)
        standards.append({"path": f"standards/{name}", "name": name, "content": open(fp, "r", encoding="utf-8").read()})

    specs = []
    for sp_dir in sorted(glob.glob(os.path.join(os_dir, "specs", "*")), reverse=True):
        if os.path.isdir(sp_dir):
            slug = os.path.basename(sp_dir)
            plan_fp = os.path.join(sp_dir, "plan.md")
            shape_fp = os.path.join(sp_dir, "shape.md")
            specs.append({
                "dir": slug,
                "slug": slug,
                "plan": open(plan_fp, "r", encoding="utf-8").read() if os.path.exists(plan_fp) else "",
                "shape": open(shape_fp, "r", encoding="utf-8").read() if os.path.exists(shape_fp) else "",
            })

    return {
        "repo": repo_name,
        "default_profile": default_prof,
        "profiles": profiles,
        "product": product,
        "index_yml": index_yml,
        "standards": standards,
        "specs": specs,
    }


def list_proposals() -> list[dict]:
    out = []
    for fp in sorted(glob.glob(f"{PROPOSALS_DIR}/*.md"), reverse=True):
        out.append({"id": pathlib.Path(fp).stem, "content": open(fp, "r", encoding="utf-8").read()})
    return out


import sys as _v16_sys
from pathlib import Path as _V16Path
for _v16_candidate in (str(_V16Path(__file__).resolve().parent), str(_V16Path(__file__).resolve().parent.parent)):
    if _v16_candidate not in _v16_sys.path:
        _v16_sys.path.insert(0, _v16_candidate)
try:
    from app_v16_routes import V16Routes
    V16_ROUTES = V16Routes(
        cold_dir=os.environ.get("COLD", "/content/drive/MyDrive/colab_agent_workspace"),
        hot_dir=os.environ.get("HOT", "/content/hot"),
    )
except Exception as _v16_imp_exc:
    _VLOG.warning("app_v16_routes import fallback active: %s", _v16_imp_exc)
    class _NoopV16Routes:
        def handle_get(self, _handler):
            return False
        def handle_post(self, _handler):
            return False
    V16_ROUTES = _NoopV16Routes()


class FactoryHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With, X-Colab-Runtime-Proxy-Token")

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _resolve_valley_html(self) -> pathlib.Path:
        here = pathlib.Path(__file__).resolve().parent
        valley = next(
            (p for p in (here / "web" / "valley_v16.html", here / "valley_v16.html") if p.exists()),
            here / "web" / "valley_v16.html",
        )
        if not valley.exists():
            alt = pathlib.Path("/content/drive/MyDrive/majoranawp/valley.html")
            if alt.exists():
                valley.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(alt, valley)
        return valley

    def _json(self, obj, code=200):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self._send_cors_headers()
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if V16_ROUTES.handle_get(self):
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            return self._json({"ok": True, "port": PORT, "version": "18.6.0-ota"})

        if path == "/api/ui/manifest":
            valley = self._resolve_valley_html()
            if not valley.exists():
                return self._json({"ok": False, "error": "valley_v16.html not found"}, 404)
            body = valley.read_bytes()
            sha = hashlib.sha256(body).hexdigest()
            st = valley.stat()
            return self._json({
                "ok": True,
                "version": f"18.6.0-ota-{sha[:8]}",
                "sha256": sha,
                "size": len(body),
                "mtime": int(st.st_mtime),
                "bundle_url": "/api/ui/bundle",
            })

        if path == "/api/ui/bundle":
            valley = self._resolve_valley_html()
            if not valley.exists():
                return self._json({"ok": False, "error": "valley_v16.html not found"}, 404)
            body = valley.read_bytes()
            sha = hashlib.sha256(body).hexdigest()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self._send_cors_headers()
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Valley-SHA256", sha)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path in ("/", "/index.html", "/valley_v16.html"):
            valley = self._resolve_valley_html()
            if valley.exists():
                body = valley.read_bytes()
            else:
                body = b"<h1>m4n Factory Running</h1><p>Place valley_v16.html in factory/web/valley_v16.html and reload.</p>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # Live static preview for any repo file: GET /preview/<repo>/<path>
        if path.startswith("/preview/"):
            rest = urllib.parse.unquote(path[len("/preview/"):])
            parts = rest.split("/", 1)
            repo = parts[0] if parts else ""
            rel = parts[1] if len(parts) > 1 and parts[1] else "index.html"
            try:
                fp = safe_repo_file(repo, rel)
                if fp.is_dir():
                    fp = fp / "index.html"
                if not fp.exists() or not fp.is_file():
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(f"File not found: {rel}".encode("utf-8"))
                    return
                ctype, _ = mimetypes.guess_type(str(fp))
                body = fp.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            except Exception as exc:
                self.send_response(403)
                self.end_headers()
                self.wfile.write(str(exc).encode("utf-8"))
                return

        if path == "/api/files/tree":
            repo = qs.get("repo", ["my-vite-app"])[0]
            root_kind = qs.get("root", ["hot"])[0]
            subdir_raw = qs.get("subdir", [""])[0].strip().strip("/")
            query = qs.get("q", [""])[0].strip().lower()
            try:
                base, abs_label = resolve_explorer_root(root_kind, repo)
                cur_dir = (base / subdir_raw).resolve() if subdir_raw else base
                if not cur_dir.is_relative_to(base):
                    return self._json({"ok": False, "error": "Subdir escapes explorer root"}, 403)
                if not cur_dir.exists() or not cur_dir.is_dir():
                    cur_dir = base
                    subdir_raw = ""
                rel_cur = "" if cur_dir == base else str(cur_dir.relative_to(base)).replace("\\", "/")
                parent_sub = ""
                if rel_cur:
                    parent_sub = "/".join(rel_cur.split("/")[:-1])
                files = []
                if query:
                    for root_dir, dirs, fnames in os.walk(cur_dir):
                        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                        for d in dirs:
                            dp = pathlib.Path(root_dir) / d
                            rel_d = str(dp.relative_to(base)).replace("\\", "/")
                            if query in rel_d.lower():
                                files.append({"name": d, "path": rel_d, "is_dir": True, "size": 0, "mtime": int(dp.stat().st_mtime), "is_html": False})
                        for fn in sorted(fnames):
                            fp = pathlib.Path(root_dir) / fn
                            rel = str(fp.relative_to(base)).replace("\\", "/")
                            if query not in rel.lower():
                                continue
                            st = fp.stat()
                            files.append({
                                "name": fn,
                                "path": rel,
                                "is_dir": False,
                                "size": st.st_size,
                                "mtime": int(st.st_mtime),
                                "is_html": fp.suffix.lower() in (".html", ".htm"),
                            })
                            if len(files) >= 300:
                                break
                        if len(files) >= 300:
                            break
                else:
                    dir_entries = []
                    file_entries = []
                    for child in sorted(cur_dir.iterdir(), key=lambda x: x.name.lower()):
                        if child.name in SKIP_DIRS:
                            continue
                        rel = str(child.relative_to(base)).replace("\\", "/")
                        try:
                            st = child.stat()
                        except OSError:
                            continue
                        if child.is_dir():
                            dir_entries.append({
                                "name": child.name,
                                "path": rel,
                                "is_dir": True,
                                "size": 0,
                                "mtime": int(st.st_mtime),
                                "is_html": False,
                            })
                        elif child.is_file():
                            file_entries.append({
                                "name": child.name,
                                "path": rel,
                                "is_dir": False,
                                "size": st.st_size,
                                "mtime": int(st.st_mtime),
                                "is_html": child.suffix.lower() in (".html", ".htm"),
                            })
                    files = (dir_entries + file_entries)[:350]
                disp_path = f"{abs_label}/{rel_cur}" if rel_cur else abs_label
                return self._json({
                    "ok": True,
                    "root": root_kind,
                    "subdir": rel_cur,
                    "parent_subdir": parent_sub,
                    "abs_path": disp_path,
                    "repo": repo,
                    "repos_list": list_all_repos(),
                    "files": files,
                    "has_github_token": bool(get_github_token()),
                })
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/files/read":
            repo = qs.get("repo", ["my-vite-app"])[0]
            root_kind = qs.get("root", ["hot"])[0]
            rel = qs.get("path", [""])[0]
            try:
                fp = safe_explorer_file(root_kind, repo, rel)
                if not fp.exists() or not fp.is_file():
                    return self._json({"ok": False, "error": "File not found"}, 404)
                content = fp.read_text(encoding="utf-8", errors="replace")[:120000]
                return self._json({"ok": True, "root": root_kind, "repo": repo, "path": rel, "content": content, "size": fp.stat().st_size})
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 403)

        if path == "/api/files/download":
            repo = qs.get("repo", ["my-vite-app"])[0]
            root_kind = qs.get("root", ["hot"])[0]
            rel = qs.get("path", [""])[0]
            try:
                fp = safe_explorer_file(root_kind, repo, rel)
                if not fp.exists() or not fp.is_file():
                    return self._json({"ok": False, "error": "File not found"}, 404)
                raw = fp.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fp.name}"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 403)

        if path == "/api/config":
            return self._json({
                "repos": read_json(f"{COLD}/config/repos.json"),
                "models": read_json(f"{COLD}/config/models.json"),
                "has_github_token": bool(get_github_token()),
            })

        if path == "/api/agent-os":
            repo = qs.get("repo", ["my-vite-app"])[0]
            return self._json(get_agent_os_state(repo))

        if path == "/api/proposals":
            return self._json(list_proposals())

        if path == "/api/lessons":
            q = (qs.get("q", [""])[0] or "").strip()
            try:
                top_k = max(1, min(30, int(qs.get("top_k", ["8"])[0])))
            except Exception:
                top_k = 8
            files_q = [f.strip() for f in (qs.get("files", [""])[0] or "").split(",") if f.strip()]
            retrieved = ""
            try:
                mod = load_brain_module()
                if hasattr(mod, "retrieve_relevant_lessons"):
                    retrieved = mod.retrieve_relevant_lessons(q, files=files_q, top_k=top_k)
            except Exception as exc:
                return self._json({"query": q, "top_k": top_k, "lessons": [], "error": str(exc)}, 500)
            return self._json({"query": q, "top_k": top_k, "lessons": [ln for ln in retrieved.splitlines() if ln.strip()]})

        if path == "/api/gear-stats":
            try:
                mod = load_brain_module()
                stats = mod.get_gear_stats() if hasattr(mod, "get_gear_stats") else {"gears": {}, "recent": []}
                return self._json(stats)
            except Exception as exc:
                return self._json({"gears": {}, "recent": [], "error": str(exc)}, 500)

        if path == "/api/models/scan":
            prov = qs.get("provider", ["nvidia-nim"])[0]
            return self._json(scan_provider_free_models(prov))

        if path == "/api/preflight":
            try:
                mod = load_brain_module()
                pf = mod.preflight_check(force_l4=True) if hasattr(mod, "preflight_check") else {"ready": True}
                return self._json(pf)
            except Exception as exc:
                return self._json({"ready": False, "error": str(exc)}, 500)

        if path == "/api/brainstorm":
            return self._json(get_brainstorm_state())

        if path == "/api/valley/preset":
            p = pathlib.Path(f"{COLD}/config/valley_preset.json")
            prefs = read_json(str(p)) if p.exists() else {"mode": "god", "reasoning": "medium"}
            return self._json({"ok": True, "mode": prefs.get("mode", "god"), "reasoning": prefs.get("reasoning", "medium")})

        if path == "/api/agy/prefs":
            p = pathlib.Path(f"{COLD}/config/agy_prefs.json")
            prefs = read_json(str(p)) if p.exists() else {"model": "gemini-4-hydrogen-medium", "effort": "auto", "mode": "accept-edits"}
            return self._json({"ok": True, **prefs})

        if path == "/api/gmail/config":
            cfg = get_gmail_config()
            cfg.pop("app_password", None)
            return self._json({"ok": True, **cfg})

        if path == "/api/apps/list":
            return self._json({"ok": True, "apps": _list_repo_apps()})

        if path == "/api/autosim/workspace-inputs":
            return self._json(_list_autosim_workspace_inputs())

        if path.startswith("/apps/"):
            return _proxy_app_request(self, "GET", self.path)

        if path == "/api/autosim/status":
            try:
                as_mod = load_autosim_module()
                return self._json({"ok": True, "datasets": as_mod.BUILTIN_DATASETS, "runs": as_mod.list_runs(COLD)})
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/autosim/tree":
            run_id = (qs.get("run_id") or [""])[0].strip()
            if not run_id:
                return self._json({"ok": False, "error": "run_id required"}, 400)
            try:
                as_mod = load_autosim_module()
                res = as_mod.get_run_tree(run_id, cold_dir=COLD)
                return self._json(res, 200 if res.get("ok") else 404)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/autosim/viz":
            run_id = (qs.get("run_id") or [""])[0].strip()
            if not run_id:
                return self._json({"ok": False, "error": "run_id required"}, 400)
            try:
                as_mod = load_autosim_module()
                html_doc = as_mod.render_autosim_viewer_html(run_id, cold_dir=COLD).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_doc)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html_doc)
                return
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/progress":
            return self._json(dict(OP_PROGRESS))

        if path == "/api/status":
            rem = max(0, int(IDLE_TIMEOUT_SEC - (time.time() - LAST_ACTIVITY)))
            return self._json({
                "llm": active_model_info(),
                "queued": TASK_Q.qsize(),
                "active": dict(STATE),
                "watchdog": {"enabled": True, "paused": bool(STATE["task_id"] or has_pending_hitl()), "remaining_sec": rem},
            })

        if path == "/api/events":
            events = []
            if os.path.exists(EVENTS_LOG):
                with open(EVENTS_LOG, "r", encoding="utf-8") as f:
                    for line in f.readlines()[-150:]:
                        try:
                            events.append(json.loads(line))
                        except Exception as _v_exc:
                            _VLOG.debug('suppressed %s', _v_exc)
            return self._json(events)

        if path == "/api/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self._send_cors_headers()
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            pos = os.path.getsize(EVENTS_LOG) if os.path.exists(EVENTS_LOG) else 0
            try:
                while True:
                    if os.path.exists(EVENTS_LOG):
                        if os.path.getsize(EVENTS_LOG) < pos:
                            pos = 0
                        with open(EVENTS_LOG, "r", encoding="utf-8") as f:
                            f.seek(pos)
                            for line in f:
                                if line.strip():
                                    self.wfile.write(f"data: {line.strip()}\n\n".encode("utf-8"))
                                    self.wfile.flush()
                            pos = f.tell()
                    time.sleep(0.5)
            except Exception:
                return

        if path == "/api/autosim/report":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            run_id = (qs.get("run_id") or [""])[0].strip()
            fmt = (qs.get("format") or ["json"])[0].strip().lower()
            if not run_id:
                return self._json({"ok": False, "error": "run_id required"}, 400)
            try:
                as_mod = load_autosim_module()
                rp = as_mod.get_report_path(run_id, cold_dir=COLD)
                if rp.exists():
                    md = rp.read_text(encoding="utf-8")
                    res = {"ok": True, "run_id": run_id, "path": str(rp), "bytes": len(md.encode("utf-8")), "markdown": md}
                else:
                    res = as_mod.generate_research_report(run_id, cold_dir=COLD, write_file=True)
                if not res.get("ok"):
                    return self._json(res, 404)
                if fmt in ("md", "text", "raw"):
                    data = res["markdown"].encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/markdown; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                return self._json(res, 200)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/skills/audit":
            try:
                mod = load_brain_module()
                if not hasattr(mod, "get_role_skills_audit"):
                    return self._json({"ok": False, "error": "get_role_skills_audit not available"}, 500)
                return self._json(mod.get_role_skills_audit(), 200)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/secrets":
            sec = _read_secrets_dict()
            status_map = {}
            for k in _KNOWN_SECRET_KEYS:
                val = (os.environ.get(k, "") or str(sec.get(k, "") or "")).strip()
                status_map[k] = bool(val)
            return self._json({
                "ok": True,
                "keys": status_map,
                "configured_count": sum(1 for v in status_map.values() if v),
                "storage_label": _cold_storage_label("config/secrets.json"),
                "drive_sync_ready": _gdrive_is_mounted() or bool(_gdrive_token()),
            })

        if path == "/api/agents/roster":
            manifest_path = pathlib.Path(__file__).resolve().parent / "role_skills_manifest.json"
            roster = read_json(str(manifest_path)) if manifest_path.exists() else {}
            return self._json({"ok": True, "roster": roster, "agents": STATE.get("agents") or {}})

        if path == "/api/session/status":
            sfile = pathlib.Path(f"{COLD}/runs/session_state.json")
            saved = read_json(str(sfile)) if sfile.exists() else {}
            req_repo = (qs.get("repo") or [""])[0].strip()
            last_repo = saved.get("repo") or STATE.get("repo") or ""
            can_resume = bool(saved.get("task_id")) and (not req_repo or req_repo == last_repo)
            return self._json({
                "ok": True,
                "resumable": can_resume,
                "last_active_repo": last_repo,
                "session": saved if can_resume else None,
            })

        if path == "/api/llm/cooldowns":
            try:
                mod = load_brain_module()
                if not hasattr(mod, "get_cooldown_status"):
                    return self._json({"ok": False, "error": "get_cooldown_status not available"}, 500)
                return self._json(mod.get_cooldown_status(), 200)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        self._json({"error": "not found"}, 404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/apps/"):
            return _proxy_app_request(self, "POST", self.path)

        if path not in ("/api/agent/override", "/api/repos/delete", "/api/files/delete", "/api/repos/pull", "/api/hitl", "/api/gmail/config", "/api/gmail/test", "/api/evolve", "/api/evolve/apply", "/api/agy/prefs", "/api/valley/preset", "/api/media/analyze", "/api/inkmai/chat", "/api/repos/push-drive", "/api/autosim/start", "/api/autosim/step", "/api/autosim/branch", "/api/autosim/auto", "/api/handover", "/api/terminal/exec", "/api/majorana/wake", "/api/apps/start", "/api/apps/stop", "/api/autosim/send-report"):
            if V16_ROUTES.handle_post(self):
                return
        touch_activity()
        length = int(self.headers.get("Content-Length", "0") or "0")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except json.JSONDecodeError as exc:
            return self._json({"ok": False, "error": f"Invalid JSON: {exc}"}, 400)

        if path == "/api/agent/override":
            note = (body.get("note") or body.get("message") or "").strip()
            tid = (body.get("task_id") or STATE.get("task_id") or "active").strip() or "active"
            if not note:
                return self._json({"ok": False, "error": "note is required"}, 400)
            steer_file = pathlib.Path(f"{COLD}/runs/steer.jsonl")
            steer_file.parent.mkdir(parents=True, exist_ok=True)
            is_auto = bool(body.get("auto"))
            entry = {"ts": time.time(), "task_id": tid, "hero": "auto_steer" if is_auto else "operator", "msg": note, "auto": is_auto}
            with steer_file.open("a", encoding="utf-8") as sf:
                sf.write(json.dumps(entry, ensure_ascii=False) + "\n")
            ev_msg = f"Automatically steered/continued (10s alert timer): {note}" if is_auto else f"Operator steered: {note}"
            append_event("override_injected", tid, ev_msg, payload={"note": note, "auto": is_auto})
            resumed = False
            # If idle and user says continue / exceed steps, auto-resume last blocked task with higher step cap
            if STATE.get("task_id") is None and re.search(r"(continue|exceed|keep\s+going|ignore.*step|resume)", note, re.I):
                try:
                    st_dir = pathlib.Path(f"{COLD}/runs/state")
                    if st_dir.exists():
                        st_files = sorted(st_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
                        for sf_p in st_files[:3]:
                            doc = read_json(str(sf_p))
                            if doc.get("status") in ("blocked", "failed") or doc.get("stage") == "BLOCKED":
                                r_tid = f"{doc.get('task_id', 'task')}-r"
                                r_repo = doc.get("repo") or "my-vite-app"
                                r_prompt = (doc.get("prompt") or "") + f"\n\nOPERATOR CONTINUATION STEERING: {note}"
                                TASK_Q.put({"task_id": r_tid, "repo": r_repo, "prompt": r_prompt, "arch_gear": 0, "max_steps": 0})
                                append_event("injecting", r_tid, f"Auto-resumed {r_repo} with unlimited steps from operator steering")
                                resumed = True
                                break
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
            return self._json({"ok": True, "task_id": tid, "note": note, "resumed": resumed})

        if path == "/api/factory/reset-fresh":
            del_repos = body.get("delete_repos")
            if del_repos is None:
                del_repos = ["Spiderman"]
            res = reset_factory_fresh(delete_repos=del_repos)
            return self._json(res)

        if path == "/api/watchdog/ping":
            return self._json({"ok": True})

        if path == "/api/secrets":
            raw_keys = body.get("keys") if isinstance(body.get("keys"), dict) else body
            sec = _read_secrets_dict()
            updated_keys = []
            for k in _KNOWN_SECRET_KEYS:
                v = raw_keys.get(k) if isinstance(raw_keys, dict) else None
                if isinstance(v, str) and v.strip():
                    clean_v = v.strip()
                    sec[k] = clean_v
                    os.environ[k] = clean_v
                    updated_keys.append(k)
            if updated_keys:
                _write_secrets_dict(sec)
            mirrored = False
            if updated_keys and not _gdrive_is_mounted() and _gdrive_token():
                sp = pathlib.Path(f"{COLD}/config/secrets.json")
                if sp.exists():
                    mirrored = _gdrive_upsert_bytes(["config", "secrets.json"], sp.read_bytes(), "application/json")
            status_map = {
                k: bool((os.environ.get(k, "") or str(sec.get(k, "") or "")).strip())
                for k in _KNOWN_SECRET_KEYS
            }
            return self._json({
                "ok": True,
                "updated_count": len(updated_keys),
                "keys": status_map,
                "configured_count": sum(1 for v in status_map.values() if v),
                "mirrored_to_drive": mirrored,
            })

        if path == "/api/pause":
            if "paused" in body:
                if body.get("paused"):
                    PAUSED_EVENT.set()
                else:
                    PAUSED_EVENT.clear()
            else:
                if PAUSED_EVENT.is_set():
                    PAUSED_EVENT.clear()
                else:
                    PAUSED_EVENT.set()
            return self._json({"ok": True, "paused": PAUSED_EVENT.is_set()})

        if path == "/api/cancel":
            CANCEL_EVENT.set()
            PAUSED_EVENT.clear()
            return self._json({"ok": True, "cancelled": True})

        if path == "/api/hitl/pause":
            next_paused = bool(body.get("paused", True))
            if next_paused:
                PAUSED_EVENT.set()
            else:
                PAUSED_EVENT.clear()
            return self._json({"ok": True, "paused": next_paused, "ahri_gate": {"paused": next_paused}})

        if path == "/api/session/exit":
            repo = (body.get("repo") or STATE.get("repo") or "my-vite-app").strip()
            sfile = pathlib.Path(f"{COLD}/runs/session_state.json")
            sfile.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "repo": repo,
                "task_id": STATE.get("task_id") or f"saved-{int(time.time())}",
                "stage": STATE.get("stage") or "IDLE",
                "saved_at": datetime.datetime.utcnow().isoformat(),
            }
            write_json(str(sfile), doc)
            return self._json({"ok": True, "saved": doc})

        if path == "/api/session/resume":
            repo = (body.get("repo") or STATE.get("repo") or "").strip()
            sfile = pathlib.Path(f"{COLD}/runs/session_state.json")
            saved = read_json(str(sfile)) if sfile.exists() else {}
            if not saved or (repo and saved.get("repo") and saved.get("repo") != repo):
                return self._json({"ok": False, "error": "No saved session to resume for this repo."}, 404)
            PAUSED_EVENT.clear()
            CANCEL_EVENT.clear()
            return self._json({
                "ok": True,
                "repo": saved.get("repo") or repo,
                "task_id": saved.get("task_id") or "resumed",
                "stage_resumed": saved.get("stage") or "IDLE",
            })

        if path == "/api/research/generate":
            topic = str(body.get("topic") or "").strip()
            if not topic:
                return self._json({"ok": False, "error": "topic is required"}, 400)
            out_dir = pathlib.Path(f"{COLD}/runs/research")
            out_dir.mkdir(parents=True, exist_ok=True)
            rid = f"research-{int(time.time())}"
            report_md = f"# Research Brief: {topic}\n\nGenerated at {datetime.datetime.utcnow().isoformat()}Z.\n"
            (out_dir / f"{rid}.md").write_text(report_md, encoding="utf-8")
            append_event("research", rid, f"Generated research brief for: {topic[:80]}")
            return self._json({"ok": True, "run_id": rid, "topic": topic, "markdown": report_md})

        if path == "/api/tts":
            return self._json({"ok": False, "fallback": "speechSynthesis", "detail": "Client speechSynthesis fallback active."}, 200)

        if path == "/api/upload/md":
            target_kind = str(body.get("target") or "inbox").strip().lower()
            filename = pathlib.Path(str(body.get("filename") or "notes.md")).name
            if not filename.endswith(".md"):
                filename += ".md"
            content = str(body.get("content") or "")
            repo = safe_repo_name(body.get("repo") or STATE.get("repo") or "my-vite-app")
            if target_kind == "repo":
                dst = pathlib.Path(ensure_hot_repo(repo)) / "docs" / filename
            elif target_kind == "runs":
                dst = pathlib.Path(f"{COLD}/runs/docs") / filename
            else:
                dst = pathlib.Path(f"{COLD}/inbox") / filename
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
            if target_kind == "inbox":
                (pathlib.Path(f"{COLD}/inbox") / "latest_plan.md").write_text(content, encoding="utf-8")
            return self._json({"ok": True, "path": str(dst), "bytes": len(content)})

        if path == "/api/repos/create":
            try:
                res = scaffold_new_repo(
                    name=body.get("name", ""),
                    template=body.get("template", "html-vanilla"),
                    private=bool(body.get("private", True)),
                    push_github=bool(body.get("push_github", False)),
                )
                return self._json(res, 201)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/repos/pull":
            try:
                res = pull_repo_from_github(
                    url=body.get("url", ""),
                    name=body.get("name", ""),
                    branch=body.get("branch", ""),
                    use_token=bool(body.get("use_token", True)),
                )
                return self._json(res, 200)
            except Exception as exc:
                append_event("gate_failed", "ink-mai-pull", f"Ink Mai pull failed: {exc}")
                return self._json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/media/analyze":
            res = analyze_multimodal_media(
                body.get("mime_type", ""),
                body.get("data_b64", ""),
                body.get("filename", "upload"),
                body.get("prompt", ""),
            )
            return self._json(res, 200 if res.get("ok") else 400)

        if path == "/api/inkmai/chat":
            try:
                msg_raw = str(body.get("message") or "").strip()
                if re.search(r"\b(hand\s*over|handover|handoff|take\s*over|takeover|gemini\s*bridge|export\s*context|apis?\s*exhausted)\b", msg_raw, re.I):
                    mod = load_brain_module()
                    target_repo = str(body.get("repo") or STATE.get("repo") or "").strip()
                    if hasattr(mod, "generate_handover_md"):
                        hres = mod.generate_handover_md(repo=target_repo, reason="inkmai_bridge", task_note=msg_raw)
                        append_event("handover", "ink-mai", f"Generated HANDOVER.md for Gemini bridge ({hres.get('bytes', 0)} B)")
                        preview = str(hres.get("markdown") or "")[:1800]
                        reply_txt = (
                            f"**HANDOVER.md ready for Gemini takeover.**\n\n"
                            f"- **Path:** `colab_agent_workspace/runs/HANDOVER.md` ({hres.get('bytes', 0)} B)\n"
                            f"- **No LLM API used** — works even when all APIs hit quota.\n\n"
                            f"```markdown\n{preview}\n```"
                        )
                        return self._json({"ok": True, "reply": reply_txt, "answer": reply_txt, "handover": {"path": hres.get("path"), "bytes": hres.get("bytes")}}, 200)
                if re.search(r"\b(push|bush|sync|save|backup|mirror|copy)\b.*\b(cold\s*drive|google\s*drive|drive)\b", msg_raw, re.I):
                    all_repos = list_all_repos()
                    target_repo = ""
                    msg_low = re.sub(r"[^a-z0-9]+", "", msg_raw.lower())
                    for rn in sorted(all_repos, key=len, reverse=True):
                        if re.sub(r"[^a-z0-9]+", "", rn.lower()) in msg_low:
                            target_repo = rn
                            break
                    target_repo = target_repo or str(body.get("repo") or STATE.get("repo") or "").strip()
                    if target_repo:
                        dres = push_repo_to_cold_drive(target_repo, quiet=False)
                        if dres.get("ok"):
                            reply_txt = (
                                f"**Pushed `{target_repo}` to Cold Google Drive.**\n\n"
                                f"- **Total files:** {dres['total_files']} ({dres['copied_files']} updated, {dres['pruned_files']} pruned)\n"
                                f"- **Cold Drive path:** `colab_agent_workspace/repos/{target_repo}`\n\n"
                                "Click **Refresh** in the File Explorer (`cold:" + target_repo + "`) to inspect the synced files."
                            )
                            return self._json({"ok": True, "reply": reply_txt, "answer": reply_txt, "drive_push": dres}, 200)
                        err_txt = f"Native Cold Drive push failed for `{target_repo}`: {dres.get('error', 'unknown error')}"
                        return self._json({"ok": True, "reply": err_txt, "answer": err_txt, "drive_push": dres}, 200)
                mod = load_brain_module()
                if not hasattr(mod, "ink_mai_supervisor_chat"):
                    return self._json({"ok": False, "error": "Ink Mai supervisor chat not available in majorana_brain.py"}, 500)
                res = mod.ink_mai_supervisor_chat(
                    message=str(body.get("message") or ""),
                    history=body.get("history") if isinstance(body.get("history"), list) else [],
                    repo=str(body.get("repo") or STATE.get("repo") or ""),
                    web_search=bool(body.get("web_search", False)),
                    steer_active=bool(body.get("steer_active", False)),
                )
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                return self._json({"ok": False, "error": f"Ink Mai chat error: {exc}"}, 500)

        if path == "/api/valley/preset":
            p = pathlib.Path(f"{COLD}/config/valley_preset.json")
            prefs = read_json(str(p)) if p.exists() else {"mode": "god", "reasoning": "medium"}
            m = str(body.get("mode") or prefs.get("mode", "god")).strip().lower()
            r = str(body.get("reasoning") or prefs.get("reasoning", "medium")).strip().lower()
            if m in ("god", "fast", "orchestrator"):
                prefs["mode"] = m
            if r in ("low", "medium", "high"):
                prefs["reasoning"] = r
            p.parent.mkdir(parents=True, exist_ok=True)
            write_json(str(p), prefs)
            append_event("injecting", "valley-preset", f"Simplified Valley preset -> mode={prefs['mode']} reasoning={prefs['reasoning']}")
            return self._json({"ok": True, **prefs})

        if path == "/api/agy/prefs":
            p = pathlib.Path(f"{COLD}/config/agy_prefs.json")
            prefs = read_json(str(p)) if p.exists() else {}
            if body.get("model"):
                prefs["model"] = str(body["model"]).strip()
            if body.get("effort"):
                prefs["effort"] = str(body["effort"]).strip().lower()
            if body.get("mode"):
                prefs["mode"] = str(body["mode"]).strip().lower()
            p.parent.mkdir(parents=True, exist_ok=True)
            write_json(str(p), prefs)
            # Also sync ~/.gemini/antigravity-cli/settings.json default model if present/writable
            try:
                agy_cfg = pathlib.Path.home() / ".gemini/antigravity-cli/settings.json"
                agy_cfg.parent.mkdir(parents=True, exist_ok=True)
                cur = json.loads(agy_cfg.read_text(encoding="utf-8")) if agy_cfg.exists() else {}
                if prefs.get("model"):
                    cur["model"] = prefs["model"]
                agy_cfg.write_text(json.dumps(cur, indent=2), encoding="utf-8")
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
            append_event("injecting", "agy-prefs", f"Updated AGY model={prefs.get('model')} effort={prefs.get('effort','auto')}")
            return self._json({"ok": True, **prefs})

        if path == "/api/gmail/config":
            prefs = read_json(GMAIL_PREFS_FILE) if os.path.exists(GMAIL_PREFS_FILE) else {}
            if "enabled" in body:
                prefs["enabled"] = bool(body["enabled"])
            if body.get("gmail_to"):
                prefs["gmail_to"] = str(body["gmail_to"]).strip()
            if body.get("gmail_user"):
                prefs["gmail_user"] = str(body["gmail_user"]).strip()
            if "valley_url" in body:
                prefs["valley_url"] = str(body.get("valley_url") or "").strip()
            if "webhook_url" in body:
                prefs["webhook_url"] = str(body.get("webhook_url") or "").strip()
            pathlib.Path(GMAIL_PREFS_FILE).parent.mkdir(parents=True, exist_ok=True)
            write_json(GMAIL_PREFS_FILE, prefs)
            if body.get("app_password"):
                sec = _read_secrets_dict()
                sec["GMAIL_APP_PASSWORD"] = str(body["app_password"]).strip().replace(" ", "")
                _write_secrets_dict(sec)
            cfg = get_gmail_config()
            cfg.pop("app_password", None)
            return self._json({"ok": True, **cfg})

        if path == "/api/gmail/test":
            subj = "[m4n Valley] Test Email — Gmail Notifications Active"
            inner = (
                '<p style="margin:0 0 10px 0;">Your <strong>m4n Agent Valley</strong> Gmail notifications are live!</p>'
                '<ul style="margin:0 0 10px 0;padding-left:20px;">'
                '<li><strong>HITL Ready:</strong> Instant alert with changed files, inspector verdict, and 0-file warning.</li>'
                '<li><strong>Merged Changelog:</strong> Clean formatted changelog sent directly in your inbox.</li>'
                '<li><strong>Shiranui Council:</strong> All 3 next-step plans with the 5-minute auto-pick countdown.</li>'
                '</ul>'
            )
            html_body = _gmail_shell("Gmail Notifications Connected", "TEST OK", "#2a5c45", inner)
            res = _send_gmail_now(subj, html_body, "m4n Agent Valley Gmail notifications are active!", force=True)
            return self._json(res, 200 if res.get("ok") else 400)

        if path == "/api/repos/delete":
            repo = (body.get("repo") or body.get("name") or "").strip()
            if not repo:
                return self._json({"ok": False, "error": "repo is required"}, 400)
            try:
                res = delete_repo_completely(repo)
                return self._json(res, 200)
            except Exception as exc:
                set_op_progress("delete-repo", f"Delete failed: {exc}", 0, "error", str(exc), active=False)
                return self._json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/files/delete":
            repo = (body.get("repo") or "").strip()
            root_kind = str(body.get("root") or "hot").strip().lower()
            rel = (body.get("path") or "").strip()
            if not rel:
                return self._json({"ok": False, "error": "path is required"}, 400)
            try:
                res = delete_explorer_item(root_kind, repo, rel)
                return self._json(res, 200)
            except Exception as exc:
                set_op_progress("delete-file", f"Delete failed: {exc}", 0, "error", str(exc), active=False)
                return self._json({"ok": False, "error": str(exc)}, 403)

        if path == "/api/repos/push-drive":
            repo = (body.get("repo") or STATE.get("repo") or "").strip()
            if not repo:
                return self._json({"ok": False, "error": "repo is required"}, 400)
            try:
                res = push_repo_to_cold_drive(repo, quiet=False)
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                set_op_progress("drive-push", f"Drive push failed: {exc}", 0, "error", str(exc), active=False)
                return self._json({"ok": False, "error": str(exc)}, 400)

        if path == "/api/repos/push":
            repo = body.get("repo", "")
            if not repo:
                return self._json({"ok": False, "error": "repo is required"}, 400)
            set_op_progress("github-push", f"Pushing {repo} to GitHub...", 35, "syncing", "Syncing commits to GitHub", active=True)
            res = push_repo_to_github(repo, private=bool(body.get("private", True)), create_if_missing=True)
            set_op_progress("github-push", f"Pushed {repo}" if res.get("ok") else f"Push failed", 100 if res.get("ok") else 0, "done" if res.get("ok") else "error", res.get("url", ""), active=False)
            if res.get("ok"):
                append_event("merged", "github-push", f"Ink Mai pushed {repo} to GitHub ({res.get('url', '')})")
            return self._json(res, 200 if res.get("ok") else 400)

        if path == "/api/files/write":
            repo = body.get("repo", "")
            root_kind = str(body.get("root") or "hot").strip().lower()
            rel = body.get("path", "")
            if not repo or not rel:
                return self._json({"ok": False, "error": "repo and path are required"}, 400)
            if root_kind not in ("hot", "cold", "workspace"):
                return self._json({"ok": False, "error": "Writes only allowed in hot or cold repo roots"}, 403)
            try:
                fp = safe_explorer_file(root_kind, repo, rel)
                fp.parent.mkdir(parents=True, exist_ok=True)
                content = body.get("content", "")
                fp.write_text(content, encoding="utf-8")
                return self._json({"ok": True, "repo": repo, "path": rel, "bytes": len(content)})
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 403)

        if path == "/api/tasks/dismiss":
            CANCEL_EVENT.set()
            while not TASK_Q.empty():
                try:
                    TASK_Q.get_nowait()
                    TASK_Q.task_done()
                except Exception:
                    break
            for fp in glob.glob(f"{COLD}/runs/state/*.json"):
                try:
                    d = read_json(fp)
                    if d.get("stage") == "AWAIT_APPROVAL":
                        d.update({"stage": "REJECTED", "status": "dismissed"})
                        pathlib.Path(fp).write_text(json.dumps(d, indent=2), encoding="utf-8")
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
            STATE.update({"task_id": None, "repo": None, "model": None})
            append_event("rejected", "dismiss", "Dismissed queued/pending requests & killed active CLI")
            return self._json({"ok": True, "dismissed": True})

        if path == "/api/tasks":
            if not body.get("repo") or not body.get("task_id"):
                return self._json({"ok": False, "error": "repo and task_id are required"}, 400)
            gear = _parse_arch_gear(body.get("arch_gear", 1))
            TASK_Q.put({
                "repo": body["repo"],
                "model": body.get("model", "majorana-1"),
                "task_id": body["task_id"],
                "prompt": body.get("prompt", ""),
                "spec_dir": body.get("spec_dir", ""),
                "standards": body.get("standards", []),
                "arch_gear": gear,
            })
            return self._json({"ok": True, "queued": TASK_Q.qsize()}, 202)

        if path == "/api/hitl":
            if not body.get("task_id") or not body.get("decision"):
                return self._json({"ok": False, "error": "task_id and decision are required"}, 400)
            tid = body["task_id"]
            dec = (body["decision"] or "").lower().strip()
            st_path = pathlib.Path(f"{COLD}/runs/state/{tid}.json")
            st = read_json(str(st_path)) if st_path.exists() else {}
            if dec in ("approve", "approved", "merge") and st.get("stage") in ("MERGED", "MERGING"):
                return self._json({"ok": True, "approval": dec, "already_merged": True}, 200)
            repo_name = st.get("repo", "my-vite-app")
            if dec in ("approve", "approved", "merge"):
                st["stage"] = "MERGING"
                st_path.parent.mkdir(parents=True, exist_ok=True)
                st_path.write_text(json.dumps(st, indent=2), encoding="utf-8")
                set_op_progress("hitl-merge", f"Ink Mai merging {repo_name}...", 20, "merging", f"Committing {tid}", active=True)
                append_event("merging", tid, f"Ink Mai: Approval received for {tid} — committing & pushing to Drive + GitHub...")
            def _run_hitl_now():
                touch_activity()
                try:
                    cur = read_json(str(st_path)) if st_path.exists() else {"task_id": tid, "repo": repo_name}
                    if dec in ("approve", "approved", "merge"):
                        wt = pathlib.Path(ensure_hot_repo(repo_name))
                        pushed_drive, pushed_gh, gh_url = False, False, ""
                        if (wt / ".git").exists():
                            subprocess.run(["git", "config", "user.name", "m4n Agent Valley"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                            subprocess.run(["git", "config", "user.email", "agent@m4n.local"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                            append_repo_changelog(wt, cur)
                            c_prompt = re.sub(r"\s+", " ", str(cur.get("prompt") or "")).strip()[:64]
                            c_msg = f"m4n Majorana: {tid} — {c_prompt}" if c_prompt else f"m4n Majorana: {tid}"
                            st_out = subprocess.run(["git", "status", "--porcelain"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=20, check=False)
                            changed_lines = [ln[3:].strip() for ln in (st_out.stdout or "").splitlines() if len(ln) > 3]
                            if changed_lines:
                                if all(p.lower().endswith(".md") or "changelog" in p.lower() for p in changed_lines):
                                    c_msg += " [skip ci]"
                                subprocess.run(["git", "add", "-A"], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                                subprocess.run(["git", "commit", "-m", c_msg], cwd=str(wt), env=_GIT_ENV, timeout=25, check=False)
                            if os.path.exists(SYNC_SCRIPT):
                                set_op_progress("hitl-merge", f"Syncing {repo_name} to Cold Drive...", 55, "syncing", "sync_repo.sh push", active=True)
                                pr = subprocess.run(["bash", SYNC_SCRIPT, repo_name, "push"], env=_GIT_ENV, timeout=45, check=False)
                                pushed_drive = (pr.returncode == 0)
                            if get_github_token():
                                rem = subprocess.run(["git", "remote", "get-url", "origin"], cwd=str(wt), env=_GIT_ENV, capture_output=True, text=True, timeout=20)
                                if rem.returncode == 0 and "github.com" in rem.stdout:
                                    set_op_progress("hitl-merge", f"Pushing {repo_name} to GitHub...", 80, "syncing", "git push origin", active=True)
                                    gh_r = push_repo_to_github(repo_name, create_if_missing=False)
                                    pushed_gh = bool(gh_r.get("ok"))
                                    gh_url = gh_r.get("url", "")
                        cur.update({
                            "stage": "MERGED", "status": "merged",
                            "pushed": pushed_drive, "pushed_github": pushed_gh,
                            "github_url": gh_url, "merged_at": datetime.datetime.utcnow().isoformat(),
                        })
                        st_path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
                        notes = ([ "Drive" ] if pushed_drive else []) + ([ "GitHub" ] if pushed_gh else [])
                        suffix = f" (pushed to {' + '.join(notes)})" if notes else ""
                        set_op_progress("hitl-merge", f"Merged {repo_name}{suffix}", 100, "done", gh_url or repo_name, active=False)
                        append_event("merged", tid, f"Ink Mai: Approved & merged {tid}{suffix}")
                        append_event("output_saved", tid, f"Saved outputs for {repo_name}", payload={
                            "repo": repo_name,
                            "hot_path": f"{HOT}/repos/{repo_name}",
                            "cold_path": f"{COLD}/repos/{repo_name}",
                            "files_written": cur.get("files_written", [])[:25],
                            "stage": "merged",
                        })
                        notify_gmail_merged(cur, repo_name, suffix=suffix, gh_url=gh_url)
                        trigger_shiranui_brainstorm(repo_name, last_task_id=tid, last_prompt=cur.get("prompt", ""), files_written=cur.get("files_written", []))
                    else:
                        cur.update({"stage": "REJECTED", "status": "rejected"})
                        st_path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
                        append_event("rejected", tid, f"Ink Mai: Rejected {tid}")
                        if not (cur.get("files_written") or []):
                            record_zero_write_evolve_lesson(repo_name, tid)
                except Exception as exc:
                    set_op_progress("hitl-merge", f"Merge error: {exc}", 0, "error", str(exc), active=False)
                    append_event("blocked", tid, f"Ink Mai HITL error: {exc}")
            threading.Thread(target=_run_hitl_now, daemon=True).start()
            return self._json({"ok": True, "approval": dec}, 202)

        if path == "/api/model/switch":
            model = (body.get("model") or "").strip()
            if not model:
                return self._json({"ok": False, "error": "model is required"}, 400)
            prov = _detect_provider(model)
            prev_cfg = read_json(f"{COLD}/config/active_model.json")
            prev_cfg.update({"provider": prov, "model": model})
            write_json(f"{COLD}/config/active_model.json", prev_cfg)
            if prov != "local-l4":
                has_key = _provider_key_present(prov)
                if has_key:
                    append_event("injecting", "model-switch", f"Brain switched to {prov.upper()}: {model}")
                    return self._json({"ok": True, "switching_to": model, "provider": prov, "secret_loaded": True}, 200)
                else:
                    msg = f"Selected {prov.upper()} ({model}), but API key secret is not set — will auto-fallback to an available brain"
                    append_event("warn", "model-switch", msg)
                    return self._json({"ok": True, "switching_to": model, "provider": prov, "secret_loaded": False, "warning": msg}, 200)
            def _swap():
                STATE["switching_model"] = True
                if os.path.exists(SERVE_SCRIPT):
                    subprocess.run(["bash", SERVE_SCRIPT, model], timeout=120, check=False)
                STATE["switching_model"] = False
            threading.Thread(target=_swap, daemon=True).start()
            append_event("injecting", "model-switch", f"Brain switching to local L4 model: {model}")
            return self._json({"ok": True, "switching_to": model, "provider": "local-l4", "secret_loaded": True}, 202)

        if path == "/api/model/roles":
            cfg_path = f"{COLD}/config/active_model.json"
            cfg = read_json(cfg_path)
            if "smart_role_routing" in body:
                cfg["smart_role_routing"] = bool(body["smart_role_routing"])
            if isinstance(body.get("role_models"), dict):
                cfg["role_models"] = {str(k).lower(): str(v).strip() for k, v in body["role_models"].items() if str(v).strip()}
            write_json(cfg_path, cfg)
            append_event("injecting", "model-roles", f"Updated per-role routing: smart={cfg.get('smart_role_routing', True)}, overrides={list((cfg.get('role_models') or {}).keys())}")
            return self._json({"ok": True, "smart_role_routing": cfg.get("smart_role_routing", True), "role_models": cfg.get("role_models", {})}, 200)

        if path == "/api/agent-os/apply-profile":
            repo, prof = body["repo"], body["profile"]
            dst = os.path.join(ensure_hot_repo(repo), "agent-os", "standards")
            os.makedirs(dst, exist_ok=True)
            src = os.path.join(PROFILES_DIR, prof)
            if os.path.isdir(src):
                for fp in glob.glob(f"{src}/*"):
                    shutil.copy2(fp, dst)
            try:
                load_brain_module().rebuild_standards_index(pathlib.Path(ensure_hot_repo(repo)))
            except Exception as _v_exc:
                _VLOG.debug('suppressed %s', _v_exc)
            append_event("injecting", "agent-os", f"Shiranui applied profile {prof} and rebuilt standards/index.yml", payload={"agent_os_updated": True, "repo": repo})
            return self._json({"ok": True})

        if path == "/api/agent-os/discover":
            repo = body["repo"]
            try:
                mod = load_brain_module()
                wt = pathlib.Path(ensure_hot_repo(repo))
                _, snap = mod.build_repo_snapshot(wt)
                mod.ensure_agent_os_product(wt, repo, "discover", snap, f"Discover mission, tech stack, and standards for {repo}")
            except Exception as exc:
                print(f"[AGENT-OS] discover note: {exc}", flush=True)
            return self._json({"ok": True, "state": get_agent_os_state(repo)})

        if path == "/api/agent-os/shape":
            repo, idea = body["repo"], body["idea"]
            standards = body.get("standards", [])
            try:
                mod = load_brain_module()
                res = mod.shape_spec_with_shiranui(repo, idea, standards=standards, task_id="shape-spec")
                return self._json(res)
            except Exception as exc:
                slug = datetime.datetime.utcnow().strftime("%Y-%m-%d-") + "".join(c if c.isalnum() else "-" for c in idea.lower())[:28].strip("-")
                sp_dir = os.path.join(ensure_hot_repo(repo), "agent-os", "specs", slug)
                os.makedirs(sp_dir, exist_ok=True)
                plan = f"# Plan: {slug}\n\n## Goal\n{idea}\n\n## Standards\n" + "\n".join(f"- {s}" for s in standards) + "\n"
                open(os.path.join(sp_dir, "shape.md"), "w", encoding="utf-8").write(idea + "\n")
                open(os.path.join(sp_dir, "plan.md"), "w", encoding="utf-8").write(plan)
                append_event("injecting", "shape-spec", f"Shiranui saved fallback spec {slug} ({exc})", payload={"agent_os_updated": True, "spec_dir": slug, "repo": repo})
                return self._json({"ok": True, "spec_dir": slug, "shape": idea, "plan": plan})

        if path == "/api/agent-os/save":
            repo, sec = body["repo"], body["section"]
            os_dir = os.path.join(ensure_hot_repo(repo), "agent-os")
            if sec == "standards":
                os.makedirs(f"{os_dir}/standards", exist_ok=True)
                open(f"{os_dir}/standards/index.yml", "w", encoding="utf-8").write(body.get("index_yml", ""))
            elif sec == "product":
                os.makedirs(f"{os_dir}/product", exist_ok=True)
                open(f"{os_dir}/product/mission.md", "w", encoding="utf-8").write(body.get("mission_md", ""))
                open(f"{os_dir}/product/tech-stack.md", "w", encoding="utf-8").write(body.get("stack_md", ""))
            elif sec == "spec" and body.get("spec_dir"):
                sp = f"{os_dir}/specs/{body['spec_dir']}"
                os.makedirs(sp, exist_ok=True)
                open(f"{sp}/plan.md", "w", encoding="utf-8").write(body.get("plan_md", ""))
            append_event("injecting", "agent-os", f"Shiranui saved Agent OS {sec}", payload={"agent_os_updated": True, "repo": repo})
            return self._json({"ok": True})

        if path == "/api/brainstorm":
            repo_b = body.get("repo") or "my-vite-app"
            trigger_shiranui_brainstorm(repo_b, last_task_id=body.get("task_id", "manual"), last_prompt=body.get("prompt", ""))
            return self._json({"ok": True, "status": "brainstorming"}, 202)

        if path == "/api/brainstorm/choose":
            action = str(body.get("action") or "choose").strip().lower()
            if action == "dismiss":
                with _BS_FILE_LOCK:
                    if os.path.exists(BRAINSTORM_FILE):
                        d = read_json(BRAINSTORM_FILE)
                        d["status"] = "dismissed"
                        pathlib.Path(BRAINSTORM_FILE).write_text(json.dumps(d, indent=2), encoding="utf-8")
                return self._json({"ok": True, "status": "dismissed"})
            res = dispatch_brainstorm_plan(body.get("plan_id") or "mai_shiranui", auto_triggered=False)
            return self._json(res, 200 if res.get("ok") else 400)

        if path == "/api/evolve":
            try:
                res = run_agy_skill_reflection(repo_hint=str(body.get("repo") or STATE.get("repo") or ""))
                return self._json(res, 200)
            except Exception as exc:
                set_op_progress("evolve", f"Reflection error: {exc}", 0, "error", str(exc), active=False)
                return self._json({"ok": False, "message": str(exc)}, 500)

        if path == "/api/evolve/apply":
            try:
                res = apply_agy_skill_proposal(body.get("id", ""))
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                set_op_progress("evolve-apply", f"Apply error: {exc}", 0, "error", str(exc), active=False)
                return self._json({"ok": False, "message": str(exc)}, 500)

        if path == "/api/autosim/start":
            try:
                as_mod = load_autosim_module()
                name = str(body.get("name") or "").strip()
                dataset_id = str(body.get("dataset_id") or "thermal_decay").strip()
                csv_path = str(body.get("csv_path") or "").strip() or None
                if csv_path:
                    resolved = pathlib.Path(csv_path).resolve()
                    cold_root = pathlib.Path(COLD).resolve()
                    hot_root = pathlib.Path(HOT).resolve()
                    if not (resolved.is_relative_to(cold_root) or resolved.is_relative_to(hot_root)):
                        return self._json({"ok": False, "error": "csv_path outside COLD/HOT sandbox"}, 400)
                spec_text = str(body.get("spec_text") or "").strip()
                res = as_mod.create_run(name=name, dataset_id=dataset_id, csv_path=csv_path, cold_dir=COLD)
                if res.get("ok"):
                    r = res["run"]
                    if spec_text:
                        sd = pathlib.Path(COLD) / "runs" / "autosim" / "specs"
                        sd.mkdir(parents=True, exist_ok=True)
                        (sd / f"{r['id']}.md").write_text(spec_text, encoding="utf-8")
                    append_event("autosim", r["id"], f"Started AutoSim run: {r['name']} (baseline RMSE={r['baseline_rmse']})")
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/autosim/step":
            run_id = str(body.get("run_id") or "").strip()
            parent_id = str(body.get("parent_id") or "").strip() or None
            steer_note = str(body.get("steer_note") or "").strip()
            if not run_id:
                return self._json({"ok": False, "error": "run_id required"}, 400)
            try:
                set_op_progress("autosim", f"Mutating {run_id}", 30, "working", "Calling Valley Brain builder lane")
                as_mod = load_autosim_module()
                res = as_mod.run_autosim_step(run_id, parent_id=parent_id, steer_note=steer_note, cold_dir=COLD)
                ev = res.get("eval", {})
                status_msg = (
                    f"Iter #{res.get('iteration')} val RMSE={ev.get('val_rmse')} skill={ev.get('skill_score')}"
                    if ev.get("ok")
                    else f"Iter #{res.get('iteration')} failed: {ev.get('error')}"
                )
                append_event("autosim", run_id, status_msg, payload={"program_id": res.get("program_id"), "equation": res.get("equation")})
                set_op_progress("autosim", status_msg, 100, "done", status_msg, active=False)
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                set_op_progress("autosim", f"AutoSim error: {exc}", 0, "error", str(exc), active=False)
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/autosim/branch":
            run_id = str(body.get("run_id") or "").strip()
            parent_id = str(body.get("parent_id") or "").strip() or None
            code = str(body.get("code") or "")
            hypothesis = str(body.get("hypothesis") or "Manual branch candidate").strip()
            equation = str(body.get("equation") or "").strip()
            if not run_id or not code.strip():
                return self._json({"ok": False, "error": "run_id and code required"}, 400)
            try:
                as_mod = load_autosim_module()
                res = as_mod.add_program_record(
                    run_id=run_id,
                    parent_id=parent_id,
                    hypothesis=hypothesis,
                    equation=equation,
                    code=code,
                    source="human_branch",
                    cold_dir=COLD,
                )
                append_event("autosim", run_id, f"Branched iter #{res.get('iteration')} (RMSE={res.get('eval', {}).get('val_rmse')})")
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/autosim/auto":
            run_id = str(body.get("run_id") or "").strip()
            if not run_id:
                return self._json({"ok": False, "error": "run_id required"}, 400)
            try:
                max_iters = int(body.get("max_iters") or 5)
                patience = int(body.get("patience") or 3)
                target_skill = float(body.get("target_skill") if body.get("target_skill") is not None else 0.99)
                min_delta = float(body.get("min_delta") if body.get("min_delta") is not None else 1e-4)
                parent_id = str(body.get("parent_id") or "").strip() or None
                steer_note = str(body.get("steer_note") or "").strip()
                as_mod = load_autosim_module()
                brain_mod = load_brain_module()

                def _llm_call(msgs):
                    return brain_mod.call_majorana(msgs, max_tokens=1600, temperature=0.35, force_json=True, role="builder")

                def _on_step(rec):
                    msg = (
                        f"Auto iter #{rec.get('iteration')} RMSE={rec.get('val_rmse')} skill={rec.get('skill_score')} improved={rec.get('improved')}"
                        if rec.get("ok")
                        else f"Auto iter #{rec.get('iteration')} failed: {rec.get('error')}"
                    )
                    pct = min(95, int(100 * rec.get("step", 1) / max(1, max_iters)))
                    set_op_progress("autosim-auto", msg, pct, "working", msg)
                    append_event("autosim", run_id, msg, payload=rec)

                set_op_progress("autosim-auto", f"Starting Research Mode ({run_id})", 5, "working", f"max_iters={max_iters}, patience={patience}")
                res = as_mod.run_autosim_auto(
                    run_id=run_id,
                    max_iters=max_iters,
                    patience=patience,
                    min_delta=min_delta,
                    target_skill=target_skill,
                    parent_id=parent_id,
                    steer_note=steer_note,
                    cold_dir=COLD,
                    llm_fn=_llm_call,
                    on_step=_on_step,
                )
                done_msg = f"Research done ({res.get('stopped_reason')}): {res.get('steps_run')} steps, best RMSE={res.get('best_val_rmse')}"
                append_event("autosim", run_id, done_msg, payload={"report_path": res.get("report_path")})
                set_op_progress("autosim-auto", done_msg, 100, "done", done_msg, active=False)
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:
                set_op_progress("autosim-auto", f"AutoSim error: {exc}", 0, "error", str(exc), active=False)
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/majorana/wake":
            def _probe_local(url: str) -> bool:
                try:
                    with urllib.request.urlopen(url, timeout=2) as resp:
                        return 200 <= resp.status < 300
                except Exception:
                    return False

            def _send_wake(payload: dict):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            try:
                for probe_url, base_ep in (
                    ("http://127.0.0.1:11434/api/tags", "http://127.0.0.1:11434"),
                    ("http://127.0.0.1:8000/v1/models", "http://127.0.0.1:8000"),
                ):
                    if _probe_local(probe_url):
                        return _send_wake({"ok": True, "status": "already_awake", "endpoint": base_ep})

                if shutil.which("ollama"):
                    subprocess.Popen(
                        ["ollama", "serve"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    for _ in range(16):
                        if _probe_local("http://127.0.0.1:11434/api/tags"):
                            return _send_wake({
                                "ok": True,
                                "status": "woke_ollama",
                                "endpoint": "http://127.0.0.1:11434",
                            })
                        time.sleep(0.5)

                return _send_wake({
                    "ok": False,
                    "status": "not_running",
                    "detail": "No local Ollama/vLLM daemon detected on 11434 or 8000.",
                })
            except Exception as exc:
                return _send_wake({
                    "ok": False,
                    "status": "not_running",
                    "detail": f"Wake check failed safely: {exc}",
                })

        if path == "/api/handover":
            try:
                mod = load_brain_module()
                if not hasattr(mod, "generate_handover_md"):
                    return self._json({"ok": False, "error": "generate_handover_md not available in majorana_brain.py"}, 500)
                hres = mod.generate_handover_md(
                    repo=str(body.get("repo") or STATE.get("repo") or "").strip(),
                    reason=str(body.get("reason") or "manual_api").strip(),
                    task_note=str(body.get("task_note") or "").strip(),
                )
                append_event("handover", "valley-bridge", f"Generated HANDOVER.md ({hres.get('bytes', 0)} B)")
                return self._json(hres, 200)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/terminal/exec":
            try:
                res = run_terminal_command(
                    cmd_raw=str(body.get("cmd") or ""),
                    scope=str(body.get("scope") or "hot"),
                    repo=str(body.get("repo") or "").strip(),
                )
                return self._json(res, 200)
            except Exception as exc:
                return self._json({"ok": False, "error": str(exc)}, 500)

        if path == "/api/apps/start":
            return self._json(_start_repo_app(str(body.get("repo") or ""), str(body.get("cmd") or "")))

        if path == "/api/apps/stop":
            return self._json(_stop_repo_app(str(body.get("repo") or "")))

        if path == "/api/autosim/send-report":
            raw_run_id = str(body.get("run_id") or "").strip()
            safe_run_id = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_run_id).strip("._") or "latest"
            repo = safe_repo_name(str(body.get("repo") or "my-vite-app"))
            report_md = str(body.get("report_md") or "").strip()
            if not report_md:
                return self._json({"ok": False, "error": "report_md required"}, 400)
            dest = pathlib.Path(COLD) / "repos" / repo / "research"
            dest.mkdir(parents=True, exist_ok=True)
            out_file = dest / f"autosim_{safe_run_id}.md"
            out_file.write_text(report_md, encoding="utf-8")
            append_event("autosim", safe_run_id, f"Saved AutoSim REPORT.md to {out_file}")
            return self._json({"ok": True, "path": str(out_file)})

        self._json({"error": "not found"}, 404)




# =====================================================================
# PHASE 2 & 3: UNIVERSAL GITHUB APP RUNNER + AUTOSIM WORKSPACE INPUTS
# =====================================================================
import socket as _socket
import urllib.request as _ureq
import urllib.error as _uerr

_RUNNING_APPS: dict = {}
_APPS_LOCK = threading.Lock()


def _pick_free_port(start: int = 8801, end: int = 8899) -> int:
    for p in range(start, end + 1):
        with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise RuntimeError("No free app port available in 8801-8899")


def _list_repo_apps() -> list:
    out = []
    seen = set()
    for root_label, root_dir in [("hot", pathlib.Path(HOT) / "repos"), ("cold", pathlib.Path(COLD) / "repos")]:
        if not root_dir.exists():
            continue
        for entry in sorted(root_dir.iterdir()):
            if not entry.is_dir() or entry.name.endswith(".git") or entry.name in seen:
                continue
            manifest_path = entry / "valley.app.json"
            meta = None
            if manifest_path.exists():
                try:
                    meta = json.loads(manifest_path.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    meta = None
            elif (entry / "package.json").exists():
                meta = {"name": entry.name, "mode": "web_ui", "start": "npm run dev -- --host 127.0.0.1 --port {PORT}", "auto_detected": True}
            elif (entry / "app.py").exists():
                meta = {"name": entry.name, "mode": "web_ui", "start": "python3 app.py", "auto_detected": True}
            if meta:
                seen.add(entry.name)
                with _APPS_LOCK:
                    info = _RUNNING_APPS.get(entry.name)
                running = False
                port = None
                pid = None
                if info and info.get("proc") and info["proc"].poll() is None:
                    running = True
                    port = info.get("port")
                    pid = info["proc"].pid
                out.append({
                    "repo": entry.name,
                    "root": root_label,
                    "name": meta.get("name") or entry.name,
                    "mode": meta.get("mode") or "web_ui",
                    "start": meta.get("start") or "",
                    "install": meta.get("install") or "",
                    "has_manifest": manifest_path.exists(),
                    "running": running,
                    "port": port,
                    "pid": pid,
                    "proxy_url": f"/apps/{entry.name}/" if running else None,
                })
    return out


def _start_repo_app(repo_name: str, custom_cmd: str = "") -> dict:
    clean = safe_repo_name(repo_name)
    if not clean:
        return {"ok": False, "error": "Invalid repo name"}
    app_dir = pathlib.Path(HOT) / "repos" / clean
    if not app_dir.exists():
        app_dir = pathlib.Path(COLD) / "repos" / clean
    if not app_dir.exists():
        return {"ok": False, "error": f"Repo not found: {clean}"}

    with _APPS_LOCK:
        existing = _RUNNING_APPS.get(clean)
        if existing and existing.get("proc") and existing["proc"].poll() is None:
            return {"ok": True, "already_running": True, "repo": clean, "port": existing["port"], "pid": existing["proc"].pid, "proxy_url": f"/apps/{clean}/"}

    manifest = {}
    mp = app_dir / "valley.app.json"
    if mp.exists():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            manifest = {}

    cmd_tpl = (custom_cmd or manifest.get("start") or "").strip()
    if not cmd_tpl:
        if (app_dir / "package.json").exists():
            cmd_tpl = "npm run dev -- --host 127.0.0.1 --port {PORT}"
        elif (app_dir / "app.py").exists():
            cmd_tpl = "python3 app.py"
        else:
            return {"ok": False, "error": "No valley.app.json start command found"}

    port = int(manifest.get("port") or _pick_free_port())
    cmd = cmd_tpl.replace("{PORT}", str(port))
    log_dir = pathlib.Path(COLD) / "runs" / "apps"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{clean}.log"
    env = os.environ.copy()
    env["PORT"] = str(port)
    env["GRADIO_SERVER_PORT"] = str(port)
    env["GRADIO_SERVER_NAME"] = "127.0.0.1"
    with open(log_path, "ab") as lf:
        proc = subprocess.Popen(cmd, shell=True, cwd=str(app_dir), env=env, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    with _APPS_LOCK:
        _RUNNING_APPS[clean] = {"proc": proc, "port": port, "log": str(log_path), "cmd": cmd}
    append_event("apps", clean, f"Started app {clean} on port {port} (PID {proc.pid})")
    return {"ok": True, "repo": clean, "port": port, "pid": proc.pid, "proxy_url": f"/apps/{clean}/", "log": str(log_path)}


def _stop_repo_app(repo_name: str) -> dict:
    clean = safe_repo_name(repo_name)
    with _APPS_LOCK:
        info = _RUNNING_APPS.pop(clean, None)
    if not info or not info.get("proc"):
        return {"ok": True, "repo": clean, "status": "not_running"}
    try:
        info["proc"].terminate()
    except Exception:
        pass
    append_event("apps", clean, f"Stopped app {clean}")
    return {"ok": True, "repo": clean, "status": "stopped"}


def _list_autosim_workspace_inputs() -> dict:
    csvs, specs = [], []
    scan_roots = [pathlib.Path(COLD) / "inbox", pathlib.Path(COLD) / "repos", pathlib.Path(HOT) / "repos"]
    seen = set()
    for sr in scan_roots:
        if not sr.exists():
            continue
        for p in sr.rglob("*"):
            if not p.is_file() or "node_modules" in p.parts or ".git" in p.parts:
                continue
            sp = str(p)
            if sp in seen:
                continue
            suf = p.suffix.lower()
            if suf == ".csv" and len(csvs) < 60:
                seen.add(sp)
                csvs.append({"name": p.name, "path": sp, "size": p.stat().st_size})
            elif suf == ".md" and len(specs) < 60:
                seen.add(sp)
                specs.append({"name": p.name, "path": sp, "size": p.stat().st_size})
    return {"ok": True, "csvs": csvs, "specs": specs}


def _proxy_app_request(handler, method: str, full_path: str):
    # Path format: /apps/<repo>/<rest>
    parts = full_path[len("/apps/"):].split("/", 1)
    repo = safe_repo_name(parts[0])
    rest = parts[1].lstrip("/") if len(parts) > 1 else ""
    with _APPS_LOCK:
        info = _RUNNING_APPS.get(repo)
    if not info or not info.get("proc") or info["proc"].poll() is not None:
        return handler._json({"ok": False, "error": f"App '{repo}' is not running"}, 502)
    target = f"http://127.0.0.1:{info['port']}/{rest}"
    body_bytes = None
    if method == "POST":
        length = int(handler.headers.get("Content-Length") or "0")
        body_bytes = handler.rfile.read(length) if length > 0 else b""
    req = _ureq.Request(target, data=body_bytes, method=method)
    ct = handler.headers.get("Content-Type")
    if ct:
        req.add_header("Content-Type", ct)
    try:
        with _ureq.urlopen(req, timeout=20) as resp:
            data = resp.read()
            handler.send_response(resp.status)
            handler.send_header("Content-Type", resp.headers.get("Content-Type", "application/octet-stream"))
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
    except _uerr.HTTPError as he:
        data = he.read()
        handler.send_response(he.code)
        handler.send_header("Content-Type", he.headers.get("Content-Type", "text/plain"))
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)
    except Exception as exc:
        handler._json({"ok": False, "error": f"Proxy error: {exc}"}, 502)


_TERM_BLOCKED_RE = re.compile(
    r"(\brm\s+-[a-z]*r[a-z]*f?\s+/(\s|$)|\bmkfs\b|\bshutdown\b|\breboot\b|\bpoweroff\b|\b:\(\)\s*\{|\bdd\s+if=|\bchmod\s+-R\s+777\s+/)"
)

_VALLEY_CHEAT_SHEET = """m4n Valley Terminal Cheat Sheet
  valley status                      Show active task, repo & progress
  valley agents | valley skills      Show 6 agent roles, lanes & active skills
  valley cooldowns                   Show API provider health & cooldown timers
  valley handover [note]             Generate COLD/runs/HANDOVER.md (zero API)
  valley research                    List AutoSim research runs
  valley research <dataset> [N]      Start run (thermal_decay|damped_pendulum|logistic_growth) & Auto-N
  valley evolve                      Show latest evolve.py proposals / hint
  valley os <repo> <idea>            Shape Agent OS spec plan with Shiranui
  valley build <repo> <prompt>       Queue a Baiken build task
  clear                              Clear terminal screen
  (Any safe shell cmd runs inside HOT/COLD sandbox, e.g. ls, pwd, git status, pytest)"""


def run_terminal_command(cmd_raw: str, scope: str = "hot", repo: str = "") -> dict:
    cmd = (cmd_raw or "").strip()
    if not cmd:
        return {"ok": True, "cmd": "", "stdout": "", "stderr": "", "exit_code": 0}
    if cmd.lower() in ("help", "valley help", "valley", "valley ?"):
        return {"ok": True, "cmd": cmd, "stdout": _VALLEY_CHEAT_SHEET, "stderr": "", "exit_code": 0}

    if cmd.lower().startswith("valley "):
        parts = cmd.split(None, 3)
        sub = parts[1].lower() if len(parts) > 1 else "help"
        try:
            if sub in ("agents", "skills"):
                mod = load_brain_module()
                audit = mod.get_role_skills_audit()
                lines = [f"Role Matrix ({audit.get('total_skills', 0)} skills loaded):"]
                for rk, info in (audit.get("roles") or {}).items():
                    core = ", ".join(info.get("core_skills") or [])
                    ctx = ", ".join(info.get("contextual_skills") or [])
                    lines.append(f"  {info.get('agent', rk):16s} [{rk:9s}] lane={info.get('provider_lane')} | core=[{core}] | ctx=[{ctx}]")
                return {"ok": True, "cmd": cmd, "stdout": "\n".join(lines), "stderr": "", "exit_code": 0}

            if sub == "cooldowns":
                mod = load_brain_module()
                cd = mod.get_cooldown_status()
                lines = [
                    f"Configured: {', '.join(cd.get('configured_providers') or []) or 'none'}",
                    f"Missing keys: {', '.join(cd.get('missing_key_providers') or []) or 'none'}",
                    f"Last failover: {cd.get('last_active_failover') or 'none'}",
                ]
                for p, v in (cd.get("provider_cooldowns") or {}).items():
                    lines.append(f"  PROVIDER CD {p}: {v['remaining_sec']}s ({v['reason']})")
                for pm, v in (cd.get("model_cooldowns") or {}).items():
                    lines.append(f"  MODEL CD {pm}: {v['remaining_sec']}s ({v['reason']})")
                return {"ok": True, "cmd": cmd, "stdout": "\n".join(lines), "stderr": "", "exit_code": 0}

            if sub == "status":
                st = {
                    "task_id": STATE.get("task_id"),
                    "repo": STATE.get("repo"),
                    "model": STATE.get("model"),
                    "queue_size": TASK_Q.qsize(),
                    "op_progress": OP_PROGRESS,
                }
                return {"ok": True, "cmd": cmd, "stdout": json.dumps(st, indent=2), "stderr": "", "exit_code": 0}

            if sub == "handover":
                note = cmd[len("valley handover"):].strip()
                mod = load_brain_module()
                hres = mod.generate_handover_md(repo=repo or str(STATE.get("repo") or ""), reason="terminal_cli", task_note=note)
                return {"ok": True, "cmd": cmd, "stdout": f"HANDOVER.md saved ({hres.get('bytes', 0)} B) -> {hres.get('path')}\n\n{hres.get('markdown', '')[:1200]}", "stderr": "", "exit_code": 0}

            if sub == "research":
                as_mod = load_autosim_module()
                if len(parts) < 3:
                    runs = as_mod.list_runs(cold_dir=COLD)
                    if not runs:
                        return {"ok": True, "cmd": cmd, "stdout": "No AutoSim runs yet. Try: valley research thermal_decay 3", "stderr": "", "exit_code": 0}
                    lines = ["AutoSim Runs:"] + [
                        f"  {r['id']} | {r['dataset_id']:15s} | best_rmse={r['best_val_rmse']} | skill={r['skill_score']} | progs={r['program_count']}"
                        for r in runs[:12]
                    ]
                    return {"ok": True, "cmd": cmd, "stdout": "\n".join(lines), "stderr": "", "exit_code": 0}
                ds = parts[2].strip()
                n_iters = max(1, min(10, int(parts[3]))) if len(parts) > 3 and parts[3].strip().isdigit() else 3
                cr = as_mod.create_run(name=f"CLI {ds}", dataset_id=ds, cold_dir=COLD)
                if not cr.get("ok"):
                    return {"ok": False, "cmd": cmd, "stdout": "", "stderr": str(cr.get("error")), "exit_code": 1}
                rid = cr["run"]["id"]
                b_mod = load_brain_module()
                auto_res = as_mod.run_autosim_auto(
                    run_id=rid,
                    max_iters=n_iters,
                    patience=2,
                    cold_dir=COLD,
                    llm_fn=lambda m: b_mod.call_majorana(m, max_tokens=1600, temperature=0.35, force_json=True, role="builder"),
                )
                return {
                    "ok": True,
                    "cmd": cmd,
                    "stdout": f"Run {rid} ({ds}) done: {auto_res.get('stopped_reason')} | steps={auto_res.get('steps_run')} | best_rmse={auto_res.get('best_val_rmse')} | skill={auto_res.get('best_skill')}\nReport: {auto_res.get('report_path')}",
                    "stderr": str(auto_res.get("error") or ""),
                    "exit_code": 0,
                }

            if sub == "evolve":
                if os.path.exists(EVOLVE):
                    proc = subprocess.run(["python3", EVOLVE], cwd=str(COLD), capture_output=True, text=True, timeout=30, check=False)
                    return {"ok": proc.returncode == 0, "cmd": cmd, "stdout": (proc.stdout or "")[-8000:], "stderr": (proc.stderr or "")[-4000:], "exit_code": proc.returncode}
                return {"ok": False, "cmd": cmd, "stdout": "", "stderr": f"evolve.py not found at {EVOLVE}", "exit_code": 1}

            if sub == "os":
                if len(parts) < 4:
                    return {"ok": False, "cmd": cmd, "stdout": "", "stderr": "Usage: valley os <repo> <idea>", "exit_code": 2}
                rname, idea = parts[2].strip(), parts[3].strip()
                mod = load_brain_module()
                res = mod.shape_spec_with_shiranui(rname, idea, task_id=f"cli-os-{int(time.time())}")
                return {"ok": True, "cmd": cmd, "stdout": json.dumps(res, indent=2, default=str)[:8000], "stderr": "", "exit_code": 0}

            if sub == "build":
                if len(parts) < 4:
                    return {"ok": False, "cmd": cmd, "stdout": "", "stderr": "Usage: valley build <repo> <prompt>", "exit_code": 2}
                rname, prompt = parts[2].strip(), parts[3].strip()
                tid = f"cli-{int(time.time())}"
                TASK_Q.put({"task_id": tid, "repo": rname, "prompt": prompt, "arch_gear": 0, "max_steps": 0})
                append_event("queued", tid, f"Queued via terminal: {rname} — {prompt[:80]}")
                return {"ok": True, "cmd": cmd, "stdout": f"Queued task {tid} on repo '{rname}'. Watch top-right progress bar or run 'valley status'.", "stderr": "", "exit_code": 0}

            return {"ok": False, "cmd": cmd, "stdout": _VALLEY_CHEAT_SHEET, "stderr": f"Unknown valley subcommand: {sub}", "exit_code": 2}
        except Exception as exc:
            return {"ok": False, "cmd": cmd, "stdout": "", "stderr": f"valley {sub} error: {exc}", "exit_code": 1}

    # Sandboxed shell fallback (HOT or COLD)
    if _TERM_BLOCKED_RE.search(cmd):
        return {"ok": False, "cmd": cmd, "stdout": "", "stderr": "Blocked destructive command in Valley sandbox.", "exit_code": 126}

    base_dir = pathlib.Path(COLD if str(scope).lower() == "cold" else HOT)
    if repo:
        cand = base_dir / "repos" / re.sub(r"[^A-Za-z0-9_.-]+", "_", repo)
        if cand.exists():
            base_dir = cand
    base_dir.mkdir(parents=True, exist_ok=True)
    try:
        import shlex
        argv = shlex.split(cmd)
        if not argv:
            return {"ok": True, "cmd": cmd, "stdout": "", "stderr": "", "exit_code": 0}
        proc = subprocess.run(argv, cwd=str(base_dir), env=_GIT_ENV, capture_output=True, text=True, timeout=30, check=False)
        return {
            "ok": proc.returncode == 0,
            "cmd": cmd,
            "cwd": str(base_dir),
            "stdout": (proc.stdout or "")[-12000:],
            "stderr": (proc.stderr or "")[-4000:],
            "exit_code": proc.returncode,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "cmd": cmd, "stdout": "", "stderr": "Command timed out (30s cap).", "exit_code": 124}
    except FileNotFoundError as exc:
        return {"ok": False, "cmd": cmd, "stdout": "", "stderr": f"Executable not found: {exc} (tip: type 'valley help' for built-ins)", "exit_code": 127}
    except Exception as exc:
        return {"ok": False, "cmd": cmd, "stdout": "", "stderr": str(exc), "exit_code": 1}


if __name__ == "__main__":
    threading.Thread(target=worker_loop, daemon=True).start()
    threading.Thread(target=watchdog_loop, daemon=True).start()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("0.0.0.0", PORT), FactoryHandler) as httpd:
        print(f"[WEB] m4n Factory x Agent Valley UI live on http://127.0.0.1:{PORT}", flush=True)
        httpd.serve_forever()
