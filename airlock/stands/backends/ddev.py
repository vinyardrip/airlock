"""DDEV backend: a real PHP/CMS runtime per stand, driven through dpx.

Implements ROADMAP-STANDS.md §9 (Phase 3) and Phase 7 non-WordPress stacks.
Every DDEV interaction goes through the dpx wrapper (`dpx ddev <args> --here`),
except the one-time `ddev config` bootstrap — `dpx ddev --here` requires an
existing `.ddev/config.yaml`. `dpx new` is not used: it derives the DDEV
project name from the folder name, and DDEV rejects the stand id's underscore
(hostname validation), so the backend configures DDEV explicitly with a
DDEV-safe project name.

Project name: the stand id with underscores replaced by dashes —
deterministic, so teardown can recover it even when the working directory
is already gone.

URL uses DDEV's default `ddev.site` TLD, not dpx's `project_tld`: every
stand gets a fresh, never-seen hostname, and a custom TLD has no wildcard
DNS — DDEV would try to add an `/etc/hosts` entry per stand, which needs
interactive sudo. `*.ddev.site` is public wildcard DNS to 127.0.0.1.

Backend operations run with `DDEV_NONINTERACTIVE=true`: there is no TTY
here, so interactive fallbacks (hosts-file sudo, project pickers) must be
skipped by DDEV rather than attempted and fail.

For `project_type = "wordpress"` (the default), the WordPress install is
minimal on purpose (empty database, no plugins, no fixture). mu-plugins are
deployed only after `wp core install`: that command boots WordPress with
mu-plugins already loaded, and plugins that touch the database on boot
cannot survive the not-yet-installed tables. `wp config create` is not part
of the sequence: DDEV's WordPress project type generates `wp-config.php`
itself (`#ddev-generated`, loads `wp-config-ddev.php` with the container's DB
credentials).

Non-WordPress project types (`laravel`, `joomla`, `drupal*`, `typo3`, `php`,
`opencart`, `ocstore`) skip WordPress download/install and expose a `ddev` shim
(`ddev`, `composer`, `artisan`/`drush`/`typo3` are invoked via `ddev ...` or
directly via the `ddev` shim) plus copy `[source].path` into the stand.
`opencart`/`ocstore` map to `--project-type php`, matching `dpx`.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from airlock.stands.backends.base import run_interactive
from airlock.stands.backends.local import DEFAULT_EXCLUDES, LocalBackend
from airlock.stands.models import (
    BackendError,
    STAGING_ARTIFACTS_DIRNAME,
    StandInstance,
)
from airlock.stands.registry import artifacts_dir
from airlock.stands.runner import run_command

__all__ = ["DdevBackend", "ddev_project_type_for", "project_name_for"]

_PROJECT_TYPE_ALIASES = {
    "opencart": "php",
    "ocstore": "php",
}


def ddev_project_type_for(profile_type: str) -> str:
    """Map an airlock `[backend.ddev].project_type`/`cms` to DDEV's `--project-type`."""
    return _PROJECT_TYPE_ALIASES.get(profile_type, profile_type)

_WP_ADMIN_ARGS = (
    "--admin_user=admin",
    "--admin_password=admin",
    "--admin_email=admin@example.com",
    "--skip-email",
)


def project_name_for(stand_id: str) -> str:
    """DDEV-safe project name derived from a stand id (DDEV forbids '_')."""
    return stand_id.replace("_", "-")


class DdevBackend(LocalBackend):
    """DDEV stand (WordPress, Laravel, Joomla, Drupal, TYPO3, OpenCart/PHP)."""

    name = "ddev"

    def prepare(self) -> None:
        try:
            self.workdir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BackendError(
                f"cannot create stand working directory {self.workdir}: {exc}"
            ) from exc
        (self.workdir / "logs").mkdir(exist_ok=True)
        (self.workdir / "home").mkdir(exist_ok=True)
        (self.workdir / STAGING_ARTIFACTS_DIRNAME).mkdir(exist_ok=True)

        # Copy source before `ddev config` / `ddev start` for non-WordPress apps so
        # frameworks (`laravel`, `drupal*`, `typo3`, `joomla`, `php`) already have
        # their files and docroot on disk when DDEV boots. WordPress installs into
        # an empty docroot first, then overlays `[source]` and mu-plugins.
        is_wordpress = self.profile.ddev_project_type == "wordpress"
        if not is_wordpress and self.profile.source_path is not None:
            self._copy_source(self.profile.source_path)

        name = project_name_for(self.workdir.name)
        ddev_type = ddev_project_type_for(self.profile.ddev_project_type)
        docroot = self.profile.ddev_docroot
        if docroot:
            (self.workdir / docroot).mkdir(parents=True, exist_ok=True)
        config_args = [
            "config",
            "--project-name",
            name,
            "--project-type",
            ddev_type,
            "--docroot",
            docroot,
        ]
        if self.profile.ddev_php is not None:
            config_args += ["--php-version", self.profile.ddev_php]
        self._ddev(config_args, "ddev-config")
        self._dpx_ddev(["start"], "ddev-start")
        self._assert_workdir_writable()
        if is_wordpress:
            self._dpx_ddev(["wp", "core", "download"], "wp-core-download")
            # WordPress must be installed BEFORE mu-plugins are deployed: `wp
            # core install` boots WP with mu-plugins loaded, and plugins that
            # touch the database on boot fail on the empty tables of a
            # not-yet-installed site (observed with block-composer).
            url = self.url()
            self._dpx_ddev(
                ["wp", "core", "install", f"--url={url}", "--title=airlock-stand", *_WP_ADMIN_ARGS],
                "wp-core-install",
            )
            self._copy_mu_plugins()
            if self.profile.source_path is not None:
                self._copy_source(self.profile.source_path)
        self._write_shims()

    def start(self) -> None:
        # `prepare` already started the project; this re-ensures it (fast
        # when running, and dpx recovers a stale router TLS cert).
        self._dpx_ddev(["start"], "ddev-start")

    def stop(self, force: bool = False) -> None:
        if (self.workdir / ".ddev" / "config.yaml").is_file():
            self._delete_configured(force=force)
            return
        if not self.workdir.exists():
            # The workdir is gone but the project may still be registered
            # globally. dpx would show an interactive project picker without
            # --here, so delete by the derived name via ddev directly. The
            # log lands in the registry artifacts (the workdir is gone).
            self._delete_by_name(force=force)
        # Workdir exists but was never configured: nothing to tear down.

    def _delete_configured(self, *, force: bool) -> None:
        result = self._execute(self._dpx_cmd(["delete", "-Oy"]), "ddev-delete")
        self._check_delete(result, force=force)

    def _delete_by_name(self, *, force: bool) -> None:
        name = project_name_for(self.workdir.name)
        log = artifacts_dir(self.workdir.name) / "ddev-delete.log"
        result = run_command(
            ["ddev", "delete", "-Oy", name],
            cwd=self.workdir.parent,
            env=_op_env(),
            timeout=self.profile.timeout_seconds,
            log_path=log,
        )
        if result.exit_code == 0:
            return
        output = log.read_text(encoding="utf-8", errors="replace").lower()
        if "could not find project" in output:
            return  # never registered: nothing to clean
        self._check_delete(result, force=force, log=log)

    def _check_delete(self, result, *, force: bool, log: Path | None = None) -> None:
        if result.exit_code == 0 and not result.timed_out:
            return
        if not force:
            path = log or self._log_path("ddev-delete")
            detail = ""
            try:
                lines = [
                    line
                    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if line.strip()
                ]
                if lines:
                    detail = " | " + " | ".join(lines[-3:])
            except OSError:
                pass
            raise BackendError(
                f"ddev delete failed with exit code {result.exit_code} (log: {path}){detail}"
            )
        # Stuck backend: ddev could not remove the project (hung daemon,
        # removed workdir). Remove its containers directly, scoped by the
        # DDEV project label so nothing else on the machine is touched.
        self._force_remove_containers()

    def _force_remove_containers(self) -> None:
        name = project_name_for(self.workdir.name)
        log_dir = self.workdir / "logs"
        if not log_dir.is_dir():
            log_dir = artifacts_dir(self.workdir.name)
        label = f"com.ddev.site-name={name}"
        ps_log = log_dir / "docker-force-ps.log"
        ids_result = run_command(
            ["docker", "ps", "-aq", "--filter", f"label={label}"],
            cwd=self.workdir.parent if self.workdir.parent.exists() else Path.cwd(),
            env=_op_env(),
            timeout=60,
            log_path=ps_log,
        )
        if ids_result.exit_code != 0:
            raise BackendError(
                f"docker ps failed with exit code {ids_result.exit_code} (log: {ps_log})"
            )
        ids = [
            line.strip()
            for line in ps_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if ids:
            rm_log = log_dir / "docker-force-rm.log"
            rm = run_command(
                ["docker", "rm", "-f", *ids],
                cwd=ps_log.parent,
                env=_op_env(),
                timeout=120,
                log_path=rm_log,
            )
            if rm.exit_code != 0:
                raise BackendError(
                    f"docker rm failed with exit code {rm.exit_code} (log: {rm_log})"
                )
        self._force_remove_volumes(name, log_dir)

    def _force_remove_volumes(self, name: str, log_dir: Path) -> None:
        label = f"com.ddev.site-name={name}"
        ps_log = log_dir / "docker-force-volume-ps.log"
        result = run_command(
            ["docker", "volume", "ls", "-q", "--filter", f"label={label}"],
            cwd=log_dir,
            env=_op_env(),
            timeout=60,
            log_path=ps_log,
        )
        if result.exit_code != 0:
            return  # volumes are best-effort; containers are the hard part
        volumes = [
            line.strip()
            for line in ps_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if not volumes:
            return
        rm_log = log_dir / "docker-force-volume-rm.log"
        rm = run_command(
            ["docker", "volume", "rm", *volumes],
            cwd=log_dir,
            env=_op_env(),
            timeout=120,
            log_path=rm_log,
        )
        if rm.exit_code != 0:
            raise BackendError(
                f"docker volume rm failed with exit code {rm.exit_code} (log: {rm_log})"
            )

    def shell(self, instance: StandInstance) -> int:
        """Open a shell in the DDEV web container (dpx/ddev ssh).

        DDEV needs the invocation environment (HOME for ~/.ddev, Docker
        credentials), so this deliberately does not use the test-command
        allowlist. The session lands in the project's docroot.
        """
        return run_interactive(self._dpx_cmd(["ssh"]), cwd=self.workdir, env=_op_env())

    def url(self) -> str | None:
        url = self._describe_url()
        return url or self._derived_url()

    def dump_database(self, target: Path) -> None:
        """Export the stand database to `target` (host path). Best effort."""
        relative = "logs/airlock-db-dump.sql"
        dump = self.workdir / relative
        if self.profile.ddev_project_type == "wordpress":
            result = self._execute(
                self._dpx_cmd(["wp", "db", "export", relative]), "wp-db-export"
            )
            if result.exit_code != 0 or not dump.is_file():
                raise BackendError(
                    f"wp db export failed with exit code {result.exit_code} "
                    f"(log: {self._log_path('wp-db-export')})"
                )
        else:
            result = self._execute(
                self._dpx_cmd(["export-db", "--compression=none", "--file", relative]),
                "ddev-db-export",
            )
            if result.exit_code != 0 or not dump.is_file():
                raise BackendError(
                    f"ddev export-db failed with exit code {result.exit_code} "
                    f"(log: {self._log_path('ddev-db-export')})"
                )
        shutil.copyfile(dump, target)
        dump.unlink(missing_ok=True)

    # --- internals -----------------------------------------------------------

    def _assert_workdir_writable(self) -> None:
        """Fail fast when the container cannot write to the bind-mounted workdir.

        DDEV runs WordPress as the invoking user inside the web container.
        Some Docker setups show the work root to the container with another
        owner (rootless daemons, daemons in a different mount namespace), and
        then every `wp` write fails late with a generic "not writable" error.
        Checking right after `start` keeps the diagnosis and the remedy next
        to the failure.
        """
        result = self._execute(
            self._dpx_cmd(["exec", "sh", "-c", "test -w ."]), "ddev-write-check"
        )
        if result.exit_code == 0 and not result.timed_out:
            return
        raise BackendError(
            f"the DDEV container cannot write to the stand workdir {self.workdir}; "
            "the Docker daemon may see the stand work root with a different owner. "
            "Use a work root under your home directory, for example "
            "AIRLOCK_STAND_ROOT=$HOME/.cache/airlock/stands (the default). "
            f"(log: {self._log_path('ddev-write-check')})"
        )

    def _dpx_cmd(self, ddev_args: list[str]) -> list[str]:
        return ["dpx", "ddev", *ddev_args, "--here"]

    def _log_path(self, slug: str) -> Path:
        return self.workdir / "logs" / f"{slug}.log"

    def _dpx_ddev(self, ddev_args: list[str], slug: str) -> None:
        self._check_step(slug, self._execute(self._dpx_cmd(ddev_args), slug))

    def _ddev(self, ddev_args: list[str], slug: str) -> None:
        self._check_step(slug, self._execute(["ddev", *ddev_args], slug))

    def _check_step(self, slug: str, result) -> None:
        if result.exit_code == 0 and not result.timed_out:
            return
        log = self._log_path(slug)
        detail = ""
        try:
            lines = [
                line for line in log.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if line.strip()
            ]
            if lines:
                detail = " | " + " | ".join(lines[-3:])
        except OSError:
            pass
        raise BackendError(
            f"{slug} {'timed out' if result.timed_out else 'failed'} with "
            f"exit code {result.exit_code} (log: {log}){detail}"
        )

    def _execute(self, cmd: list[str], slug: str):
        # Backend operations inherit the full environment: dpx/ddev need
        # HOME (~/.ddev), docker credentials and PATH overrides of the
        # invocation shell. Only the *test command* gets the allowlist.
        # DDEV_NONINTERACTIVE keeps DDEV from attempting interactive
        # fallbacks (hosts-file sudo) that cannot work without a TTY.
        return run_command(
            cmd,
            cwd=self.workdir,
            env=_op_env(),
            timeout=self.profile.timeout_seconds,
            log_path=self._log_path(slug),
        )

    def _copy_mu_plugins(self) -> None:
        """Deploy `[source].plugins` as must-use plugins (mu-plugin convention).

        Each plugin repo deploys in two pieces (block-composer/README.md,
        furniture-constructor/README.md §12.1, cfs_next/DEPLOY.md): the
        payload — the repo's inner `<name>/` directory when present, else
        the repo root — goes to `wp-content/mu-plugins/<name>/`, and the
        entry-point loader (a root `*loader*.php` or a file named after the
        repo) goes straight into `mu-plugins/` — WordPress only autoloads
        that level. Copying the whole repo instead would shift every
        loader's `__DIR__`-relative require one level too deep. Other root
        files (cfs_next's root `cfs.php`) stay wherever they are: its
        loader requires it from the deployed payload, and a second autoload
        would declare the class twice. Copies, never symlinks (§6).
        """
        mu_dir = self.workdir / "wp-content" / "mu-plugins"
        try:
            mu_dir.mkdir(parents=True, exist_ok=True)
            ignore = shutil.ignore_patterns(*DEFAULT_EXCLUDES)
            for plugin in self.profile.source_plugins:
                if not plugin.is_dir():
                    raise BackendError(
                        f"source.plugins entry does not exist or is not a directory: {plugin}"
                    )
                payload = plugin / plugin.name
                if not payload.is_dir():
                    payload = plugin  # repo root is the payload (cfs_next)
                shutil.copytree(payload, mu_dir / plugin.name, ignore=ignore, dirs_exist_ok=True)
                for loader in self._autoload_entries(plugin):
                    shutil.copyfile(loader, mu_dir / loader.name)
        except (OSError, shutil.Error) as exc:
            raise BackendError(f"cannot copy mu-plugins into the stand: {exc}") from exc

    @staticmethod
    def _autoload_entries(plugin: Path) -> list[Path]:
        return [
            php
            for php in sorted(plugin.glob("*.php"))
            if php.stem == plugin.name or "loader" in php.stem
        ]

    def _write_shims(self) -> None:
        bin_dir = self.workdir / "bin"
        bin_dir.mkdir(exist_ok=True)
        real_home = _shell_quote(Path.home())

        # Strip `<workdir>/bin` from PATH before invoking `dpx`, because `dpx`
        # calls `ddev` via PATH — leaving `<workdir>/bin` at the front of PATH
        # would make the `ddev` shim recurse into itself forever.
        strip_bin = (
            'bin_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'cleaned_path=""\n'
            'IFS=: read -ra _airlock_path <<< "${PATH:-}"\n'
            'for _p in "${_airlock_path[@]}"; do\n'
            '  [[ "$_p" == "$bin_dir" ]] && continue\n'
            '  cleaned_path="${cleaned_path:+${cleaned_path}:}${_p}"\n'
            'done\n'
        )

        # `ddev` shim works for every DDEV project type so test/seed commands can
        # invoke `ddev exec ...`, `ddev composer ...`, `ddev artisan ...`, etc.
        # without losing ~/.ddev or Docker config under the stand-local HOME.
        ddev_shim = bin_dir / "ddev"
        ddev_shim.write_text(
            f"#!/usr/bin/env bash\n{strip_bin}"
            f"exec env PATH=\"$cleaned_path\" HOME={real_home} "
            "DDEV_NONINTERACTIVE=true dpx ddev \"$@\" --here\n",
            encoding="utf-8",
        )
        ddev_shim.chmod(0o755)

        if self.profile.ddev_project_type == "wordpress":
            wp_shim = bin_dir / "wp"
            wp_shim.write_text(
                f"#!/usr/bin/env bash\n{strip_bin}"
                f"exec env PATH=\"$cleaned_path\" HOME={real_home} "
                "DDEV_NONINTERACTIVE=true dpx ddev wp \"$@\" --here\n",
                encoding="utf-8",
            )
            wp_shim.chmod(0o755)

    def _describe_url(self) -> str | None:
        log = self._log_path("ddev-describe")
        result = self._execute(self._dpx_cmd(["describe", "-j"]), "ddev-describe")
        if result.exit_code != 0:
            return None
        try:
            data = json.loads(log.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        raw = data.get("raw")
        if isinstance(raw, dict) and isinstance(raw.get("primary_url"), str):
            return raw["primary_url"]
        if isinstance(data.get("primary_url"), str):
            return data["primary_url"]
        return None

    def _derived_url(self) -> str:
        return f"https://{project_name_for(self.workdir.name)}.ddev.site"


def _op_env() -> dict[str, str]:
    return {**os.environ, "DDEV_NONINTERACTIVE": "true"}


def _shell_quote(path: Path) -> str:
    return "'" + str(path).replace("'", "'\\''") + "'"
