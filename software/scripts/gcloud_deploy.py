#!/usr/bin/env python3
"""Standalone CLI to deploy a built Schema.org static site to App Engine."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
import re
import subprocess
import sys

from rich.console import Console

from schemaorg import constants
from gcloud import (
    TARGETS,
    AppEngineTarget,
    CmdRunner,
    appengine_version_id,
    staging_target,
)
from gcloud.interactive import (
    deploy_interactive,
    prompt_target,
)
from schemaorg.layout import Domain, InputLayout, Releases

_YAML_NAME_RE: re.Pattern[str] = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*\.yaml", re.ASCII
)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="gcloud_deploy",
        description=(
            "Deploy an already-built Schema.org static site (software/site/) "
            "to Google Cloud App Engine."
        ),
    )
    parser.add_argument(
        "--prod",
        action="store_true",
        help="Allow deploying to production (schemaorgae / schemaorg.yaml).",
    )
    parser.add_argument(
        "-p",
        "--project",
        default=None,
        metavar="PROJECT",
        help=(
            "Target GCP project ID (default: prompt interactively, or "
            "schemaorgae when --prod is set)."
        ),
    )
    parser.add_argument(
        "-v",
        "--version",
        default=None,
        metavar="VERSION",
        help="App Engine version ID (default: current version from versions.json).",
    )
    parser.add_argument(
        "-y",
        "--yaml",
        default=None,
        metavar="FILE",
        help="Override App Engine YAML config filename under gcloud/.",
    )
    parser.add_argument(
        "--site-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Built site directory to deploy (default: <repo>/software/site).",
    )
    parser.add_argument(
        "--releases-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Releases directory to stage (default: <repo>/data/releases).",
    )
    parser.add_argument(
        "--no-migrate",
        action="store_true",
        help="Upload with --no-promote without prompting to migrate live traffic.",
    )
    ns = parser.parse_args(argv)
    if ns.version is not None:
        try:
            appengine_version_id(ns.version)
        except ValueError as exc:
            parser.error(f"--version: {exc}")
    if ns.yaml is not None and _YAML_NAME_RE.fullmatch(ns.yaml) is None:
        parser.error("--yaml must be a plain .yaml filename under gcloud/")

    if ns.project is not None:
        if ns.prod and ns.project.strip() == TARGETS["prod"].project:
            ns.target = TARGETS["prod"]
        else:
            try:
                ns.target = staging_target(ns.project)
            except ValueError as exc:
                parser.error(f"--project: {exc}")
    elif ns.prod:
        ns.target = TARGETS["prod"]
    else:
        ns.target = None

    if ns.target is not None and ns.yaml is not None:
        ns.target = replace(ns.target, yaml_file=ns.yaml)
    return ns


def run_cli(
    args: argparse.Namespace,
    *,
    repo_root: Path = constants.PROJECT_ROOT,
    console: Console | None = None,
    run_cmd: CmdRunner = subprocess.run,
) -> int:
    """Execute the standalone gcloud_deploy CLI."""
    out = console or Console(emoji=False)
    layout = InputLayout(repo_root)
    version = args.version or Releases(layout).current().number()
    site_dir = args.site_dir or (repo_root / Domain.SITE)
    releases_dir = args.releases_dir or layout.dir(Domain.RELEASE)

    try:
        target: AppEngineTarget | None = args.target
        if target is None:
            target = prompt_target(out, release_mode=args.prod)
            if target is None:
                out.print("[yellow]Skipped GCloud upload.[/yellow]")
                return 0
            if args.yaml is not None:
                target = replace(target, yaml_file=args.yaml)
        outcome = deploy_interactive(
            target,
            site_dir=site_dir,
            releases_src_dir=releases_dir,
            version=version,
            console=out,
            run_cmd=run_cmd,
            release_mode=args.prod,
            migrate=False if args.no_migrate else None,
            confirm_prod=True,
        )
        return outcome.returncode
    except EOFError:
        out.print("\n[yellow]Aborted (end of input).[/yellow]")
        return 1
    except KeyboardInterrupt:
        out.print("\n[yellow]Aborted (interrupted).[/yellow]")
        return 130


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    exit_code = run_cli(args)
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
