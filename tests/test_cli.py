"""Tests for airlock.cli: cmd_enter (real mode) and cmd_resume.

Subshell entry itself is covered by tests/test_shell.py.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

import airlock.cli as cli
from airlock.cli import cmd_enter
from airlock.sandbox import (
    SandboxMeta,
    create_sandbox,
    read_sandbox_meta,
    write_sandbox_meta,
)


def test_cmd_enter_creates_sandbox_and_prints_project(tmp_path, monkeypatch, capsys):
    project = tmp_path / "fakeproj"
    project.mkdir()
    (project / ".git").mkdir()
    (project / ".tool-versions").write_text("python 3.15.2\n")
    # Pre-create .airlock config to skip interactive prompt
    (project / ".airlock").mkdir()
    (project / ".airlock" / "config.toml").write_text("[consumers]\npaths = []\n")

    monkeypatch.setattr(Path, "cwd", lambda: project)

    fake_sandbox = tmp_path / "fakeproj_20260101_000000"
    fake_sandbox.mkdir()
    calls = []

    def fake_create_sandbox(root, name):
        calls.append((root, name))
        return fake_sandbox

    monkeypatch.setattr(cli, "create_sandbox", fake_create_sandbox)

    def fake_run(*args, **kwargs):
        calls.append(("subshell", kwargs.get("cwd"), kwargs.get("env")))
        return subprocess.CompletedProcess(args[0] if args else [], 0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    rc = cmd_enter(None)

    out = capsys.readouterr().out
    assert rc == 0
    assert f"[i] Project: {project.name}" in out
    assert f"[i] Sandbox: {fake_sandbox}" in out
    assert "[i] Entering subshell" in out
    assert "[i] Exited sandbox." in out

    assert len(calls) == 2
    assert calls[0] == (project.resolve(), project.name)
    subshell_cwd, subshell_env = calls[1][1], calls[1][2]
    assert subshell_cwd == fake_sandbox
    assert subshell_env["AIRLOCK_ACTIVE"] == "1"
    assert subshell_env["AIRLOCK_MAIN"] == str(project.resolve())
    assert subshell_env["PS1"] == f"(airlock:{project.name}) \\w $ "


@pytest.fixture
def resume_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("SHELL", "/bin/bash")
    return tmp_path


def _fake_sandbox(tmp_path, *, with_meta: bool = True):
    project = tmp_path / "fakeproj"
    project.mkdir()
    sandbox = tmp_path / "home" / "sandboxes" / "fakeproj_20260101_000000"
    (sandbox / ".git").mkdir(parents=True)
    if with_meta:
        write_sandbox_meta(
            sandbox,
            SandboxMeta(
                project="fakeproj",
                project_root=str(project),
                base_sha="abc1234",
                base_ref="main",
                created_at="2026-01-01T00:00:00+00:00",
                last_used_at="2026-01-01T00:00:00+00:00",
            ),
        )
    return project, sandbox


def _capture_subshell(monkeypatch):
    seen = {}
    real_run = subprocess.run

    def fake_run(*args, **kwargs):
        if "env" not in kwargs:  # registry git probes go to the real binary
            return real_run(*args, **kwargs)
        seen["cwd"] = kwargs["cwd"]
        seen["env"] = dict(kwargs["env"])
        return subprocess.CompletedProcess(args[0], 0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return seen


def test_cmd_resume_reenters_with_recorded_metadata(resume_env, monkeypatch, capsys):
    project, sandbox = _fake_sandbox(resume_env)
    seen = _capture_subshell(monkeypatch)

    assert cli.cmd_resume("20260101") == 0

    env = seen["env"]
    assert seen["cwd"] == sandbox
    assert env["AIRLOCK_ACTIVE"] == "1"
    assert env["AIRLOCK_MAIN"] == str(project)
    assert env["AIRLOCK_SANDBOX"] == "20260101_000000"
    assert env["AIRLOCK_BASE_SHA"] == "abc1234"
    assert env["AIRLOCK_BASE_REF"] == "main"
    assert env["PATH"].split(":", 1)[0].endswith("/airlock/bin")
    out = capsys.readouterr().out
    assert f"Resuming sandbox: {sandbox}" in out
    assert "[i] Exited sandbox." in out

    meta = read_sandbox_meta(sandbox)
    assert meta.last_used_at != "2026-01-01T00:00:00+00:00"


def test_cmd_resume_without_metadata_infers_main_from_cwd(resume_env, monkeypatch, capsys):
    project, sandbox = _fake_sandbox(resume_env, with_meta=False)
    (project / ".git").mkdir()
    monkeypatch.setattr(Path, "cwd", lambda: project)
    seen = _capture_subshell(monkeypatch)

    assert cli.cmd_resume("fakeproj_20260101") == 0

    assert seen["env"]["AIRLOCK_MAIN"] == str(project)
    assert seen["env"]["AIRLOCK_BASE_SHA"] == ""
    assert seen["env"]["AIRLOCK_BASE_REF"] == "HEAD"


def test_cmd_resume_without_metadata_or_project_warns(resume_env, monkeypatch, capsys):
    _project, _sandbox = _fake_sandbox(resume_env, with_meta=False)
    elsewhere = resume_env / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(Path, "cwd", lambda: elsewhere)
    seen = _capture_subshell(monkeypatch)

    assert cli.cmd_resume("fakeproj_20260101") == 0

    assert "AIRLOCK_MAIN" not in seen["env"]
    assert "No metadata" in capsys.readouterr().err


def test_cmd_resume_unknown_sandbox(resume_env, capsys):
    assert cli.cmd_resume("nope") == 1
    assert "no sandbox matches" in capsys.readouterr().err


def test_resume_cli_end_to_end(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    project = tmp_path / "resumeproj"
    project.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    (project / "f.txt").write_text("one\n")
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "-m", "base"],
        cwd=project,
        check=True,
    )
    expected_sha = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    sandbox = create_sandbox(project, project.name)
    stub = tmp_path / "stub-shell"
    stub.write_text(
        "#!/bin/sh\n"
        "printf 'main=%s\\nsha=%s\\nref=%s\\nid=%s\\ncwd=%s\\n' "
        '"$AIRLOCK_MAIN" "$AIRLOCK_BASE_SHA" "$AIRLOCK_BASE_REF" '
        '"$AIRLOCK_SANDBOX" "$(pwd)"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    env = dict(
        os.environ,
        HOME=str(home),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        SHELL=str(stub),
    )
    repo = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "-m", "airlock", "resume", sandbox.name],
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )

    assert proc.returncode == 0, proc.stderr
    assert f"main={project}" in proc.stdout
    assert f"sha={expected_sha}" in proc.stdout
    assert "ref=main" in proc.stdout
    assert f"id={sandbox.name[len(project.name) + 1:]}" in proc.stdout
    assert f"cwd={sandbox}" in proc.stdout
    assert "Resuming sandbox" in proc.stdout
