"""Non-UI Google Cloud App Engine subprocess client, preflight, and staging."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

from gcloud.targets import (
    KNOWN_PROJECTS,
    AppEngineTarget,
    appengine_version_id,
)
from schemaorg.layout import Domain, OutputLayout

CmdRunner = Callable[..., subprocess.CompletedProcess[str]]

_AUTH_ERROR_MARKERS: tuple[str, ...] = (
    "reauth",
    "auth login",
    "credential",
    "token",
    "unauthenticated",
    "invalid_grant",
)


class TrafficMigrationError(RuntimeError):
    """Raised when version upload succeeded but traffic migration failed."""


@dataclass(frozen=True)
class PreflightResult:
    """Result of a pre-release Google Cloud / App Engine readiness check."""

    ok: bool
    account: str | None = None
    error: str | None = None
    hint: str | None = None


def is_auth_error(detail: str) -> bool:
    """Return True when gcloud stderr/stdout suggests expired or missing auth."""
    lowered = detail.lower()
    return any(marker in lowered for marker in _AUTH_ERROR_MARKERS)


def _run_gcloud(
    args: Sequence[str],
    *,
    project: str | None = None,
    run_cmd: CmdRunner = subprocess.run,
    **kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    cmd = ["gcloud", *args, "--quiet"]
    if project is not None:
        cmd.extend(["--project", project])
    return run_cmd(
        cmd,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        **kwargs,
    )


def resolve_target_hostname(
    target: AppEngineTarget, run_cmd: CmdRunner
) -> AppEngineTarget:
    """Resolve regional defaultHostname for custom GCP projects; fall back on error."""
    if target.project in KNOWN_PROJECTS:
        return target
    try:
        proc = _run_gcloud(
            ("app", "describe", "--format=value(defaultHostname)"),
            project=target.project,
            run_cmd=run_cmd,
            capture_output=True,
            check=False,
        )
    except OSError:
        return target
    hostname = proc.stdout.strip() if proc.returncode == 0 else ""
    prefix = f"{target.project}."
    if not hostname.startswith(prefix) or len(hostname) <= len(prefix):
        return target
    return replace(
        target, url=f"https://{hostname}", appspot_domain=hostname[len(prefix) :]
    )


def preflight(
    target: AppEngineTarget,
    gcloud_dir: Path,
    run_cmd: CmdRunner = subprocess.run,
    *,
    project_flag: str = "--project",
) -> PreflightResult:
    """Verify local GCloud config, active CLI auth, and App Engine access for target."""
    if not (gcloud_dir / target.yaml_file).is_file():
        return PreflightResult(
            ok=False,
            error=f"GCloud config {target.yaml_file} not found in {gcloud_dir}.",
            hint="Verify software/gcloud/ configs before deploying.",
        )

    account: str | None = None
    try:
        auth_proc = _run_gcloud(
            [
                "auth",
                "list",
                "--filter=status:ACTIVE",
                "--format=value(account)",
            ],
            run_cmd=run_cmd,
            capture_output=True,
            check=False,
        )
        if auth_proc.returncode != 0:
            detail = (auth_proc.stderr or auth_proc.stdout).strip()
            return PreflightResult(
                ok=False,
                error=(
                    f"gcloud auth check failed (exit {auth_proc.returncode})"
                    + (f": {detail}" if detail else "")
                ),
                hint="Run: gcloud auth login",
            )
        accounts = [
            line.strip() for line in auth_proc.stdout.splitlines() if line.strip()
        ]
        if not accounts:
            return PreflightResult(
                ok=False,
                error="No active gcloud account configured.",
                hint="Run: gcloud auth login",
            )
        account = accounts[0]

        # Exercise a lightweight App Engine API call to confirm live (non-expired)
        # credentials and project permissions before the releaser invests time.
        probe_proc = _run_gcloud(
            [
                "app",
                "versions",
                "list",
                f"--service={target.service}",
                "--limit=1",
                "--format=value(version.id)",
            ],
            project=target.project,
            run_cmd=run_cmd,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        if isinstance(exc, FileNotFoundError):
            return PreflightResult(
                ok=False,
                account=account,
                error="'gcloud' CLI not found on PATH.",
                hint="Install the Google Cloud SDK and run: gcloud auth login",
            )
        return PreflightResult(
            ok=False,
            account=account,
            error=f"Failed to run 'gcloud': {exc}",
            hint="Check that 'gcloud' is executable on PATH.",
        )
    if probe_proc.returncode != 0:
        detail = (probe_proc.stderr or probe_proc.stdout).strip()
        if is_auth_error(detail):
            hint = f"Credentials expired or invalid for {account}. Run: gcloud auth login"
        elif not target.is_production:
            hint = (
                f"Check access to {target.project} for {account}, "
                f"or pass {project_flag} <project>."
            )
        else:
            hint = (
                f"Check App Engine permissions on {target.project} for {account} "
                "(or run: gcloud auth login)."
            )
        return PreflightResult(
            ok=False,
            account=account,
            error=(
                f"Cannot access App Engine on {target.project} as {account} "
                f"(exit {probe_proc.returncode})"
                + (f": {detail}" if detail else "")
            ),
            hint=hint,
        )

    return PreflightResult(ok=True, account=account)


def _link_or_copy(src: str, dst: str) -> str:
    """Hardlink src (resolving symlinks) to dst, falling back to copy2."""
    target = os.path.realpath(src) if os.path.islink(src) else src
    try:
        os.link(target, dst)
        return dst
    except OSError:
        return shutil.copy2(src, dst)


def _stage_tree(
    src: Path,
    dst: Path,
    _ancestors: frozenset[tuple[int, int]] = frozenset(),
) -> None:
    """Hardlink-or-copy directory tree src into dst with writable directories."""
    st = os.stat(src)
    key = (st.st_dev, st.st_ino)
    if key in _ancestors:
        raise ValueError(f"Symlink cycle detected at {src}")
    ancestors = _ancestors | {key}
    dst.mkdir(parents=True, exist_ok=True)
    for entry in sorted(src.iterdir()):
        target = dst / entry.name
        if entry.is_dir():
            _stage_tree(entry, target, ancestors)
        else:
            _link_or_copy(str(entry), str(target))


def _stage_deploy_tree(
    site_dir: Path,
    yaml_files: Sequence[Path],
    releases_src_dir: Path,
    stage_dir: Path,
) -> None:
    """Hardlink-or-copy site files, rendered YAMLs, and releases into stage_dir."""
    skip_names = {
        Domain.GCLOUD_SITE.value,
        Domain.RELEASE.value,
        ".gitkeep",
        *(p.name for p in yaml_files),
    }
    for entry in sorted(site_dir.iterdir()):
        if entry.name in skip_names:
            continue
        dest = stage_dir / entry.name
        if entry.is_dir():
            _stage_tree(entry, dest)
        else:
            _link_or_copy(str(entry), str(dest))
    for yaml_file in yaml_files:
        shutil.copy2(yaml_file, stage_dir / yaml_file.name)
    _stage_tree(releases_src_dir, stage_dir / Domain.RELEASE)


def _staging_temp_dir(
    site_dir: Path, releases_src_dir: Path
) -> tempfile.TemporaryDirectory[str]:
    """Create a staging TemporaryDirectory, preferring the releases filesystem."""
    rel_dev = os.stat(releases_src_dir).st_dev
    if os.stat(tempfile.gettempdir()).st_dev == rel_dev:
        return tempfile.TemporaryDirectory(prefix="sdo-gcloud-stage-")
    parent = (
        site_dir.parent
        if os.stat(site_dir.parent).st_dev == rel_dev
        else releases_src_dir.parent
    )
    try:
        return tempfile.TemporaryDirectory(
            prefix=".sdo-gcloud-stage-", dir=parent
        )
    except OSError:
        return tempfile.TemporaryDirectory(prefix="sdo-gcloud-stage-")


def deploy(
    target: AppEngineTarget,
    site_dir: Path,
    releases_src_dir: Path,
    version: str,
    migrate: bool,
    confirm_overwrite: Callable[[str], bool],
    run_cmd: CmdRunner = subprocess.run,
) -> bool:
    """Stage site + YAML + releases in an isolated temp dir, deploy, and clean up.

    site_dir is never mutated. releases_src_dir is the parent releases/ directory
    (e.g. data/releases). Returns True if deployed, False if aborted at the
    live-overwrite confirmation.
    """
    if not site_dir.is_dir():
        raise FileNotFoundError(f"Site directory not found at {site_dir}")
    site = OutputLayout(site_dir)
    gcloud_dir = site.dir(Domain.GCLOUD)
    if not (gcloud_dir / target.yaml_file).is_file():
        raise FileNotFoundError(
            f"GCloud config {target.yaml_file} not found in {gcloud_dir}"
        )
    if not releases_src_dir.is_dir():
        raise FileNotFoundError(
            f"Releases directory not found at {releases_src_dir}"
        )
    resolved_releases = releases_src_dir.resolve()
    if site.output_dir.is_relative_to(resolved_releases):
        raise ValueError(
            f"releases_src_dir ({resolved_releases}) must not contain "
            f"site_dir ({site.output_dir})"
        )
    yaml_files = sorted(gcloud_dir.glob("*.yaml"))
    ae_version = appengine_version_id(version)

    def _gcloud(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _run_gcloud(args, project=target.project, run_cmd=run_cmd, **kwargs)

    list_proc = _gcloud(
        "app",
        "versions",
        "list",
        "--hide-no-traffic",
        f"--service={target.service}",
        "--format=value(version.id)",
        capture_output=True,
        check=False,
    )
    if list_proc.returncode != 0:
        detail = (list_proc.stderr or list_proc.stdout).strip()
        raise RuntimeError(
            f"gcloud versions list failed for {target.project} "
            f"(exit {list_proc.returncode})"
            + (f": {detail}" if detail else "")
        )
    live_ids = {
        line.strip() for line in list_proc.stdout.splitlines() if line.strip()
    }
    if ae_version in live_ids and not confirm_overwrite(
        f"Version {ae_version} is already serving traffic on "
        f"{target.project}. Overwrite?"
    ):
        return False

    with _staging_temp_dir(site.output_dir, resolved_releases) as tmp:
        stage_dir = Path(tmp)
        _stage_deploy_tree(
            site.output_dir, yaml_files, resolved_releases, stage_dir
        )
        _gcloud(
            "app",
            "deploy",
            "--no-promote",
            f"--version={ae_version}",
            target.yaml_file,
            cwd=str(stage_dir),
            check=True,
        )

    if migrate:
        try:
            _gcloud(
                "app",
                "services",
                "set-traffic",
                target.service,
                f"--splits={ae_version}=1",
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise TrafficMigrationError(str(exc)) from exc

    return True
