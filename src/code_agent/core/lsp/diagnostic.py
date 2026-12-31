from collections.abc import Sequence
from pathlib import Path
from typing import Any

MAX_DIAGNOSTIC_PER_FILE = 20
MAX_PROJECT_DIAGNOSTIC_FILES = 5

SEVERITY_MAP: dict[int, str] = {1: "ERROR", 2: "WARN", 3: "INFO", 4: "HINT"}


def pretty_diagnostic(diagnostic: dict[str, Any]) -> str:
    raw_sev = diagnostic.get("severity")
    sev_num = int(raw_sev) if isinstance(raw_sev, int) else 1
    severity = SEVERITY_MAP.get(sev_num, "ERROR")

    range_obj = diagnostic.get("range")
    start_obj = range_obj.get("start") if isinstance(range_obj, dict) else None
    line_0 = int(start_obj.get("line", 0)) if isinstance(start_obj, dict) else 0
    col_0 = int(start_obj.get("character", 0)) if isinstance(start_obj, dict) else 0

    line = line_0 + 1
    col = col_0 + 1
    message = str(diagnostic.get("message", "")).strip()

    return f"{severity} [{line}:{col}] {message}"


def _filter_errors(diagnostics: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []

    for item in diagnostics:
        raw_sev = item.get("severity")
        sev = int(raw_sev) if isinstance(raw_sev, int) else 1
        if sev == 1:
            errors.append(item)

    return errors


def _format_file_block(file_path: Path, errors: Sequence[dict[str, Any]], max_per_file: int) -> str:
    limited = errors[:max_per_file]
    suffix = f"\n... and {len(errors) - max_per_file} more" if len(errors) > max_per_file else ""

    lines = "\n".join(pretty_diagnostic(e) for e in limited)
    return f'<diagnostics file="{file_path}">\n{lines}{suffix}\n</diagnostics>'


def format_post_edit_diagnostic(
    all_diagnostic: dict[Path, list[dict[str, Any]]],
    touched_files: Sequence[Path],
    *,
    max_per_files: int = MAX_DIAGNOSTIC_PER_FILE,
    max_project_file: int = MAX_PROJECT_DIAGNOSTIC_FILES,
) -> str:
    touched_resolved = [p.resolve() for p in touched_files]
    touched_set = set(touched_resolved)

    sections: list[str] = []

    # 本次编辑触碰到的文件
    for file_path in touched_resolved:
        errors = _filter_errors(all_diagnostic.get(file_path, []))
        if errors:
            block = _format_file_block(file_path, errors, max_per_files)
            sections.append(f"LSP errors detected in this file, please fix:\n{block}")

    other_block: list[str] = []
    for file_path, raw_diags in all_diagnostic.items():
        resolved = file_path.resolve()
        if resolved in touched_set:
            continue

        errors = _filter_errors(raw_diags)
        if not errors:
            continue
        other_block.append(_format_file_block(resolved, errors, max_per_files))
        if len(other_block) >= max_project_file:
            break

    if other_block:
        sections.append("LSP errors detected in other files:\n" + "\n".join(other_block))

    return "\n\n".join(sections)
