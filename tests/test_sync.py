"""Tests for airlock.sync: sync canon to consumer directories."""

import os
import sys
from pathlib import Path

import pytest

from airlock.sync import (
    AIRLOCK_DIR,
    CONFIG_FILE,
    SyncError,
    _expand_path,
    _should_exclude,
    _sync_directory,
    get_consumers,
    has_airlock_config,
    init_airlock_config,
    read_config,
    sync_to_consumers,
)


class TestConfigHelpers:
    """Tests for config file helpers."""

    def test_has_airlock_config_missing(self, tmp_path):
        assert not has_airlock_config(tmp_path)

    def test_has_airlock_config_exists(self, tmp_path):
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text("[consumers]\npaths = []\n")
        assert has_airlock_config(tmp_path)

    def test_read_config_missing(self, tmp_path):
        assert read_config(tmp_path) == {}

    def test_read_config_valid(self, tmp_path):
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text('[consumers]\npaths = ["~/test"]\n')
        result = read_config(tmp_path)
        assert result == {"consumers": {"paths": ["~/test"]}}

    def test_read_config_invalid_toml(self, tmp_path):
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text("invalid toml {{{")
        with pytest.raises(SyncError, match="Failed to read"):
            read_config(tmp_path)

    def test_get_consumers_empty(self, tmp_path):
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text("[consumers]\npaths = []\n")
        assert get_consumers(tmp_path) == []

    def test_get_consumers_with_paths(self, tmp_path):
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text(f'[consumers]\npaths = ["{tmp_path}/consumer1"]\n')
        consumers = get_consumers(tmp_path)
        assert len(consumers) == 1
        assert consumers[0] == (tmp_path / "consumer1").resolve()

    def test_get_consumers_expands_tilde(self, tmp_path, monkeypatch):
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text('[consumers]\npaths = ["~/test/path"]\n')
        
        home = tmp_path / "fakehome"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        
        consumers = get_consumers(tmp_path)
        assert len(consumers) == 1
        assert str(consumers[0]).startswith(str(home))

    def test_get_consumers_invalid_type(self, tmp_path):
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text('[consumers]\npaths = "not a list"\n')
        with pytest.raises(SyncError, match="must be a list"):
            get_consumers(tmp_path)


class TestInitConfig:
    """Tests for init_airlock_config."""

    def test_init_creates_config_non_interactive(self, tmp_path):
        result = init_airlock_config(tmp_path, interactive=False)
        assert result is True
        assert has_airlock_config(tmp_path)
        
        config = read_config(tmp_path)
        assert "consumers" in config
        assert config["consumers"]["paths"] == []

    def test_init_idempotent(self, tmp_path):
        init_airlock_config(tmp_path, interactive=False)
        config_path = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        original_content = config_path.read_text()
        
        # Modify the config
        config_path.write_text('[consumers]\npaths = ["modified"]\n')
        
        # Init again should not overwrite
        result = init_airlock_config(tmp_path, interactive=False)
        assert result is True
        assert config_path.read_text() == '[consumers]\npaths = ["modified"]\n'

    def test_init_interactive_confirm(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sys.stdin, "readline", lambda: "y\n")
        result = init_airlock_config(tmp_path, interactive=True)
        assert result is True
        assert has_airlock_config(tmp_path)

    def test_init_interactive_abort(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sys.stdin, "readline", lambda: "n\n")
        result = init_airlock_config(tmp_path, interactive=True)
        assert result is False
        assert not has_airlock_config(tmp_path)


class TestShouldExclude:
    """Tests for _should_exclude."""

    def test_excludes_git(self):
        assert _should_exclude(".git")

    def test_excludes_airlock(self):
        assert _should_exclude(".airlock")

    def test_excludes_venv(self):
        assert _should_exclude(".venv")
        assert _should_exclude("venv")

    def test_excludes_pycache(self):
        assert _should_exclude("__pycache__")

    def test_excludes_pyc_files(self):
        assert _should_exclude("module.pyc")
        assert _should_exclude("test.pyo")

    def test_includes_normal_files(self):
        assert not _should_exclude("main.py")
        assert not _should_exclude("README.md")
        assert not _should_exclude("src")


class TestSyncDirectory:
    """Tests for _sync_directory."""

    def test_sync_empty_to_empty(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        
        copied, removed = _sync_directory(src, dst)
        assert copied == 0
        assert removed == 0

    def test_sync_copies_files(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        
        (src / "file1.py").write_text("print(1)")
        (src / "file2.txt").write_text("hello")
        
        copied, removed = _sync_directory(src, dst)
        assert copied == 2
        assert removed == 0
        assert (dst / "file1.py").read_text() == "print(1)"
        assert (dst / "file2.txt").read_text() == "hello"

    def test_sync_copies_nested(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        
        (src / "sub" / "deep").mkdir(parents=True)
        (src / "sub" / "deep" / "file.py").write_text("nested")
        
        copied, removed = _sync_directory(src, dst)
        assert copied == 1
        assert (dst / "sub" / "deep" / "file.py").read_text() == "nested"

    def test_sync_excludes_git(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        
        (src / ".git").mkdir()
        (src / ".git" / "config").write_text("git config")
        (src / "main.py").write_text("code")
        
        copied, removed = _sync_directory(src, dst)
        assert copied == 1
        assert (dst / "main.py").exists()
        assert not (dst / ".git").exists()

    def test_sync_excludes_pycache(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        
        (src / "__pycache__").mkdir()
        (src / "__pycache__" / "module.cpython-312.pyc").write_bytes(b"bytecode")
        (src / "module.py").write_text("code")
        
        copied, removed = _sync_directory(src, dst)
        assert copied == 1
        assert (dst / "module.py").exists()
        assert not (dst / "__pycache__").exists()

    def test_sync_removes_stale_files(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        
        (src / "keep.py").write_text("keep")
        (dst / "keep.py").write_text("old")
        (dst / "stale.py").write_text("remove me")
        
        copied, removed = _sync_directory(src, dst)
        assert copied == 1  # keep.py updated
        assert removed == 1  # stale.py removed
        assert (dst / "keep.py").exists()
        assert not (dst / "stale.py").exists()

    def test_sync_removes_empty_dirs(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        
        (dst / "empty_dir").mkdir(parents=True)
        (dst / "empty_dir" / "file.txt").write_text("remove")
        
        (src / "new.py").write_text("new")
        
        _sync_directory(src, dst)
        assert not (dst / "empty_dir").exists()

    def test_sync_dry_run(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        
        (src / "file.py").write_text("code")
        
        copied, removed = _sync_directory(src, dst, dry_run=True)
        assert copied == 1
        assert not (dst / "file.py").exists()

    def test_sync_skips_unchanged(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        
        (src / "file.py").write_text("code")
        (dst / "file.py").write_text("code")
        
        # Match mtime
        import shutil
        shutil.copy2(src / "file.py", dst / "file.py")
        
        copied, removed = _sync_directory(src, dst)
        assert copied == 0  # No changes needed


class TestSyncToConsumers:
    """Tests for sync_to_consumers command."""

    def test_sync_no_project_root(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
        rc = sync_to_consumers()
        assert rc == 1
        assert "Cannot detect project root" in capsys.readouterr().err

    def test_sync_no_config(self, tmp_path, monkeypatch, capsys):
        (tmp_path / ".git").mkdir()
        monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
        
        rc = sync_to_consumers()
        assert rc == 1
        assert "No .airlock/config.toml found" in capsys.readouterr().err

    def test_sync_no_consumers(self, tmp_path, monkeypatch, capsys):
        (tmp_path / ".git").mkdir()
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text("[consumers]\npaths = []\n")
        
        monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
        
        rc = sync_to_consumers()
        assert rc == 0
        assert "No consumers configured" in capsys.readouterr().err

    def test_sync_consumer_parent_missing(self, tmp_path, monkeypatch, capsys):
        (tmp_path / ".git").mkdir()
        config = tmp_path / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text(f'[consumers]\npaths = ["{tmp_path}/nonexistent/path"]\n')
        
        monkeypatch.setattr(Path, "cwd", lambda: tmp_path)
        
        rc = sync_to_consumers()
        assert rc == 1
        assert "Parent directory does not exist" in capsys.readouterr().err

    def test_sync_success(self, tmp_path, monkeypatch, capsys):
        # Setup canon
        canon = tmp_path / "canon"
        canon.mkdir()
        (canon / ".git").mkdir()
        (canon / "plugin.php").write_text("<?php // plugin")
        (canon / "src").mkdir()
        (canon / "src" / "class.php").write_text("<?php class X {}")
        
        # Setup consumer directory (parent must exist)
        consumer_parent = tmp_path / "consumer_parent"
        consumer_parent.mkdir()
        consumer = consumer_parent / "plugin"
        
        # Setup config
        config = canon / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text(f'[consumers]\npaths = ["{consumer}"]\n')
        
        monkeypatch.setattr(Path, "cwd", lambda: canon)
        
        rc = sync_to_consumers()
        assert rc == 0
        
        out = capsys.readouterr().out
        assert "Synced to 1 consumer(s)" in out
        
        # Verify files synced
        assert (consumer / "plugin.php").read_text() == "<?php // plugin"
        assert (consumer / "src" / "class.php").read_text() == "<?php class X {}"
        
        # Verify excluded dirs not synced
        assert not (consumer / ".git").exists()
        assert not (consumer / ".airlock").exists()

    def test_sync_multiple_consumers(self, tmp_path, monkeypatch, capsys):
        canon = tmp_path / "canon"
        canon.mkdir()
        (canon / ".git").mkdir()
        (canon / "file.py").write_text("code")
        
        # Two consumers
        c1_parent = tmp_path / "c1_parent"
        c1_parent.mkdir()
        c1 = c1_parent / "plugin"
        
        c2_parent = tmp_path / "c2_parent"
        c2_parent.mkdir()
        c2 = c2_parent / "plugin"
        
        config = canon / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text(f'[consumers]\npaths = ["{c1}", "{c2}"]\n')
        
        monkeypatch.setattr(Path, "cwd", lambda: canon)
        
        rc = sync_to_consumers()
        assert rc == 0
        assert "Synced to 2 consumer(s)" in capsys.readouterr().out
        
        assert (c1 / "file.py").exists()
        assert (c2 / "file.py").exists()

    def test_sync_dry_run(self, tmp_path, monkeypatch, capsys):
        canon = tmp_path / "canon"
        canon.mkdir()
        (canon / ".git").mkdir()
        (canon / "file.py").write_text("code")
        
        consumer_parent = tmp_path / "consumer_parent"
        consumer_parent.mkdir()
        consumer = consumer_parent / "plugin"
        
        config = canon / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text(f'[consumers]\npaths = ["{consumer}"]\n')
        
        monkeypatch.setattr(Path, "cwd", lambda: canon)
        
        rc = sync_to_consumers(dry_run=True)
        assert rc == 0
        assert "Dry run" in capsys.readouterr().out
        assert not consumer.exists()

    def test_sync_verbose(self, tmp_path, monkeypatch, capsys):
        canon = tmp_path / "canon"
        canon.mkdir()
        (canon / ".git").mkdir()
        (canon / "file.py").write_text("code")
        
        consumer_parent = tmp_path / "consumer_parent"
        consumer_parent.mkdir()
        consumer = consumer_parent / "plugin"
        
        config = canon / AIRLOCK_DIR / CONFIG_FILE
        config.parent.mkdir(parents=True)
        config.write_text(f'[consumers]\npaths = ["{consumer}"]\n')
        
        monkeypatch.setattr(Path, "cwd", lambda: canon)
        
        rc = sync_to_consumers(verbose=True)
        assert rc == 0
        out = capsys.readouterr().out
        assert "Syncing:" in out
        assert "file(s) copied" in out
