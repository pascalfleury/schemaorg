"""Interactive Rich prompts and deployment flows for Google Cloud App Engine."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.text import Text

from gcloud.client import (
    CmdRunner,
    TrafficMigrationError,
    deploy,
    is_auth_error,
    preflight,
    resolve_target_hostname,
)
from gcloud.targets import (
    TARGETS,
    AppEngineTarget,
    appengine_version_id,
    migrate_command,
    staging_target,
    version_url,
)
from schemaorg.layout import Domain, OutputLayout
from schemaorg.version import NEXT_VERSION


@dataclass(frozen=True)
class DeployOutcome:
    """Outcome of an interactive App Engine deployment step."""

    returncode: int = 0
    deployed: bool = False
    live: bool = False
    is_production: bool = False
    url: str | None = None


def _read_built_site_version(site_dir: Path) -> str | None:
    """Return schemaorgversion from site_dir/docs/jsoncounts.json, if readable."""
    counts_path = OutputLayout(site_dir).file(Domain.DOCS, "jsoncounts.json")
    if not counts_path.is_file():
        return None
    try:
        data = json.loads(counts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ver = data.get("schemaorgversion") if isinstance(data, dict) else None
    return str(ver).strip() or None if ver is not None else None


def _built_version_matches(built_version: str, ae_version: str) -> bool:
    try:
        return appengine_version_id(built_version) == ae_version
    except ValueError:
        return False


def preflight_interactive(
    target: AppEngineTarget,
    gcloud_dir: Path,
    console: Console,
    run_cmd: CmdRunner = subprocess.run,
    *,
    project_flag: str = "--project",
) -> bool:
    """Run GCloud preflight, offering retry/continue/abort if it fails."""
    while True:
        result = preflight(
            target,
            gcloud_dir=gcloud_dir,
            run_cmd=run_cmd,
            project_flag=project_flag,
        )
        if result.ok:
            resolved = resolve_target_hostname(target, run_cmd)
            console.print(
                f"[green]GCloud preflight OK:[/green] "
                f"{escape(result.account or '')} -> "
                f"{escape(resolved.project)} ({escape(resolved.url)})",
                soft_wrap=True,
            )
            return True

        lines = [result.error or "GCloud preflight failed."]
        if result.hint:
            lines.append(f"Hint: {result.hint}")
        console.print(
            Panel(
                Text("\n".join(lines)),
                title="GCloud Preflight Failed",
                border_style="red",
            )
        )
        choice = Prompt.ask(
            Text(
                "GCloud preflight failed ([r]etry / [c]ontinue without GCloud check / [a]bort)"
            ),
            choices=["r", "c", "a"],
            case_sensitive=False,
            console=console,
        )
        if choice == "r":
            continue
        if choice == "c":
            console.print(
                "[yellow]Continuing without GCloud preflight verification.[/yellow]"
            )
            return True
        return False


def prompt_staging_target(
    default: AppEngineTarget, console: Console
) -> AppEngineTarget:
    """Interactively prompt for a staging GCP project, defaulting to default."""
    while True:
        raw = Prompt.ask(
            Text("Staging GCP project"),
            default=default.project,
            console=console,
        )
        if not raw or raw == default.project:
            return default
        try:
            return staging_target(raw)
        except ValueError as exc:
            console.print(
                f"[bold red]Invalid staging project:[/bold red] {escape(str(exc))}"
            )


def prompt_target(
    console: Console,
    *,
    release_mode: bool,
    default_staging: AppEngineTarget = TARGETS["staging"],
) -> AppEngineTarget | None:
    """Prompt the user to pick a GCloud App Engine target or skip upload."""
    options: list[tuple[str, str]] = (
        [(f"Prod ({TARGETS['prod'].url})", "prod")] if release_mode else []
    )
    options.extend([
        (f"Staging ({escape(default_staging.project)}, editable)", "staging"),
        ("Skip GCloud upload", "skip"),
    ])
    body = "\n".join(
        f"  [bold cyan][{idx}][/bold cyan] {label}"
        for idx, (label, _) in enumerate(options, 1)
    )
    console.print()
    console.print(
        Panel(body, title="Select GCloud Deployment Target", border_style="cyan")
    )
    choices = [str(i) for i in range(1, len(options) + 1)]
    choice = Prompt.ask("Target", choices=choices, default="1", console=console)
    picked = options[int(choice) - 1][1]
    if picked == "prod":
        return TARGETS["prod"]
    if picked == "staging":
        return prompt_staging_target(default_staging, console)
    return None


def _print_not_live_hint(
    console: Console,
    target: AppEngineTarget,
    ae_version: str,
    preview_url: str,
    *,
    header: str,
    action_label: str,
) -> None:
    console.print(
        f"[yellow]{escape(header)}[/yellow]\n"
        f"  QA: {escape(preview_url)}/docs/qa.html\n"
        f"[yellow]{escape(action_label)}[/yellow]\n"
        f"  {escape(migrate_command(target, ae_version))}",
        soft_wrap=True,
    )


def deploy_interactive(
    target: AppEngineTarget,
    site_dir: Path,
    releases_src_dir: Path,
    version: str,
    console: Console,
    run_cmd: CmdRunner = subprocess.run,
    *,
    release_mode: bool = False,
    migrate: bool | None = None,
    confirm_prod: bool = False,
) -> DeployOutcome:
    """Interactively deploy a built site to an App Engine target."""
    if target.is_production and not release_mode:
        raise RuntimeError(
            f"Refusing to deploy to production GCP project {target.project!r} "
            "without --release/--prod"
        )
    ae_version = appengine_version_id(version)
    built_version = _read_built_site_version(site_dir)
    if built_version == NEXT_VERSION and target.is_production:
        console.print(
            f"[bold red]Aborting: {escape(str(site_dir))} was built for unreleased "
            f"'{NEXT_VERSION}'; refusing to deploy to production "
            f"{escape(target.project)}. Run 'build_site --version latest' first.[/bold red]",
            soft_wrap=True,
        )
        return DeployOutcome(returncode=1, is_production=True)
    if built_version is not None and not _built_version_matches(
        built_version, ae_version
    ):
        console.print(
            f"[yellow]Warning: {escape(str(site_dir))} was built for version "
            f"{escape(built_version)}, deploying as {escape(ae_version)}.[/yellow]",
            soft_wrap=True,
        )
    if confirm_prod and target.is_production:
        built_label = built_version or "unknown"
        if not Confirm.ask(
            Text(
                f"Deploy {site_dir} (built: {built_label}) to PRODUCTION "
                f"{target.project} as {ae_version} using {target.yaml_file}?"
            ),
            console=console,
        ):
            console.print(
                f"[yellow]Skipped deploy to {escape(target.project)}.[/yellow]"
            )
            return DeployOutcome(returncode=0, is_production=True)
    resolved: AppEngineTarget | None = None
    if migrate is None:
        resolved = resolve_target_hostname(target, run_cmd)
        preview_url = version_url(resolved, version)
        migrate_prompt = (
            f"Switch LIVE {resolved.url} to {ae_version} immediately after upload? "
            f"(No = preview only at {preview_url})"
            if resolved.is_production
            else f"Point {resolved.url} to {ae_version} after upload? "
            f"(No = preview only at {preview_url})"
        )
        do_migrate = Confirm.ask(Text(migrate_prompt), console=console)
    else:
        do_migrate = migrate
    retried = False
    while True:
        try:
            deployed = deploy(
                target=target,
                site_dir=site_dir,
                releases_src_dir=releases_src_dir,
                version=version,
                migrate=do_migrate,
                confirm_overwrite=lambda msg: Confirm.ask(
                    Text(msg), console=console
                ),
                run_cmd=run_cmd,
            )
            break
        except TrafficMigrationError as exc:
            if resolved is None or retried:
                resolved = resolve_target_hostname(target, run_cmd)
            preview = version_url(resolved, version)
            console.print(
                f"[bold red]Traffic migration failed:[/bold red] {escape(str(exc))}"
            )
            _print_not_live_hint(
                console,
                resolved,
                ae_version,
                preview,
                header=(
                    f"Version {ae_version} WAS uploaded to {resolved.project} "
                    "and is NOT LIVE yet."
                ),
                action_label="Retry traffic migration with:",
            )
            return DeployOutcome(
                returncode=1,
                deployed=True,
                live=False,
                is_production=target.is_production,
                url=preview,
            )
        except FileNotFoundError as exc:
            if exc.filename == "gcloud":
                console.print(
                    "[bold red]Error: 'gcloud' CLI not found on PATH.[/bold red]"
                )
            else:
                console.print(
                    f"[bold red]Deploy error:[/bold red] {escape(str(exc))}"
                )
        except (
            OSError,
            RuntimeError,
            ValueError,
            subprocess.CalledProcessError,
        ) as exc:
            msg = str(exc)
            console.print(f"[bold red]Deploy failed:[/bold red] {escape(msg)}")
            if is_auth_error(msg):
                console.print(
                    "[yellow]Hint: run 'gcloud auth login' in another terminal, then retry.[/yellow]"
                )
            elif isinstance(exc, subprocess.CalledProcessError) and not exc.stderr:
                console.print(
                    "[yellow]Hint: if this was an auth error, run 'gcloud auth login' "
                    "in another terminal, then retry.[/yellow]"
                )
        try:
            retry = Confirm.ask(
                Text(f"Retry upload to {target.project}?"),
                default=False,
                console=console,
            )
        except EOFError:
            retry = False
        if not retry:
            return DeployOutcome(returncode=1, is_production=target.is_production)
        retried = True

    if not deployed:
        console.print(
            f"[yellow]Skipped deploy to {escape(target.project)}.[/yellow]"
        )
        return DeployOutcome(returncode=0, is_production=target.is_production)

    if resolved is None or retried:
        resolved = resolve_target_hostname(target, run_cmd)
    deployed_url = resolved.url if do_migrate else version_url(resolved, version)
    console.print(
        f"[bold green]Deployed {escape(ae_version)}[/bold green] to "
        f"{escape(resolved.project)} ({escape(deployed_url)}).",
        soft_wrap=True,
    )
    if not do_migrate:
        _print_not_live_hint(
            console,
            resolved,
            ae_version,
            deployed_url,
            header=f"Note: {ae_version} on {resolved.project} is NOT LIVE yet.",
            action_label="Migrate later with:",
        )
    return DeployOutcome(
        returncode=0,
        deployed=True,
        live=do_migrate,
        is_production=target.is_production,
        url=deployed_url,
    )
