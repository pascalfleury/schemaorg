"""Non-UI Google Cloud App Engine subprocess client, preflight, and staging."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import os
from pathlib import Path
import shutil
import subprocess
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
    """Hardlink src to dst when on the same filesystem, falling back to copy2."""
    try:
        os.link(src, dst)
        return dst
    except OSError:
        return shutil.copy2(src, dst)


def deploy(
    target: AppEngineTarget,
    site_dir: Path,
    releases_src_dir: Path,
    version: str,
    migrate: bool,
    confirm_overwrite: Callable[[str], bool],
    run_cmd: CmdRunner = subprocess.run,
) -> bool:
    """Stage YAML + releases into site_dir, deploy via gcloud, and always clean up.

    releases_src_dir is the parent releases/ directory (e.g. data/releases).
    Returns True if deployed, False if aborted at the live-overwrite confirmation.
    """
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
    staged_releases = site.dir(Domain.RELEASE)
    src_releases = releases_src_dir.resolve()
    dst_releases = staged_releases.resolve()
    same_releases = src_releases == dst_releases
    if not same_releases:
        if src_releases.is_relative_to(
            dst_releases
        ) or dst_releases.is_relative_to(src_releases):
            raise ValueError(
                f"releases_src_dir ({src_releases}) must not overlap {dst_releases}"
            )
        if staged_releases.exists() or staged_releases.is_symlink():
            raise FileExistsError(
                f"Refusing to overwrite pre-existing {staged_releases}"
            )
    yaml_files = sorted(gcloud_dir.glob("*.yaml"))
    for yaml_file in yaml_files:
        dest = site.output_dir / yaml_file.name
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(f"Refusing to overwrite pre-existing {dest}")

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

    staged_yamls: list[Path] = []
    releases_staged = False
    try:
        for yaml_file in yaml_files:
            dest = site.output_dir / yaml_file.name
            shutil.copy2(yaml_file, dest)
            staged_yamls.append(dest)
        if not same_releases:
            releases_staged = True
            shutil.copytree(
                releases_src_dir, staged_releases, copy_function=_link_or_copy
            )

        _gcloud(
            "app",
            "deploy",
            "--no-promote",
            f"--version={ae_version}",
            target.yaml_file,
            cwd=str(site.output_dir),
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
    finally:
        for dest in staged_yamls:
            dest.unlink(missing_ok=True)
        if releases_staged and staged_releases.exists():
            shutil.rmtree(staged_releases)

    return True
