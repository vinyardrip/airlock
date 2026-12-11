"""Tests for airlock.registry (Task 1.6: list + clean).

Sandboxes are real git clones built via create_sandbox inside a fake HOME, so
~/sandboxes/ resolves to tmp_path and the real directory is never touched.
"""

import io
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

import airlock.cli as cli
import airlock.registry as registry_mod
import airlock.sandbox as sandbox_mod
from airlock.registry import (
    CleanError,
    clean_sandbox,
    format_sandbox_table,
    list_sandboxes,
)
from airlock.sandbox import create_sandbox, parse_sandbox_name, touch_sandbox_meta

PROJECT_NAME = "listproj"


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def _git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return proc.stdout.strip()


def _commit_all(repo: Path, message: str) -> None:
    _git("add", "-A", cwd=repo)
    _git(
        "-c", "user.name=t", "-c", "user.email=t@example.com",
        "commit", "-q", "-m", message, cwd=repo,
    )


@pytest.fixture
def project_with_sandbox(fake_home, tmp_path):
    """Main repo + one fresh sandbox (clean tree, branch not yet pushed)."""
    main = tmp_path / PROJECT_NAME
    main.mkdir()
    _git("init", "-q", cwd=main)
    (main / "code.py").write_text("print('v1')\n")
    _commit_all(main, "initial commit")
    sandbox = create_sandbox(main, PROJECT_NAME)
    return main, sandbox


def _push_branch(sandbox: Path) -> None:
    branch = f"sandbox/{parse_sandbox_name(sandbox.name)[1]}"
    _git("push", "origin", branch, cwd=sandbox)


# --- list -------------------------------------------------------------------------


def test_list_shows_clean_sandbox(project_with_sandbox):
    _, sandbox = project_with_sandbox

    infos, skipped = list_sandboxes()

    assert skipped == 0
    assert len(infos) == 1
    info = infos[0]
    assert info.name == sandbox.name
    assert info.project == PROJECT_NAME
    assert info.id == sandbox.name[len(PROJECT_NAME) + 1 :]
    assert info.branch == f"sandbox/{info.id}"
    assert info.status == "[clean]"  # fresh clone has a clean tree
    assert info.merged == "-"  # no commits of its own yet
    assert info.last_used != "-"


def test_list_marks_dirty_sandboxes(project_with_sandbox):
    _, sandbox = project_with_sandbox
    (sandbox / "code.py").write_text("dirty\n")

    infos, _ = list_sandboxes()

    assert infos[0].status == "[dirty]"


def test_list_marks_unmerged_sandbox_commits(project_with_sandbox):
    main, sandbox = project_with_sandbox
    (sandbox / "code.py").write_text("print('v2')\n")

    _commit_all(sandbox, "sandbox change")

    infos, _ = list_sandboxes()
    assert infos[0].merged == "no"

    # Fast-forward main to the sandbox tip: the same commits are now merged.
    branch = f"sandbox/{parse_sandbox_name(sandbox.name)[1]}"
    _git("fetch", str(sandbox), branch, cwd=main)
    _git("merge", "--ff-only", "FETCH_HEAD", cwd=main)

    infos, _ = list_sandboxes()
    assert infos[0].merged == "yes"


def test_list_refreshes_last_used(project_with_sandbox, monkeypatch):
    _, sandbox = project_with_sandbox
    first = list_sandboxes()[0][0]
    assert first.last_used != "-"

    monkeypatch.setattr(sandbox_mod, "_now_iso", lambda: "2031-02-03T04:05:06+00:00")
    assert touch_sandbox_meta(sandbox) is True

    info = list_sandboxes()[0][0]
    expected = (
        datetime.fromisoformat("2031-02-03T04:05:06+00:00")
        .astimezone()
        .strftime("%Y-%m-%d %H:%M")
    )
    assert info.last_used == expected
    assert info.created != expected


def test_list_without_metadata_uses_placeholders(fake_home):
    old = fake_home / "sandboxes" / "oldproj_20260101_000000"
    (old / ".git").mkdir(parents=True)

    infos, skipped = list_sandboxes()

    assert skipped == 0
    assert infos[0].last_used == "-"
    assert infos[0].merged == "-"


def test_list_sorts_by_project_and_skips_foreign_entries(project_with_sandbox, fake_home):
    _, sandbox = project_with_sandbox
    # A second project sorts before the first; foreign entries are skipped.
    second_main = fake_home.parent / "aaaproj"
    second_main.mkdir()
    _git("init", "-q", cwd=second_main)
    (second_main / "f.txt").write_text("x\n")
    _commit_all(second_main, "initial commit")
    create_sandbox(second_main, "aaaproj")
    (fake_home / "sandboxes" / "not_a_sandbox").mkdir()
    (fake_home / "sandboxes" / "stray.txt").write_text("junk\n")

    infos, skipped = list_sandboxes()

    assert skipped == 2
    assert [info.project for info in infos] == ["aaaproj", PROJECT_NAME]


def test_list_is_sorted_newest_first_with_readable_created(fake_home, tmp_path, monkeypatch):
    main = tmp_path / PROJECT_NAME
    main.mkdir()
    _git("init", "-q", cwd=main)
    (main / "code.py").write_text("print('v1')\n")
    _commit_all(main, "initial commit")

    monkeypatch.setattr(sandbox_mod, "new_sandbox_id", lambda: "20261107_003629")
    older = create_sandbox(main, PROJECT_NAME)
    monkeypatch.setattr(sandbox_mod, "new_sandbox_id", lambda: "20261119_042134")
    newer = create_sandbox(main, PROJECT_NAME)

    infos, skipped = list_sandboxes()

    assert skipped == 0
    assert [info.name for info in infos] == [newer.name, older.name]
    assert [info.created for info in infos] == ["2026-11-19 04:21", "2026-11-07 00:36"]


def test_format_table_headers_and_alignment(project_with_sandbox, monkeypatch):
    _, sandbox = project_with_sandbox
    monkeypatch.setattr(sandbox_mod, "_now_iso", lambda: "2031-02-03T04:05:06+00:00")
    touch_sandbox_meta(sandbox)
    (sandbox / "code.py").write_text("print('v2')\n")
    _commit_all(sandbox, "sandbox change")
    infos, _ = list_sandboxes()

    lines = format_sandbox_table(infos).splitlines()

    assert lines[0].split() == [
        "Project",
        "ID",
        "Created",
        "Used",
        "Branch",
        "Status",
        "Merged",
    ]
    assert set(lines[1]) <= {"-", " "} and "---" in lines[1]
    # Every row's columns start at the same offsets as the header's.
    header_cols = [
        lines[0].index(h)
        for h in ("Project", "ID", "Created", "Used", "Branch", "Status", "Merged")
    ]
    info = infos[0]
    row_cols = [
        lines[2].index(c)
        for c in (
            info.project,
            info.id,
            info.created,
            info.last_used,
            info.branch,
            info.status,
            info.merged,
        )
    ]
    assert row_cols == header_cols


def test_format_table_with_no_rows():
    table = format_sandbox_table([])

    assert table.splitlines()[0].split() == [
        "Project",
        "ID",
        "Created",
        "Used",
        "Branch",
        "Status",
        "Merged",
    ]


def test_cmd_list_prints_table(project_with_sandbox, capsys):
    rc = cli.cmd_list()

    assert rc == 0
    out = capsys.readouterr().out
    assert "Project" in out and "ID" in out and "Branch" in out and "Status" in out
    assert "Created" in out
    assert "Used" in out and "Merged" in out
    assert "[clean]" in out


def test_cmd_list_empty(fake_home, capsys):
    assert cli.cmd_list() == 0
    assert "No sandboxes" in capsys.readouterr().out


# --- clean: strict checks ----------------------------------------------------------


def test_clean_refuses_dirty_sandbox(project_with_sandbox):
    _, sandbox = project_with_sandbox
    (sandbox / "code.py").write_text("dirty\n")

    with pytest.raises(CleanError) as excinfo:
        clean_sandbox(sandbox.name)

    assert "uncommitted changes" in str(excinfo.value)
    assert "code.py" in str(excinfo.value)
    assert sandbox.is_dir()  # nothing deleted


def test_clean_refuses_unpushed_branch(project_with_sandbox):
    """A fresh sandbox never had its branch pushed: deletion must be refused."""
    _, sandbox = project_with_sandbox

    with pytest.raises(CleanError) as excinfo:
        clean_sandbox(sandbox.name)

    assert "not fully pushed" in str(excinfo.value)
    assert "unpushed commit" in str(excinfo.value)
    assert sandbox.is_dir()


def test_clean_refuses_after_local_commit(project_with_sandbox):
    _, sandbox = project_with_sandbox
    _push_branch(sandbox)
    (sandbox / "code.py").write_text("print('v2')\n")
    _commit_all(sandbox, "local work")

    with pytest.raises(CleanError) as excinfo:
        clean_sandbox(sandbox.name)

    assert "1 unpushed commit" in str(excinfo.value)
    assert sandbox.is_dir()


def test_clean_accepts_pushed_clean_sandbox(project_with_sandbox, monkeypatch):
    _, sandbox = project_with_sandbox
    _push_branch(sandbox)
    monkeypatch.setattr(registry_mod, "_default_clean_confirm", lambda p: True)

    rc = clean_sandbox(sandbox.name)

    assert rc == 0
    assert not sandbox.exists()


def test_clean_confirmation_typed_yes_only(project_with_sandbox, monkeypatch):
    """--force still requires literally typing 'yes' (case/whitespace tolerated)."""
    _, sandbox = project_with_sandbox
    _push_branch(sandbox)
    (sandbox / "code.py").write_text("dirty\n")  # checks bypassed by --force

    # Anything but 'yes' aborts and keeps the sandbox.
    for answer in ("y\n", "\n", "no\n"):
        monkeypatch.setattr(sys, "stdin", io.StringIO(answer))
        assert clean_sandbox(sandbox.name, force=True) == 1
        assert sandbox.is_dir()

    # Exactly 'yes' deletes.
    monkeypatch.setattr(sys, "stdin", io.StringIO("  YES \n"))
    assert clean_sandbox(sandbox.name, force=True) == 0
    assert not sandbox.exists()


def test_clean_abort_keeps_sandbox(project_with_sandbox, monkeypatch, capsys):
    _, sandbox = project_with_sandbox
    _push_branch(sandbox)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))

    rc = clean_sandbox(sandbox.name)

    assert rc == 1
    assert sandbox.is_dir()
    assert "Aborted" in capsys.readouterr().out


# --- clean: input validation --------------------------------------------------------


def test_clean_sandbox_not_found(fake_home):
    with pytest.raises(CleanError, match="sandbox not found"):
        clean_sandbox("nosuchproj_20260101_000000")


def test_clean_invalid_name(fake_home):
    with pytest.raises(CleanError, match="invalid sandbox name"):
        clean_sandbox("just-a-name")


# --- cli wiring ----------------------------------------------------------------------


def test_cmd_clean_routes_and_reports_errors(monkeypatch, capsys):
    from airlock.registry import SandboxInfo

    dummy = SandboxInfo(
        "proj_20260101_000000", "proj", "20260101_000000", "sandbox/20260101_000000", "[clean]"
    )
    monkeypatch.setattr(cli, "resolve_sandbox", lambda arg, **kw: dummy)
    calls = {}

    def fake_clean(name, force=False):
        calls["args"] = (name, force)
        if force:
            return 0
        raise CleanError("refused: simulated")

    monkeypatch.setattr(cli, "clean_sandbox", fake_clean)

    assert cli.cmd_clean("proj_20260101_000000") == 1
    assert "refused: simulated" in capsys.readouterr().err

    assert cli.cmd_clean("proj_20260101_000000", force=True) == 0
    assert calls["args"] == ("proj_20260101_000000", True)
