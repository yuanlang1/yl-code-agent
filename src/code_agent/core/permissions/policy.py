from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from code_agent.core.tools.patch import (
    AddFile,
    DeleteFile,
    PatchError,
    PatchParser,
    UpdateFile,
)


class PermissionDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"

OUTSIDE_CWD_HEURISTICS: list[str] = [
    r"(^|\s)/[^\s]",              # absolute path
    r"(^|\s)~",                   # tilde home
    r"(^|\s)\.\.(/|$|\s)",        # parent traversal
    r"\$\{?HOME\b",               # $HOME variable
    r"\$\{?PWD\b",                # $PWD variable
    r"(^|\s|;|&&|\|\|)cd(\s|$)",  # explicit cd
]

_OUTSIDE_CWD_RE: list[re.Pattern[str]] = [re.compile(p) for p in OUTSIDE_CWD_HEURISTICS]


@dataclass
class ToolPolicy:
    default: PermissionDecision
    allow_patterns: list[str] = field(default_factory = list)
    deny_patterns: list[str] = field(default_factory = list)

DEFAULT_POLICIES: dict[str, ToolPolicy] = {
    "bash":       ToolPolicy(default = PermissionDecision.ASK),
    "write_file": ToolPolicy(default = PermissionDecision.ASK),
    "apply_patch": ToolPolicy(default=PermissionDecision.ASK),
    "read_file":  ToolPolicy(default = PermissionDecision.ALLOW),
    "list_dir":   ToolPolicy(default = PermissionDecision.ALLOW),
    "note_save":  ToolPolicy(default = PermissionDecision.ALLOW)
}

_UNKNOWN_TOOL_DEFAULT = PermissionDecision.ASK

_PREVIEW_KEY: dict[str, str] = {
    "bash":       "command",
    "read_file":  "path",
    "write_file": "path",
    "list_dir":   "path",
    "note_save":  "content",
}

_PREVIEW_MAX = 60

def match_outside_cwd(command: str) -> bool:
    return any(pat.search(command) for pat in _OUTSIDE_CWD_RE)

def params_preview(
    tool_name: str,
    params: dict[str, Any]
) -> str:
    if tool_name == "apply_patch":
        return _patch_preview(params)

    key = _PREVIEW_KEY.get(tool_name)
    if key and key in params:
        val = str(params[key])
        if len(val) >_PREVIEW_MAX:
            val = val[:_PREVIEW_MAX] + "..."
        return f"{key}={val!r}"
    snippet = str(params)

    return snippet[:_PREVIEW_MAX] if len(snippet) > _PREVIEW_MAX else snippet

def _patch_preview(params: dict[str, Any]) -> str:
    raw = params.get("patch")

    if not isinstance(raw, str):
        return "Invalid patch parameter"

    try:
        patch = PatchParser(raw).parse()

    except (PatchError, UnicodeError) as exc:
        return f"Invalid patch: {exc}"[:200]

    items: list[str] = []

    for operation in patch.operations:
        if isinstance(operation, AddFile):
            items.append(f"A {operation.path!r} (+{len(operation.content.splitlines())})")

        elif isinstance(operation, UpdateFile):
            additions = sum(h.additions for h in operation.hunks)
            deletions = sum(h.deletions for h in operation.hunks)
            label = f"M {operation.path!r}"
            if operation.move_to is not None:
                label = f"R {operation.path!r} -> {operation.move_to!r}"
            items.append(f"{label} (+{additions} -{deletions})")

        elif isinstance(operation, DeleteFile):
            items.append(f"D {operation.path!r}")

    return f"{len(items)} file(s): " + " | ".join(items)

def evaluate(
    tool_name: str,
    params: dict[str, Any],
    policy: ToolPolicy | None = None
) -> PermissionDecision:
    if policy is None:
        policy = DEFAULT_POLICIES.get(tool_name)
        if policy is None:
            return _UNKNOWN_TOOL_DEFAULT

    # bash 过滤
    command = str(params.get("command", "")) if tool_name == "bash" else ""

    if command:
        for pat in policy.deny_patterns:
            if re.search(pat, command):
                return PermissionDecision.DENY
    
    if command and match_outside_cwd(command):
        return PermissionDecision.ASK

    if command:
        for pat in policy.allow_patterns:
            if re.search(pat, command):
                return PermissionDecision.ALLOW

    return policy.default
