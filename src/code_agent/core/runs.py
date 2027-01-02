from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

GLOBAL_AGENT_DIR = Path.home() / ".agent"
RUNS_DIR = GLOBAL_AGENT_DIR / "runs"
SESSION_DIR = GLOBAL_AGENT_DIR / "sessions"


# 返回指定 run_id 对应的目录路径
def run_dir(run_id: str) -> Path:
    return RUNS_DIR / run_id


def session_dir() -> Path:
    return SESSION_DIR


def policy_dir() -> Path:
    return GLOBAL_AGENT_DIR / "policy.toml"


def dir() -> Path:
    return GLOBAL_AGENT_DIR


# 返回指定 run_id 的事件日志文件路径
def events_file(run_id: str) -> Path:
    return run_dir(run_id) / "events.jsonl"


def new_run_id() -> str:
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    suffix = uuid.uuid4().hex[:6]
    return f"{ts}-{suffix}"
