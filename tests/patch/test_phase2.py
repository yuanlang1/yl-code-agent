import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from code_agent.core.agents.loader import AgentProfileLoader
from code_agent.core.permissions.policy import PermissionDecision, evaluate, params_preview
from code_agent.core.tools.builtin.apply_patch import ApplyPatchTool
from code_agent.core.tools.builtin.write_file import WriteFileTool
from code_agent.core.tools.patch import (
    FileChange,
    Patch,
    PatchAmbiguousError,
    PatchConflictError,
    PatchContextError,
    PatchEngine,
    PatchIOError,
    PatchParseError,
    PatchParser,
    PatchPathError,
    PatchRollbackError,
)


def wrap(body: str) -> str:
    return f"*** Begin Patch\n{body}\n*** End Patch"


def parse(body: str) -> Patch:
    return PatchParser(wrap(body)).parse()


def test_move(tmp_path: Path) -> None:
    old = tmp_path / "old"
    old.write_bytes(b"\xef\xbb\xbfhello\r\n")
    old.chmod(0o751)
    result = PatchEngine(tmp_path).apply(parse("*** Update File: old\n*** Move to: sub/new"))
    new = tmp_path / "sub/new"
    assert not old.exists()
    assert new.read_bytes() == b"\xef\xbb\xbfhello\r\n"
    assert new.stat().st_mode & 0o777 == 0o751
    assert result.moved == [("old", "sub/new")]
    assert (result.files_changed, result.additions, result.deletions) == (1, 0, 0)


async def test_tool_preview_and_stats(tmp_path: Path) -> None:
    (tmp_path / "old").write_text("x\n")
    (tmp_path / "obsolete").write_text("a\nb")
    body = wrap("""*** Update File: old
*** Move to: new
@@
-x
+y
+z
*** End of File
*** Delete File: obsolete
*** Add File: extra
+added""")
    preview = params_preview("apply_patch", {"patch": body})
    assert "R 'old' -> 'new' (+2 -1)" in preview
    profile = AgentProfileLoader().load("executor")
    assert profile and "apply_patch" in profile.allowed_tools
    result = await ApplyPatchTool(tmp_path).invoke({"patch": body})
    assert not result.is_error
    assert "3 file(s) changed, +3 -3" in result.content
    assert "R old -> new" in result.content
    assert (tmp_path / "new").read_bytes() == b"y\nz\n"
    assert not (tmp_path / "obsolete").exists()
    assert (tmp_path / "extra").read_bytes() == b"added\n"


@pytest.mark.parametrize(
    ("original", "hunk", "expected"),
    [
        (b"x\nx\n", "-x\n+y\n*** End of File", b"x\ny\n"),
        (b"x  \nx\n", "-x\n+y", b"x  \ny\n"),
        (b"\xef\xbb\xbfx  \r\ny\nz\r", " x\n-y\n+Y", b"\xef\xbb\xbfx  \r\nY\nz\r"),
        (b"a\nb\nc", "-a\n+A\n+B\n@@\n-c\n+C", b"A\nB\nb\nC"),
        (b"a", " a\n+b", b"a\nb"),
        (b"x\n", "-x", b""),
    ],
)
def test_match(tmp_path: Path, original: bytes, hunk: str, expected: bytes) -> None:
    file = tmp_path / "f"
    file.write_bytes(original)
    PatchEngine(tmp_path).apply(parse("*** Update File: f\n@@\n" + hunk))
    assert file.read_bytes() == expected


@pytest.mark.parametrize(
    ("data", "body", "error"),
    [
        ("x\ny\n", "-x\n+y\n*** End of File", PatchContextError),
        ("x  \nx\t\n", "-x\n+y", PatchAmbiguousError),
        ("x\nx\nx\n", " x\n-x\n+y", PatchAmbiguousError),
        ("    x\n", "-x\n+y", PatchContextError),
        ("x\n", "-x\n+y\n*** End of File\n@@\n-y\n+z", PatchParseError),
    ],
)
def test_invalid_context(tmp_path: Path, data: str, body: str, error: type[Exception]) -> None:
    file = tmp_path / "f"
    file.write_text(data)
    with pytest.raises(error):
        PatchEngine(tmp_path).apply(parse("*** Update File: f\n@@\n" + body))
    assert file.read_text() == data


@pytest.mark.parametrize("target", ["../outside", "/tmp/outside", "link/file", "existing", "OLD"])
def test_invalid_move(tmp_path: Path, target: str) -> None:
    (tmp_path / "old").write_text("before")
    (tmp_path / "existing").write_text("keep")
    (tmp_path / "link").symlink_to(tmp_path)
    with pytest.raises((PatchPathError, PatchConflictError)):
        PatchEngine(tmp_path).apply(parse(f"*** Update File: old\n*** Move to: {target}"))
    assert (tmp_path / "old").read_text() == "before"
    assert (tmp_path / "existing").read_text() == "keep"


@pytest.mark.parametrize("external", [False, True])
def test_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, external: bool) -> None:
    engine = PatchEngine(tmp_path)
    old = tmp_path / "old"
    old.write_bytes(b"source\r\n")
    old.chmod(0o751)
    file = tmp_path / "f"
    file.write_text("x")
    patch = parse("""*** Update File: old
*** Move to: sub/new
@@
-source
+modified
*** Update File: f
@@
-x
+y
*** Add File: sub/extra
+new
*** Add File: fail
+fail""")
    apply = engine._apply_change

    def fail(change: FileChange, created_dirs: list[Path]) -> None:
        if change.path.name == "fail":
            if external:
                file.write_text("external")
            raise OSError("simulated failure")
        apply(change, created_dirs)

    monkeypatch.setattr(engine, "_apply_change", fail)
    with pytest.raises(PatchRollbackError if external else PatchIOError, match="simulated"):
        engine.apply(patch)
    assert file.read_text() == ("external" if external else "x")
    assert old.read_bytes() == b"source\r\n"
    assert old.stat().st_mode & 0o777 == 0o751
    assert {p.name for p in tmp_path.iterdir()} == {"old", "f"}


def test_concurrent_agents(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).write_text("x")
    barrier = threading.Barrier(2)

    def submit(value: str) -> bool:
        engine = PatchEngine(tmp_path)
        names = "ab" if value == "1" else "ba"
        plan = engine.prepare(
            parse("\n".join(f"*** Update File: {name}\n@@\n-x\n+{value}" for name in names))
        )
        barrier.wait(timeout=5)
        try:
            engine.commit(plan)
        except PatchConflictError:
            return False
        return True

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, ["1", "2"]))
    assert sum(results) == 1
    assert (
        (tmp_path / "a").read_text() == (tmp_path / "b").read_text() == ("1" if results[0] else "2")
    )


async def test_write_file_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = PatchEngine(tmp_path)
    (tmp_path / "a").write_text("x")
    plan = engine.prepare(parse("*** Add File: new\n+new\n*** Update File: a\n@@\n-x\n+y"))
    result = await WriteFileTool().invoke({"path": "a", "content": "external"})
    assert not result.is_error
    with pytest.raises(PatchConflictError):
        engine.commit(plan)
    assert not (tmp_path / "new").exists()
    assert (tmp_path / "a").read_text() == "external"


def test_patch_requires_permission() -> None:
    assert evaluate("apply_patch", {}) is PermissionDecision.ASK
