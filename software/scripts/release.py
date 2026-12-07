#!/usr/bin/env python3
"""Guided interactive wizard for cutting and deploying a Schema.org release.

Runs against canonical repository paths (versions.json, software/pyproject.toml,
docs/releases.html, data/releases/<version>/, and software/site/) with
confirmation gates before mutating files, pushing to Git, or deploying to
Google App Engine.

Common usage:
    release                     # Interactive minor/major release wizard
    release --dry-run           # Preview changelog brief and plan without writes
    release --date 2026-11-20   # Override release date (default: today)
    release -j 1                # Run build and test steps sequentially
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import date, datetime
import logging
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import textwrap
from typing import TextIO

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.syntax import Syntax
from rich.table import Table

from schemaorg import constants
from schemaorg.executor import TaskExecutor
from schemaorg.layout import (
    Domain,
    InputLayout,
    checkDataDirectories,
)
from schemaorg.progress import (
    ProgressReporter,
    RichProgressReporter,
    configure_rich_logging,
)
from schemaorg.release.changelog import (
    ChangelogData,
    ReleaseChanges,
    render_changelog_brief,
    render_default_row,
)
from schemaorg.release.gcloud_deploy import (
    AppEngineTarget,
    TARGETS,
    appengine_version_id,
    deploy,
    version_url,
)
from schemaorg.release.git_repo import CmdRunner
from schemaorg.release.process import ReleaseProcess
from schemaorg.release.releases_html import validate_release_row
from schemaorg.version import VersionItem
from scripts.build import BuildOptions, run_build

EditorFn = Callable[[str], str]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="release",
        description=(
            f"Guided wizard to cut a {constants.SITENAME} release: selects minor/major "
            "bump, generates a three-group LLM changelog brief, builds and validates "
            "release artifacts, commits/tags/pushes after confirmation, and deploys."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run discovery, prompts, and summary without modifying files, git, or GCloud.",
    )
    parser.add_argument(
        "--date",
        default=date.today().isoformat(),
        metavar="YYYY-MM-DD",
        help="Release date in YYYY-MM-DD format (default: %(default)s).",
    )
    parser.add_argument(
        "-j", "--jobs",
        type=int,
        default=None,
        metavar="N",
        help="Parallel worker count for release/site builds (default: CPU count).",
    )
    ns = parser.parse_args(argv)
    try:
        ns.date = datetime.strptime(ns.date, "%Y-%m-%d").date().isoformat()
    except ValueError:
        parser.error("--date must be in YYYY-MM-DD format")
    if ns.jobs is not None and ns.jobs < 1:
        parser.error("--jobs must be >= 1")
    return ns


def _prompt_version_choice(
    current: VersionItem, console: Console, input_stream: TextIO | None
) -> tuple[str, str]:
    major, minor = current.parts
    minor_ver, major_ver = f"{major}.{minor + 1}", f"{major + 1}.0"
    console.print(
        Panel(
            textwrap.dedent(
                f"""\
                Current published release: [bold]{current.number()}[/bold] ({current.date()})

                  [bold cyan][1][/bold cyan] Minor bump -> [bold green]{minor_ver}[/bold green]
                  [bold cyan][2][/bold cyan] Major bump -> [bold green]{major_ver}[/bold green]"""
            ),
            title="Select Next Release Version",
            border_style="cyan",
        )
    )
    choice = Prompt.ask("Choice", choices=["1", "2"], console=console, stream=input_stream)
    return (minor_ver, "minor") if choice == "1" else (major_ver, "major")


def _edit_text_in_editor(row_path: Path, console: Console) -> str:
    editor = (os.environ.get("VISUAL") or os.environ.get("EDITOR") or "").strip()
    if not editor:
        console.print(
            "[yellow]Warning: neither $VISUAL nor $EDITOR is set; "
            "using starter changelog row unedited.[/yellow]"
        )
        return row_path.read_text(encoding="utf-8")
    cmd = shlex.split(editor)
    console.print(
        f"\nOpening starter [cyan]docs/releases.html[/cyan] <tr> entry in {editor} "
        f"({row_path}; paste LLM-summarized <tr> or edit directly)..."
    )
    subprocess.run([*cmd, str(row_path)], check=True)
    return row_path.read_text(encoding="utf-8")


def _format_commit_counts(changes: ReleaseChanges) -> str:
    return (
        f"{len(changes.schema_commits)} schema/data, "
        f"{len(changes.infra_commits)} infra/software, "
        f"{len(changes.other_commits)} other"
    )


def _render_release_summary(
    console: Console,
    data: ChangelogData,
    bump_kind: str,
    tag_name: str,
    ae_version: str,
    curated_row: str,
    release_dir_rel: str,
) -> None:
    diff = data.vocab_diff
    vocab_line = (
        f"+{len(diff.added)} added, -{len(diff.dropped)} dropped, "
        f"{diff.changed_count} changed"
        if diff is not None
        else "skipped"
    )
    ver = data.next_version
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold cyan")
    table.add_column()
    table.add_row("Version", f"{data.previous_version} -> [bold green]{ver}[/bold green] ({bump_kind})")
    table.add_row("Release date", data.release_date)
    table.add_row(
        "Baseline commit",
        f"{data.changes.baseline_sha} ({_format_commit_counts(data.changes)})",
    )
    table.add_row("Vocab delta", vocab_line)
    table.add_row("Git tag", tag_name)
    table.add_row("App Engine ID", ae_version)
    table.add_row(
        "Will update",
        "\n".join(
            f'- {path} (version = "{ver}")' if path.endswith("pyproject.toml") else f"- {path}"
            for path in ReleaseProcess.METADATA_FILES
        ),
    )
    table.add_row(
        "Will generate & verify",
        f"- {release_dir_rel}/\n"
        f"- Run unit tests + SHACL validation against {ver}\n"
        f"- software/site/ (full site targeting {ver})",
    )
    console.print()
    console.print(Panel(table, title="Release Summary", border_style="cyan"))
    console.print(
        Panel(
            Syntax(curated_row, "html", word_wrap=True),
            title="Changelog Preview",
            border_style="blue",
        )
    )


def _prompt_gcloud_targets(
    console: Console, input_stream: TextIO | None
) -> list[AppEngineTarget]:
    console.print()
    console.print(
        Panel(
            textwrap.dedent(
                f"""\
                  [bold cyan][1][/bold cyan] Staging then Prod (with QA pause)
                  [bold cyan][2][/bold cyan] Staging only ({TARGETS["staging"].url})
                  [bold cyan][3][/bold cyan] Prod only ({TARGETS["prod"].url})
                  [bold cyan][4][/bold cyan] Skip GCloud upload"""
            ),
            title="Select GCloud Deployment Target",
            border_style="cyan",
        )
    )
    choice = Prompt.ask("Target", choices=["1", "2", "3", "4"], console=console, stream=input_stream)
    return {
        "1": [TARGETS["staging"], TARGETS["prod"]],
        "2": [TARGETS["staging"]],
        "3": [TARGETS["prod"]],
        "4": [],
    }[choice]


def _deploy_to_gcloud(
    input_layout: InputLayout,
    new_version: str,
    ae_version: str,
    console: Console,
    input_stream: TextIO | None,
    run_cmd: CmdRunner,
) -> int:
    targets = _prompt_gcloud_targets(console, input_stream)
    if not targets:
        return 0
    migrate = Confirm.ask(
        "Migrate live traffic immediately after upload?",
        default=True, console=console, stream=input_stream,
    )
    site_dir = input_layout.root_dir / "software/site"
    deployed_url = ""
    for idx, gcloud_target in enumerate(targets):
        if idx > 0 and not Confirm.ask(
            f"Staging QA complete ({deployed_url}/docs/qa.html)? "
            f"Proceed to deploy {gcloud_target.url}?",
            default=False, console=console, stream=input_stream,
        ):
            console.print("[yellow]Stopped before production upload.[/yellow]")
            break
        try:
            deployed = deploy(
                target=gcloud_target,
                site_dir=site_dir,
                releases_src_dir=input_layout.dir(Domain.RELEASE),
                version=new_version,
                migrate=migrate,
                confirm_overwrite=lambda msg: Confirm.ask(
                    msg, default=False, console=console, stream=input_stream
                ),
                run_cmd=run_cmd,
            )
        except FileNotFoundError as exc:
            if exc.filename == "gcloud":
                console.print("[bold red]Error: 'gcloud' CLI not found on PATH.[/bold red]")
            else:
                console.print(f"[bold red]Deploy error:[/bold red] {exc}")
            return 1
        except (RuntimeError, subprocess.CalledProcessError) as exc:
            console.print(f"[bold red]Deploy failed:[/bold red] {exc}")
            return 1
        if not deployed:
            console.print(f"[yellow]Skipped deploy to {gcloud_target.project}.[/yellow]")
            break
        deployed_url = (
            gcloud_target.url
            if migrate
            else version_url(gcloud_target, new_version)
        )
        console.print(
            f"[bold green]Deployed {ae_version}[/bold green] to "
            f"{gcloud_target.project} ({deployed_url})."
        )
    return 0


def _commit_and_push_release(
    process: ReleaseProcess,
    new_version: str,
    tag_name: str,
    git_files: Sequence[str],
    console: Console,
    input_stream: TextIO | None,
) -> int:
    console.print()
    console.print(
        Panel(
            f"Files:  {', '.join(git_files)}\nCommit: Release {new_version}\nTag:    {tag_name}",
            title="Git Release Step",
            border_style="cyan",
        )
    )
    if not Confirm.ask(
        f"Commit and tag {tag_name} locally?",
        default=False, console=console, stream=input_stream,
    ):
        return 0
    try:
        process.commit_and_tag(new_version)
    except (ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Git step failed:[/bold red] {exc}")
        return 1
    if Confirm.ask(
        f"Push HEAD and {tag_name} to origin?",
        default=False, console=console, stream=input_stream,
    ):
        push_proc = process.push_release(new_version)
        if push_proc.returncode != 0:
            console.print(
                "[bold yellow]Warning: git push failed "
                "(local commit and tag are preserved):[/bold yellow]"
            )
            if push_proc.stderr:
                console.print(push_proc.stderr.strip(), markup=False)
            return 1
    else:
        console.print(
            f"[yellow]Local commit and tag {tag_name} created; push later with:[/yellow] "
            f"git push origin HEAD refs/tags/{tag_name}"
        )
    return 0


def run_release(
    repo_root: Path,
    dry_run: bool,
    release_date: str,
    progress: ProgressReporter,
    cpu_executor: TaskExecutor,
    console: Console | None = None,
    input_stream: TextIO | None = None,
    editor_fn: EditorFn | None = None,
    run_cmd: CmdRunner = subprocess.run,
) -> int:
    """Execute the guided Schema.org release flow against canonical repo paths."""
    out = console or Console()
    process = ReleaseProcess(repo_root, run_cmd=run_cmd)

    dirty = process.repo.dirty_tracked_files()
    if dirty:
        out.print("[bold red]Aborting: tracked working tree is not clean:[/bold red]")
        for line in dirty:
            out.print(f"  {line}", markup=False)
        return 1

    current = process.version_registry.current()
    new_version, bump_kind = _prompt_version_choice(current, out, input_stream)
    ae_version = appengine_version_id(new_version)
    tag_name = process.tag_name(new_version)
    try:
        process.check_target_available(new_version)
    except ValueError as exc:
        out.print(f"[bold red]Aborting: {exc}.[/bold red]")
        return 1

    changelog_data, skipped_note = process.prepare_changelog(
        new_version, release_date, progress
    )
    if skipped_note:
        out.print(f"[yellow]Note:[/yellow] skipping vocabulary diff ({skipped_note})")

    changes = changelog_data.changes
    brief_text = render_changelog_brief(changelog_data)
    release_dir_rel = process.release_dir_rel(new_version)
    git_files = process.release_files(new_version)
    with tempfile.TemporaryDirectory(prefix=f"sdo-release-{new_version}-") as tmp:
        work_dir = Path(tmp)
        brief_path = work_dir / "brief.md"
        brief_path.write_text(brief_text, encoding="utf-8")

        out.print(f"\n[bold]Wrote LLM-ready changelog brief to:[/bold] {brief_path}")
        out.print(
            f"Commits since [cyan]{changes.baseline_sha}[/cyan]: "
            f"{_format_commit_counts(changes)}"
        )
        if Confirm.ask(
            "Print changelog brief to terminal now?",
            default=False, console=out, stream=input_stream,
        ):
            # Print raw unwrapped text so it copy-pastes verbatim into an LLM.
            out.print()
            out.print(brief_text, markup=False, highlight=False, soft_wrap=True)

        starter_row = render_default_row(changelog_data)
        row_path = work_dir / "row.html"
        row_path.write_text(starter_row, encoding="utf-8")
        try:
            raw_row = (
                editor_fn(starter_row)
                if editor_fn is not None
                else _edit_text_in_editor(row_path, out)
            )
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            out.print(
                f"[bold red]Editor failed ({exc}); "
                "aborting before making any changes.[/bold red]"
            )
            return 1
        try:
            curated_row = validate_release_row(raw_row)
        except ValueError as exc:
            out.print(f"[bold red]Invalid changelog entry:[/bold red] {exc}")
            return 1

        # Pre-generation summary & confirmation gate (zero mutations before this point).
        _render_release_summary(
            out,
            changelog_data,
            bump_kind,
            tag_name,
            ae_version,
            curated_row,
            release_dir_rel,
        )
        if dry_run:
            out.print()
            out.print(
                Panel(
                    textwrap.dedent(
                        f"""\
                        Skipping writes, builds, git push, and GCloud upload.
                        Would run: git add {" ".join(git_files)}
                        Would run: git commit -m "Release {new_version}"
                        Would run: git tag -a {tag_name} -m "Release {new_version}"
                        Would run: git push origin HEAD refs/tags/{tag_name}
                        Would deploy software/site/ to GCloud as version {ae_version}"""
                    ),
                    title="Dry Run",
                    border_style="yellow",
                )
            )
            return 0

        if not Confirm.ask(
            "\nProceed with updating version and generating all release artifacts?",
            default=False, console=out, stream=input_stream,
        ):
            out.print("[yellow]Aborted before making any changes.[/yellow]")
            return 0

    process.apply_metadata(new_version, release_date, curated_row)

    build_rc = run_build(
        options=BuildOptions(
            schema=True,
            site=True,
            tests=True,
            validate=True,
            output_dir=None,
            version=new_version,
            clean=True,
            terms=(),
            pages=(),
            jobs=None,
        ),
        input_layout=process.input_layout,
        default_site_dir=repo_root / "software/site",
        tests_dir=repo_root / "software/tests",
        progress=progress,
        cpu_executor=cpu_executor,
        label=f"Releasing {constants.SITENAME} ({new_version})",
    )
    if build_rc:
        out.print(
            "[bold red]Build/verification failed; stopping before commit/deploy.[/bold red]"
        )
        out.print(
            "[yellow]Working tree has uncommitted release edits; run "
            f"'git checkout -- {' '.join(process.METADATA_FILES)} && "
            f"rm -rf {release_dir_rel}' to revert.[/yellow]"
        )
        return build_rc

    git_rc = _commit_and_push_release(
        process, new_version, tag_name, git_files, out, input_stream
    )
    if git_rc:
        return git_rc

    return _deploy_to_gcloud(
        process.input_layout, new_version, ae_version, out, input_stream, run_cmd
    )


def main(argv: Sequence[str] | None = None) -> None:
    console = Console()
    configure_rich_logging(console, level=logging.WARNING)
    args = parse_args(argv)
    checkDataDirectories()

    exit_code = run_release(
        repo_root=constants.PROJECT_ROOT,
        dry_run=args.dry_run,
        release_date=args.date,
        progress=RichProgressReporter(console=console),
        cpu_executor=TaskExecutor(args.jobs),
        console=console,
    )
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
