#!/usr/bin/env python3
"""
autosim_engine.py — Hardened SakanaAI/AutoSim Programmatic Regression Engine for m4n Agent Valley.

Pure Python 3 stdlib (zero extra dependencies; runs on Colab L4, Termux, and desktop).
Features:
- HOT SSD SQLite DB (avoids Drive FUSE locking) with atomic temp+replace sync to COLD Drive
- AST safety whitelist + isolated `python -I` subprocess with timeout + Linux 256MB RLIMIT_AS cap
- Parsimony-aware scoring (AST complexity + held-out val RMSE + skill vs persistence baseline)
- Residual-aware low-token mutation prompts routed through Valley's majorana_brain builder lane
- Built-in physics/bio benchmarks (thermal_decay, damped_pendulum, logistic_growth) + CSV loader
- Self-contained AMOLED mobile-first HTML rollout & equation-to-code viewer
"""
from __future__ import annotations

import ast
import csv
import datetime
import html as _html
import importlib.util
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import logging as _logging
_VLOG = _logging.getLogger('m4n_valley')

_DB_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[str] = set()

ALLOWED_IMPORTS = {"math", "statistics"}
FORBIDDEN_NAMES = {
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "input",
    "globals",
    "locals",
    "vars",
    "getattr",
    "setattr",
    "delattr",
    "breakpoint",
    "exit",
    "quit",
}


def _now_iso() -> str:
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_cold_dir() -> str:
    return os.environ.get("COLD", "/content/drive/MyDrive/colab_agent_workspace")


def _default_hot_dir() -> str:
    return os.environ.get("HOT", "/content/hot")


def get_cold_db_path(cold_dir: Optional[str] = None) -> Path:
    root = Path(cold_dir or _default_cold_dir()) / "runs" / "autosim"
    root.mkdir(parents=True, exist_ok=True)
    return root / "archive.db"


def get_db_path(cold_dir: Optional[str] = None) -> Path:
    """Keep live SQLite on local HOT SSD when available to prevent Drive FUSE lock errors."""
    cold_db = get_cold_db_path(cold_dir)
    if cold_dir is None:
        hot_root = Path(_default_hot_dir())
        if hot_root.exists() and os.access(hot_root, os.W_OK):
            hot_dir = hot_root / "autosim"
            hot_dir.mkdir(parents=True, exist_ok=True)
            hot_db = hot_dir / "archive.db"
            if not hot_db.exists() and cold_db.exists():
                shutil.copy2(cold_db, hot_db)
            return hot_db
    return cold_db


def _sync_db_to_cold(live_db: Path, cold_dir: Optional[str] = None) -> None:
    """Atomically snapshot the live HOT SQLite DB back to COLD Drive."""
    cold_db = get_cold_db_path(cold_dir)
    if live_db.resolve() == cold_db.resolve():
        return
    tmp_path = cold_db.with_suffix(".db.tmp")
    shutil.copy2(live_db, tmp_path)
    os.replace(tmp_path, cold_db)


def _connect(cold_dir: Optional[str] = None) -> Tuple[sqlite3.Connection, Path]:
    db_path = get_db_path(cold_dir)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn, db_path


def init_db(cold_dir: Optional[str] = None) -> None:
    key = str(get_db_path(cold_dir).resolve())
    if key in _INITIALIZED_PATHS:
        return
    with _DB_LOCK:
        if key in _INITIALIZED_PATHS:
            return
        conn, db_path = _connect(cold_dir)
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    dataset_json TEXT NOT NULL,
                    train_split INTEGER NOT NULL,
                    baseline_rmse REAL NOT NULL,
                    best_program_id TEXT,
                    best_val_rmse REAL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS programs (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    parent_id TEXT,
                    iteration INTEGER NOT NULL,
                    hypothesis TEXT NOT NULL,
                    equation TEXT NOT NULL,
                    code TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    train_rmse REAL,
                    val_rmse REAL,
                    val_mae REAL,
                    skill_score REAL,
                    complexity INTEGER,
                    parsimony_score REAL,
                    preds_json TEXT,
                    status TEXT NOT NULL,
                    error TEXT,
                    source TEXT NOT NULL,
                    steer_note TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                """
            )
            # Schema migration guard for older archive.db files
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(programs)").fetchall()}
            if "complexity" not in cols:
                conn.execute("ALTER TABLE programs ADD COLUMN complexity INTEGER")
            if "parsimony_score" not in cols:
                conn.execute("ALTER TABLE programs ADD COLUMN parsimony_score REAL")
            conn.commit()
            _sync_db_to_cold(db_path, cold_dir)
            _INITIALIZED_PATHS.add(key)
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Built-in Synthetic Benchmarks & CSV Loader
# ---------------------------------------------------------------------------

def generate_builtin_dataset(dataset_id: str) -> Dict[str, Any]:
    """Generate clean physical/biological time-series for instant testing."""
    ds = (dataset_id or "thermal_decay").strip().lower()
    if ds == "damped_pendulum":
        dt = 0.1
        theta, omega = 1.15, 0.0
        g_over_l, damp = 3.2, 0.32
        rows = []
        for i in range(60):
            t = round(i * dt, 3)
            rows.append({"t": t, "y": round(theta, 6)})
            acc = -g_over_l * math.sin(theta) - damp * omega
            omega += acc * dt
            theta += omega * dt
        return {
            "id": "damped_pendulum",
            "title": "Damped Pendulum (Angle rad)",
            "unit": "rad",
            "dt": dt,
            "rows": rows,
            "train_split": 30,
        }

    if ds == "logistic_growth":
        dt = 0.5
        y = 4.0
        r, cap = 0.55, 100.0
        rows = []
        for i in range(40):
            t = round(i * dt, 3)
            rows.append({"t": t, "y": round(y, 6)})
            dy = r * y * (1.0 - y / cap)
            y += dy * dt
        return {
            "id": "logistic_growth",
            "title": "Logistic Population Growth",
            "unit": "cells",
            "dt": dt,
            "rows": rows,
            "train_split": 20,
        }

    # Default: Newton's Law of Cooling (thermal_decay)
    dt = 1.0
    temp = 92.0
    ambient = 24.0
    k = 0.085
    rows = []
    for i in range(45):
        t = round(i * dt, 3)
        rows.append({"t": t, "y": round(temp, 6)})
        temp += -k * (temp - ambient) * dt
    return {
        "id": "thermal_decay",
        "title": "Thermal Cooling Curve (°C)",
        "unit": "°C",
        "dt": dt,
        "rows": rows,
        "train_split": 22,
    }


BUILTIN_DATASETS = [
    {"id": "thermal_decay", "title": "Thermal Cooling Curve (°C)", "unit": "°C"},
    {"id": "damped_pendulum", "title": "Damped Pendulum (rad)", "unit": "rad"},
    {"id": "logistic_growth", "title": "Logistic Population Growth", "unit": "cells"},
]


def load_dataset_from_csv(csv_path: str, train_ratio: float = 0.55) -> Dict[str, Any]:
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"CSV dataset not found: {csv_path}")
    rows: List[Dict[str, float]] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for idx, r in enumerate(reader):
            t_val = float(r.get("t", idx))
            y_raw = r.get("y")
            if y_raw is None:
                keys = list(r.keys())
                y_raw = r[keys[1]] if len(keys) > 1 else r[keys[0]]
            rows.append({"t": t_val, "y": float(y_raw)})
    if len(rows) < 8:
        raise ValueError("CSV must contain at least 8 numeric rows.")
    dt = round(rows[1]["t"] - rows[0]["t"], 6) if len(rows) > 1 else 1.0
    split = max(4, min(len(rows) - 4, int(len(rows) * train_ratio)))
    return {
        "id": path.stem,
        "title": path.name,
        "unit": "u",
        "dt": dt if dt > 0 else 1.0,
        "rows": rows,
        "train_split": split,
    }


# ---------------------------------------------------------------------------
# Baseline Seed Program & AST Safety Gate
# ---------------------------------------------------------------------------

PERSISTENCE_SEED_CODE = '''def fit(train_rows, dt):
    """Optional parameter fitter on training split only."""
    return {"rate": 0.0}

def rollout(y0, dt, steps, params):
    """Naive persistence baseline: holds y0 constant."""
    rate = float(params.get("rate", 0.0))
    preds = []
    y = float(y0)
    for _ in range(steps):
        preds.append(y)
        y = y + rate * dt
    return preds
'''


def validate_candidate_ast(code: str) -> Tuple[bool, str, int]:
    """Static AST whitelist preventing filesystem, network, and dynamic code execution."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"SyntaxError: {exc}", 0

    has_rollout = False
    node_count = 0
    for node in ast.walk(tree):
        node_count += 1
        if isinstance(node, ast.FunctionDef) and node.name == "rollout":
            has_rollout = True
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in ALLOWED_IMPORTS:
                    return False, f"Blocked import: {alias.name}", node_count
        if isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod not in ALLOWED_IMPORTS:
                return False, f"Blocked from-import: {mod}", node_count
        if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            return False, f"Blocked name/call: {node.id}", node_count
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return False, f"Blocked dunder attribute: {node.attr}", node_count

    if not has_rollout:
        return False, "Candidate must define function rollout(y0, dt, steps, params)", node_count
    return True, "ok", node_count


# ---------------------------------------------------------------------------
# Isolated Subprocess Oracle Evaluator (Timeout + Linux RLIMIT_AS 256MB)
# ---------------------------------------------------------------------------

_HARNESS_SCRIPT = r"""
import json, math, sys

try:
    import resource
    cap = 256 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
except Exception:
    pass

payload = json.loads(sys.stdin.read())
code = payload["code"]
train_rows = payload["train_rows"]
all_rows = payload["all_rows"]
dt = float(payload["dt"])

ns = {"math": math}
exec(compile(code, "<autosim_candidate>", "exec"), ns)

fit_fn = ns.get("fit")
params = {}
if callable(fit_fn):
    params = fit_fn(train_rows, dt) or {}
if not isinstance(params, dict):
    params = {}

rollout_fn = ns.get("rollout")
if not callable(rollout_fn):
    raise ValueError("rollout is not callable")

y0 = float(all_rows[0]["y"])
preds = rollout_fn(y0, dt, len(all_rows), params)
if not isinstance(preds, (list, tuple)) or len(preds) != len(all_rows):
    raise ValueError(f"rollout must return list of length {len(all_rows)}")

clean_preds = []
for v in preds:
    fv = float(v)
    if not math.isfinite(fv):
        raise ValueError("Non-finite prediction (NaN/Inf)")
    clean_preds.append(fv)

print(json.dumps({"ok": True, "params": params, "preds": clean_preds}))
"""


def _rmse(actual: List[float], pred: List[float]) -> float:
    if not actual:
        return 0.0
    mse = sum((a - p) ** 2 for a, p in zip(actual, pred)) / len(actual)
    return math.sqrt(mse)


def _mae(actual: List[float], pred: List[float]) -> float:
    if not actual:
        return 0.0
    return sum(abs(a - p) for a, p in zip(actual, pred)) / len(actual)


def compute_baseline_rmse(dataset: Dict[str, Any]) -> float:
    rows = dataset["rows"]
    split = int(dataset["train_split"])
    y_val = [float(r["y"]) for r in rows[split:]]
    y0 = float(rows[0]["y"])
    return round(_rmse(y_val, [y0] * len(y_val)), 6)


def evaluate_candidate(
    code: str,
    dataset: Dict[str, Any],
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Run AST guard + isolated subprocess evaluation with memory cap & parsimony score."""
    ok, reason, complexity = validate_candidate_ast(code)
    if not ok:
        return {"ok": False, "error": reason, "complexity": complexity}

    rows = dataset["rows"]
    split = int(dataset["train_split"])
    dt = float(dataset["dt"])
    payload = {
        "code": code,
        "train_rows": rows[:split],
        "all_rows": rows,
        "dt": dt,
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", _HARNESS_SCRIPT],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                cwd=tmpdir,
                env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"},
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Timeout exceeded ({timeout_sec}s)", "complexity": complexity}
        except Exception as exc:
            return {"ok": False, "error": f"Sandbox execution failed: {exc}", "complexity": complexity}

    if proc.returncode != 0:
        raw_err = (proc.stderr or proc.stdout or "Unknown error").strip()
        last_line = raw_err.splitlines()[-1] if raw_err else "Unknown error"
        return {"ok": False, "error": last_line[:240], "complexity": complexity}

    try:
        out = json.loads(proc.stdout.strip())
    except Exception as exc:
        return {"ok": False, "error": f"Bad evaluator JSON: {exc}", "complexity": complexity}

    preds: List[float] = [float(x) for x in out.get("preds", [])]
    y_train = [float(r["y"]) for r in rows[:split]]
    y_val = [float(r["y"]) for r in rows[split:]]
    baseline = compute_baseline_rmse(dataset)

    train_rmse = round(_rmse(y_train, preds[:split]), 6)
    val_rmse = round(_rmse(y_val, preds[split:]), 6)
    val_mae = round(_mae(y_val, preds[split:]), 6)
    skill = round(1.0 - (val_rmse / max(baseline, 1e-9)), 4)
    parsimony = round(val_rmse * (1.0 + 0.002 * complexity), 6)

    return {
        "ok": True,
        "params": out.get("params", {}),
        "preds": [round(x, 6) for x in preds],
        "train_rmse": train_rmse,
        "val_rmse": val_rmse,
        "val_mae": val_mae,
        "baseline_rmse": baseline,
        "skill_score": skill,
        "complexity": complexity,
        "parsimony_score": parsimony,
    }


# ---------------------------------------------------------------------------
# Run & Branch Management (SQLite)
# ---------------------------------------------------------------------------

def create_run(
    name: str,
    dataset_id: str = "thermal_decay",
    csv_path: Optional[str] = None,
    cold_dir: Optional[str] = None,
) -> Dict[str, Any]:
    init_db(cold_dir)
    dataset = load_dataset_from_csv(csv_path) if csv_path else generate_builtin_dataset(dataset_id)
    baseline = compute_baseline_rmse(dataset)
    run_id = f"as-{uuid.uuid4().hex[:8]}"
    now = _now_iso()

    eval_res = evaluate_candidate(PERSISTENCE_SEED_CODE, dataset)
    seed_id = f"prog-{uuid.uuid4().hex[:8]}"

    with _DB_LOCK:
        conn, db_path = _connect(cold_dir)
        try:
            conn.execute(
                """
                INSERT INTO runs (id, name, dataset_id, dataset_json, train_split,
                    baseline_rmse, best_program_id, best_val_rmse, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    name or f"AutoSim · {dataset['title']}",
                    dataset["id"],
                    json.dumps(dataset),
                    int(dataset["train_split"]),
                    baseline,
                    seed_id,
                    eval_res.get("val_rmse", baseline),
                    "active",
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO programs (id, run_id, parent_id, iteration, hypothesis, equation,
                    code, params_json, train_rmse, val_rmse, val_mae, skill_score,
                    complexity, parsimony_score, preds_json, status, error, source, steer_note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seed_id,
                    run_id,
                    None,
                    0,
                    "Persistence baseline seed (constant y(t) = y0).",
                    "y(t+dt) = y(t)",
                    PERSISTENCE_SEED_CODE,
                    json.dumps(eval_res.get("params", {})),
                    eval_res.get("train_rmse"),
                    eval_res.get("val_rmse"),
                    eval_res.get("val_mae"),
                    eval_res.get("skill_score", 0.0),
                    eval_res.get("complexity"),
                    eval_res.get("parsimony_score"),
                    json.dumps(eval_res.get("preds", [])),
                    "ok" if eval_res.get("ok") else "failed",
                    eval_res.get("error", ""),
                    "seed",
                    "",
                    now,
                ),
            )
            conn.commit()
            _sync_db_to_cold(db_path, cold_dir)
        finally:
            conn.close()

    return get_run_tree(run_id, cold_dir=cold_dir)


def list_runs(cold_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    init_db(cold_dir)
    with _DB_LOCK:
        conn, _ = _connect(cold_dir)
        try:
            rows = conn.execute(
                "SELECT id, name, dataset_id, train_split, baseline_rmse, best_program_id, best_val_rmse, status, created_at, updated_at FROM runs ORDER BY updated_at DESC LIMIT 30"
            ).fetchall()
            out = []
            for r in rows:
                cnt = conn.execute("SELECT COUNT(*) FROM programs WHERE run_id = ?", (r["id"],)).fetchone()[0]
                d = dict(r)
                d["program_count"] = cnt
                d["skill_score"] = round(
                    1.0 - (float(r["best_val_rmse"] or r["baseline_rmse"]) / max(float(r["baseline_rmse"]), 1e-9)),
                    4,
                )
                out.append(d)
            return out
        finally:
            conn.close()


def get_run_tree(run_id: str, cold_dir: Optional[str] = None) -> Dict[str, Any]:
    init_db(cold_dir)
    with _DB_LOCK:
        conn, _ = _connect(cold_dir)
        try:
            r = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not r:
                return {"ok": False, "error": f"Run not found: {run_id}"}
            progs = conn.execute(
                "SELECT * FROM programs WHERE run_id = ? ORDER BY iteration ASC, created_at ASC",
                (run_id,),
            ).fetchall()
            run_dict = dict(r)
            dataset = json.loads(run_dict.pop("dataset_json"))
            programs = []
            for p in progs:
                pd = dict(p)
                pd["params"] = json.loads(pd.pop("params_json") or "{}")
                pd["preds"] = json.loads(pd.pop("preds_json") or "[]")
                programs.append(pd)
            return {"ok": True, "run": run_dict, "dataset": dataset, "programs": programs}
        finally:
            conn.close()


def add_program_record(
    run_id: str,
    parent_id: Optional[str],
    hypothesis: str,
    equation: str,
    code: str,
    source: str = "valley_agent",
    steer_note: str = "",
    cold_dir: Optional[str] = None,
) -> Dict[str, Any]:
    tree = get_run_tree(run_id, cold_dir=cold_dir)
    if not tree.get("ok"):
        return tree
    dataset = tree["dataset"]
    run = tree["run"]
    iteration = max((int(p["iteration"]) for p in tree["programs"]), default=0) + 1
    eval_res = evaluate_candidate(code, dataset)
    prog_id = f"prog-{uuid.uuid4().hex[:8]}"
    now = _now_iso()

    with _DB_LOCK:
        conn, db_path = _connect(cold_dir)
        try:
            conn.execute(
                """
                INSERT INTO programs (id, run_id, parent_id, iteration, hypothesis, equation,
                    code, params_json, train_rmse, val_rmse, val_mae, skill_score,
                    complexity, parsimony_score, preds_json, status, error, source, steer_note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prog_id,
                    run_id,
                    parent_id,
                    iteration,
                    hypothesis[:400],
                    equation[:240],
                    code,
                    json.dumps(eval_res.get("params", {})),
                    eval_res.get("train_rmse"),
                    eval_res.get("val_rmse"),
                    eval_res.get("val_mae"),
                    eval_res.get("skill_score"),
                    eval_res.get("complexity"),
                    eval_res.get("parsimony_score"),
                    json.dumps(eval_res.get("preds", [])),
                    "ok" if eval_res.get("ok") else "failed",
                    eval_res.get("error", ""),
                    source,
                    steer_note[:300],
                    now,
                ),
            )
            if eval_res.get("ok"):
                val_rmse = float(eval_res["val_rmse"])
                cur_best = float(run["best_val_rmse"]) if run["best_val_rmse"] is not None else float("inf")
                if val_rmse < cur_best:
                    conn.execute(
                        "UPDATE runs SET best_program_id = ?, best_val_rmse = ?, updated_at = ? WHERE id = ?",
                        (prog_id, val_rmse, now, run_id),
                    )
                else:
                    conn.execute("UPDATE runs SET updated_at = ? WHERE id = ?", (now, run_id))
            else:
                conn.execute("UPDATE runs SET updated_at = ? WHERE id = ?", (now, run_id))
            conn.commit()
            _sync_db_to_cold(db_path, cold_dir)
        finally:
            conn.close()

    return {
        "ok": True,
        "program_id": prog_id,
        "iteration": iteration,
        "eval": eval_res,
    }


def _extract_json_block(raw: str) -> Dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise ValueError("LLM did not return valid JSON")


_BRAIN_MOD = None
_BRAIN_MOD_MTIME = 0.0
_BRAIN_MOD_LOCK = threading.Lock()


def _load_valley_brain(cold_dir: Optional[str] = None):
    global _BRAIN_MOD, _BRAIN_MOD_MTIME
    brain_path = Path(cold_dir or _default_cold_dir()) / "factory" / "majorana_brain.py"
    if not brain_path.exists():
        raise FileNotFoundError(f"majorana_brain.py not found at {brain_path}")
    with _BRAIN_MOD_LOCK:
        mtime = brain_path.stat().st_mtime
        if _BRAIN_MOD is not None and mtime == _BRAIN_MOD_MTIME:
            return _BRAIN_MOD
        spec = importlib.util.spec_from_file_location("majorana_brain", str(brain_path))
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        _BRAIN_MOD = mod
        _BRAIN_MOD_MTIME = mtime
        return mod


def build_mutation_prompt(
    dataset: Dict[str, Any],
    run: Dict[str, Any],
    parent: Optional[Dict[str, Any]],
    steer_note: str = "",
) -> str:
    """Compact, residual-aware prompt covering the full train split without context bloat."""
    split = int(dataset["train_split"])
    train_rows = dataset["rows"][:split]
    max_samples = 16
    if len(train_rows) <= max_samples:
        sampled = train_rows
    else:
        idxs = [round(i * (len(train_rows) - 1) / (max_samples - 1)) for i in range(max_samples)]
        sampled = [train_rows[i] for i in sorted(set(idxs))]

    worst_residuals: List[Dict[str, float]] = []
    if parent and parent.get("preds"):
        preds = parent["preds"]
        errs = []
        for i in range(min(split, len(preds))):
            actual = float(train_rows[i]["y"])
            pred = float(preds[i])
            errs.append((abs(actual - pred), float(train_rows[i]["t"]), actual, pred))
        errs.sort(key=lambda x: x[0], reverse=True)
        for abs_e, t_val, actual, pred in errs[:5]:
            worst_residuals.append({"t": t_val, "actual": round(actual, 4), "pred": round(pred, 4), "err": round(abs_e, 4)})

    prompt = (
        f"Dataset: {dataset['title']} (dt={dataset['dt']}, train_split={split}/{len(dataset['rows'])})\n"
        f"Evenly sampled train rows ({len(sampled)}/{split}): {json.dumps(sampled)}\n"
        f"Baseline val RMSE: {run['baseline_rmse']}\n"
        f"Parent ({parent['id'] if parent else 'none'}) val RMSE: {parent['val_rmse'] if parent else 'n/a'}, "
        f"complexity: {parent.get('complexity') if parent else 'n/a'}, "
        f"equation: {parent['equation'] if parent else 'none'}\n"
    )
    if worst_residuals:
        prompt += f"Parent worst train residuals (top 5): {json.dumps(worst_residuals)}\n"
    prompt += f"Parent code:\n```python\n{parent['code'] if parent else PERSISTENCE_SEED_CODE}\n```\n"
    if steer_note:
        prompt += f"Human steering hint: {steer_note}\n"

    prompt += (
        "Propose ONE concise, physically grounded, low-complexity improvement.\n"
        "Return strict JSON with keys: hypothesis, equation, code.\n"
        "Rules for `code`: pure Python using only math/statistics. "
        "Define `fit(train_rows, dt) -> dict` (fit parameters on train_rows only) "
        "and `rollout(y0, dt, steps, params) -> list[float]` of length `steps`. No I/O, no huge allocations."
    )
    return prompt


def run_autosim_step(
    run_id: str,
    parent_id: Optional[str] = None,
    steer_note: str = "",
    cold_dir: Optional[str] = None,
    llm_fn: Optional[Callable[[List[Dict[str, str]]], str]] = None,
) -> Dict[str, Any]:
    """Run one low-token programmatic-regression mutation via Valley's Brain."""
    tree = get_run_tree(run_id, cold_dir=cold_dir)
    if not tree.get("ok"):
        return tree
    run = tree["run"]
    dataset = tree["dataset"]
    programs = tree["programs"]

    parent = None
    if parent_id:
        parent = next((p for p in programs if p["id"] == parent_id), None)
    if not parent and run.get("best_program_id"):
        parent = next((p for p in programs if p["id"] == run["best_program_id"]), None)
    if not parent and programs:
        parent = programs[-1]

    prompt_user = build_mutation_prompt(dataset, run, parent, steer_note=steer_note)
    messages = [
        {"role": "system", "content": "You are AutoSim-Valley, a scientific programmatic-regression coder. Return JSON only."},
        {"role": "user", "content": prompt_user},
    ]

    if llm_fn is None:
        brain = _load_valley_brain(cold_dir)
        raw = brain.call_majorana(messages, max_tokens=1600, temperature=0.35, force_json=True, role="builder")
    else:
        raw = llm_fn(messages)

    parsed = _extract_json_block(raw)
    hypothesis = str(parsed.get("hypothesis", "Mutated rollout equation")).strip()
    equation = str(parsed.get("equation", "")).strip()
    code = str(parsed.get("code", "")).strip()

    res = add_program_record(
        run_id=run_id,
        parent_id=parent["id"] if parent else None,
        hypothesis=hypothesis,
        equation=equation,
        code=code,
        source="valley_agent",
        steer_note=steer_note,
        cold_dir=cold_dir,
    )
    return {**res, "hypothesis": hypothesis, "equation": equation}


# ---------------------------------------------------------------------------
# AMOLED Mobile-First HTML Viewer (Math-to-Code + Rollout Chart)
# ---------------------------------------------------------------------------

def render_autosim_viewer_html(run_id: str, cold_dir: Optional[str] = None) -> str:
    tree = get_run_tree(run_id, cold_dir=cold_dir)
    if not tree.get("ok"):
        return f"<html><body style='background:#000;color:#fff;font-family:sans-serif;padding:24px'>{_html.escape(tree.get('error', 'Run not found'))}</body></html>"

    run = tree["run"]
    dataset = tree["dataset"]
    programs = tree["programs"]
    best = next((p for p in programs if p["id"] == run.get("best_program_id")), programs[0] if programs else None)
    actual_ys = [float(r["y"]) for r in dataset["rows"]]
    pred_ys = [float(x) for x in (best.get("preds", []) if best else [])]
    split_idx = int(dataset["train_split"])

    w, h, pad = 680, 240, 28
    all_vals = actual_ys + (pred_ys if pred_ys else [])
    y_min = min(all_vals) if all_vals else 0.0
    y_max = max(all_vals) if all_vals else 1.0
    if abs(y_max - y_min) < 1e-6:
        y_min -= 1.0
        y_max += 1.0

    def map_x(i: int) -> float:
        return pad + (i / max(1, len(actual_ys) - 1)) * (w - pad * 2)

    def map_y(v: float) -> float:
        return h - pad - ((v - y_min) / (y_max - y_min)) * (h - pad * 2)

    actual_pts = " ".join(f"{map_x(i):.1f},{map_y(v):.1f}" for i, v in enumerate(actual_ys))
    pred_pts = " ".join(f"{map_x(i):.1f},{map_y(v):.1f}" for i, v in enumerate(pred_ys)) if pred_ys else ""
    split_x = map_x(split_idx)

    cards_html = []
    for p in reversed(programs):
        is_best = best and p["id"] == best["id"]
        badge = "BEST" if is_best else p["status"].upper()
        badge_color = "#22c55e" if is_best else ("#f59e0b" if p["status"] == "ok" else "#ef4444")
        cards_html.append(
            f"""
            <article class="card {'best' if is_best else ''}">
              <div class="row">
                <strong>#{p['iteration']} · {_html.escape(p['id'])}</strong>
                <span class="pill" style="border-color:{badge_color};color:{badge_color}">{badge}</span>
              </div>
              <div class="meta">Val RMSE: <b>{p['val_rmse'] if p['val_rmse'] is not None else 'n/a'}</b> · Skill: <b>{p['skill_score'] if p['skill_score'] is not None else 'n/a'}</b> · AST Nodes: <b>{p.get('complexity') if p.get('complexity') is not None else 'n/a'}</b> · Parent: {_html.escape(p['parent_id'] or 'root')}</div>
              <div class="eq">Equation: {_html.escape(p['equation'] or '—')}</div>
              <p class="hyp">{_html.escape(p['hypothesis'])}</p>
              {'<div class="err">Error: ' + _html.escape(p['error']) + '</div>' if p.get('error') else ''}
              <pre>{_html.escape(p['code'])}</pre>
            </article>
            """
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>AutoSim-Valley · {_html.escape(run['name'])}</title>
<style>
  :root {{ --bg:#000000; --card:#0d1117; --border:#21262d; --gold:#d9b97a; --ink:#e6edf3; --muted:#8b949e; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink); font-family:system-ui,-apple-system,sans-serif; padding:16px; }}
  .wrap {{ max-width:900px; margin:0 auto; }}
  h1 {{ font-size:1.3rem; margin:0 0 4px; color:var(--gold); }}
  .sub {{ font-size:0.82rem; color:var(--muted); margin-bottom:14px; }}
  .chart-box {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:12px; margin-bottom:16px; }}
  svg {{ width:100%; height:auto; display:block; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:14px; margin-bottom:12px; }}
  .card.best {{ border-color:var(--gold); }}
  .row {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .pill {{ font-size:11px; font-weight:700; padding:2px 8px; border:1px solid; border-radius:999px; }}
  .meta {{ font-size:0.8rem; color:var(--muted); margin:6px 0; }}
  .eq {{ font-family:ui-monospace,monospace; font-size:0.84rem; color:#7dd3fc; margin:6px 0; }}
  .hyp {{ font-size:0.85rem; margin:6px 0; line-height:1.45; }}
  .err {{ font-size:0.8rem; color:#f87171; margin:4px 0; }}
  pre {{ background:#010409; border:1px solid var(--border); border-radius:10px; padding:10px; overflow-x:auto; font-size:12px; color:#a5f3fc; margin:8px 0 0; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>AutoSim-Valley · {_html.escape(run['name'])}</h1>
  <div class="sub">Dataset: {_html.escape(dataset['title'])} · Baseline Val RMSE: <b>{run['baseline_rmse']}</b> · Best Val RMSE: <b>{run['best_val_rmse']}</b> · Programs: {len(programs)}</div>
  <div class="chart-box">
    <svg viewBox="0 0 {w} {h}">
      <line x1="{split_x:.1f}" y1="{pad}" x2="{split_x:.1f}" y2="{h-pad}" stroke="#30363d" stroke-dasharray="5 4"/>
      <text x="{split_x+6:.1f}" y="{pad+12}" fill="#8b949e" font-size="11">held-out val →</text>
      <polyline fill="none" stroke="#e6edf3" stroke-width="2.5" points="{actual_pts}"/>
      {f'<polyline fill="none" stroke="#d9b97a" stroke-width="2.5" stroke-dasharray="6 3" points="{pred_pts}"/>' if pred_pts else ''}
      <text x="{pad}" y="{h-6}" fill="#8b949e" font-size="11">Actual (solid white) vs Best Rollout (dashed gold)</text>
    </svg>
  </div>
  {''.join(cards_html)}
</div>
</body>
</html>"""



def get_report_path(run_id: str, cold_dir: Optional[str] = None) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(run_id or "run"))
    return Path(cold_dir or _default_cold_dir()) / "runs" / "autosim" / "experiments" / safe_id / "REPORT.md"


def generate_research_report(
    run_id: str,
    cold_dir: Optional[str] = None,
    stopped_reason: str = "",
    write_file: bool = True,
) -> Dict[str, Any]:
    """Generate a reproducible scientific REPORT.md for an AutoSim run."""
    tree = get_run_tree(run_id, cold_dir=cold_dir)
    if not tree.get("ok"):
        return tree
    run = tree["run"]
    dataset = tree["dataset"]
    programs = tree["programs"]
    best = None
    if run.get("best_program_id"):
        best = next((p for p in programs if p["id"] == run["best_program_id"]), None)
    if not best:
        valid = [p for p in programs if p.get("status") == "ok" and p.get("val_rmse") is not None]
        best = min(valid, key=lambda x: float(x["val_rmse"])) if valid else (programs[0] if programs else None)

    valid_cnt = sum(1 for p in programs if p.get("status") == "ok")
    fail_cnt = len(programs) - valid_cnt
    baseline = float(run.get("baseline_rmse") or 1.0)
    best_rmse = float(best["val_rmse"]) if best and best.get("val_rmse") is not None else baseline
    best_skill = round(1.0 - (best_rmse / max(baseline, 1e-9)), 6)

    lines = [
        f"# AutoSim Research Report — {run.get('name', run_id)}",
        f"- **Run ID:** `{run_id}`",
        f"- **Generated:** {_now_iso()}",
        f"- **Dataset:** `{dataset.get('title', run.get('dataset_id'))}` (`dt={dataset.get('dt')}`, train split `{run.get('train_split')}/{len(dataset.get('rows', []))}`)",
        f"- **Baseline Val RMSE:** `{baseline:.6f}`",
        f"- **Best Val RMSE:** `{best_rmse:.6f}` (Skill score: `{best_skill:.4f}`)",
        f"- **Iterations Logged:** `{len(programs)}` (`{valid_cnt}` valid, `{fail_cnt}` failed)",
    ]
    if stopped_reason:
        lines.append(f"- **Stop Reason:** `{stopped_reason}`")

    if best:
        lines.extend([
            "",
            "## Winning Law / Candidate",
            f"- **Program ID:** `{best.get('id')}` (Iteration `#{best.get('iteration')}`, Source: `{best.get('source')}`)",
            f"- **Equation:** `{best.get('equation', '')}`",
            f"- **Hypothesis:** {best.get('hypothesis', '')}",
            f"- **Train RMSE:** `{best.get('train_rmse')}` | **Val RMSE:** `{best.get('val_rmse')}` | **Val MAE:** `{best.get('val_mae')}`",
            f"- **AST Complexity:** `{best.get('complexity')}` | **Parsimony Score:** `{best.get('parsimony_score')}`",
            f"- **Fitted Params:** `{json.dumps(best.get('params', {}))}`",
            "",
            "### Winning Implementation",
            "```python",
            str(best.get("code", "")).rstrip(),
            "```",
        ])

    lines.extend([
        "",
        "## Iteration History",
        "| Iter | Source | Status | Val RMSE | Skill | Complexity | Equation |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ])
    for p in programs:
        eq = str(p.get("equation") or p.get("error") or "").replace("|", "/").replace("\n", " ")[:60]
        lines.append(
            f"| {p.get('iteration')} | {p.get('source')} | {p.get('status')} | "
            f"{p.get('val_rmse') if p.get('val_rmse') is not None else 'n/a'} | "
            f"{p.get('skill_score') if p.get('skill_score') is not None else 'n/a'} | "
            f"{p.get('complexity') if p.get('complexity') is not None else 'n/a'} | {eq} |"
        )

    lines.extend([
        "",
        "## Reproducibility",
        "- Archive DB mirrors atomically to `COLD/runs/autosim/archive.db`.",
        "- Re-run or extend this experiment via `POST /api/autosim/auto` with this `run_id`.",
    ])

    md = "\n".join(lines) + "\n"
    out_path = get_report_path(run_id, cold_dir=cold_dir)
    if write_file:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text(md, encoding="utf-8")
        os.replace(str(tmp), str(out_path))
    return {
        "ok": True,
        "run_id": run_id,
        "path": str(out_path),
        "bytes": len(md.encode("utf-8")),
        "best_val_rmse": best_rmse,
        "best_skill": best_skill,
        "stopped_reason": stopped_reason,
        "markdown": md,
    }


def run_autosim_auto(
    run_id: str,
    max_iters: int = 5,
    patience: int = 3,
    min_delta: float = 1e-4,
    target_skill: float = 0.99,
    parent_id: Optional[str] = None,
    steer_note: str = "",
    cold_dir: Optional[str] = None,
    llm_fn: Optional[Callable[[List[Dict[str, str]]], str]] = None,
    on_step: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Autonomous multi-iteration AutoSim Research Mode with plateau early-stopping and REPORT.md export."""
    max_iters = max(1, min(20, int(max_iters)))
    patience = max(1, min(10, int(patience)))
    min_delta = max(0.0, float(min_delta))
    target_skill = float(target_skill)

    tree = get_run_tree(run_id, cold_dir=cold_dir)
    if not tree.get("ok"):
        return tree
    run = tree["run"]
    baseline = float(run.get("baseline_rmse") or 1.0)
    best_rmse = float(run["best_val_rmse"]) if run.get("best_val_rmse") is not None else baseline
    best_prog_id = parent_id or run.get("best_program_id")

    steps: List[Dict[str, Any]] = []
    no_improve = 0
    stopped_reason = "max_iters_completed"
    last_error = ""

    for idx in range(1, max_iters + 1):
        try:
            res = run_autosim_step(
                run_id=run_id,
                parent_id=best_prog_id,
                steer_note=steer_note,
                cold_dir=cold_dir,
                llm_fn=llm_fn,
            )
        except Exception as exc:
            stopped_reason = "llm_error"
            last_error = str(exc)
            break

        ev = res.get("eval", {}) if isinstance(res, dict) else {}
        improved = False
        if res.get("ok") and ev.get("ok") and ev.get("val_rmse") is not None:
            v = float(ev["val_rmse"])
            sk = float(ev.get("skill_score") or (1.0 - v / max(baseline, 1e-9)))
            if v < best_rmse - min_delta:
                best_rmse = v
                best_prog_id = res.get("program_id")
                no_improve = 0
                improved = True
            else:
                no_improve += 1
            step_rec = {
                "step": idx,
                "iteration": res.get("iteration"),
                "program_id": res.get("program_id"),
                "equation": res.get("equation"),
                "val_rmse": v,
                "skill_score": sk,
                "improved": improved,
                "ok": True,
            }
            steps.append(step_rec)
            if on_step:
                try:
                    on_step(step_rec)
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)
            if sk >= target_skill:
                stopped_reason = "target_skill_reached"
                break
        else:
            no_improve += 1
            step_rec = {
                "step": idx,
                "iteration": res.get("iteration"),
                "program_id": res.get("program_id"),
                "error": ev.get("error") or res.get("error") or "candidate failed",
                "improved": False,
                "ok": False,
            }
            steps.append(step_rec)
            if on_step:
                try:
                    on_step(step_rec)
                except Exception as _v_exc:
                    _VLOG.debug('suppressed %s', _v_exc)

        if no_improve >= patience:
            stopped_reason = "plateau_early_stop"
            break

    report = generate_research_report(run_id, cold_dir=cold_dir, stopped_reason=stopped_reason, write_file=True)
    return {
        "ok": True,
        "run_id": run_id,
        "steps_run": len(steps),
        "steps": steps,
        "best_program_id": best_prog_id,
        "best_val_rmse": best_rmse,
        "best_skill": report.get("best_skill"),
        "stopped_reason": stopped_reason,
        "error": last_error,
        "report_path": report.get("path"),
        "report_bytes": report.get("bytes"),
    }
