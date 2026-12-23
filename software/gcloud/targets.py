"""Pure Google Cloud App Engine target policy, URL, and command formatting."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
import shlex

_AE_VERSION_RE: re.Pattern[str] = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII
)
# GCP project IDs: 6-30 lowercase letters/digits/hyphens (optional legacy domain: prefix).
_GCP_PROJECT_RE: re.Pattern[str] = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9.-]{0,61}[a-z0-9])?:)?[a-z][a-z0-9-]{4,28}[a-z0-9]",
    re.ASCII,
)
_OFFICIAL_REPO_RE: re.Pattern[str] = re.compile(
    r"(?:https://(?:[^/@\s]+@)?github\.com(?::443)?/"
    r"|ssh://(?:[^/@\s]+@)?(?:github\.com(?::22)?|ssh\.github\.com:443)/"
    r"|(?:[^/@:\s]+@)?github\.com:/?)"
    r"schemaorg/schemaorg(?:\.git)?/?",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class AppEngineTarget:
    """App Engine deployment target metadata."""

    project: str
    yaml_file: str
    url: str
    is_production: bool = False
    appspot_domain: str = "uc.r.appspot.com"
    service: str = "default"


TARGETS: dict[str, AppEngineTarget] = {
    "staging": AppEngineTarget(
        project="schemaorg-staging",
        yaml_file="stagingschemaorg.yaml",
        url="https://staging.schema.org",
        is_production=False,
    ),
    "prod": AppEngineTarget(
        project="schemaorgae",
        yaml_file="schemaorg.yaml",
        url="https://schema.org",
        is_production=True,
    ),
}

KNOWN_PROJECTS: frozenset[str] = frozenset(t.project for t in TARGETS.values())


def is_official_repo_url(url: str | None) -> bool:
    """Return True when a Git remote URL points to schemaorg/schemaorg."""
    return bool(url and _OFFICIAL_REPO_RE.fullmatch(url.strip()))


def staging_target(project: str) -> AppEngineTarget:
    """Build a staging AppEngineTarget for project, refusing the prod project."""
    cleaned = project.strip()
    if cleaned == TARGETS["prod"].project:
        raise ValueError(
            f"Refusing to use production project {cleaned!r} as a staging target "
            "(pass --release/--prod for production)"
        )
    if _GCP_PROJECT_RE.fullmatch(cleaned) is None:
        raise ValueError(
            f"Invalid staging GCP project {project!r} "
            "(expected 6-30 lowercase letters, digits, or hyphens)"
        )
    default = TARGETS["staging"]
    if cleaned == default.project:
        return default
    return replace(
        default,
        project=cleaned,
        yaml_file="other.yaml",
        url=f"https://{cleaned}.{default.appspot_domain}",
        is_production=False,
    )


def appengine_version_id(version: str) -> str:
    """Convert and validate a release version as an App Engine version ID."""
    ae_id = "".join(version.split()).replace(".", "-").lower()
    if _AE_VERSION_RE.fullmatch(ae_id) is None:
        raise ValueError(
            f"Invalid App Engine version ID {ae_id!r} (from {version!r})"
        )
    return ae_id


def version_url(target: AppEngineTarget, version: str) -> str:
    """Return the version-specific App Engine appspot URL for version on target."""
    return (
        f"https://{appengine_version_id(version)}-dot-"
        f"{target.project}.{target.appspot_domain}"
    )


def describe_deploy(
    version: str,
    *,
    release_mode: bool,
    staging: AppEngineTarget = TARGETS["staging"],
) -> str:
    """Describe the planned App Engine deployment for dry-run summaries."""
    target = TARGETS["prod"] if release_mode else staging
    return (
        f"Would deploy software/site/ to {target.project} "
        f"as version {appengine_version_id(version)}"
    )


def migrate_command(target: AppEngineTarget, ae_version: str) -> str:
    """Return the manual gcloud traffic-migration command for ae_version."""
    return (
        f"gcloud --project {shlex.quote(target.project)} app services "
        f"set-traffic {shlex.quote(target.service)} "
        f"--splits={shlex.quote(ae_version)}=1"
    )


def retry_command(target: AppEngineTarget, version: str) -> str:
    """Return a standalone gcloud_deploy CLI command to retry uploading version."""
    parts = ["gcloud_deploy"]
    if target.is_production:
        parts.append("--prod")
        default_yaml = TARGETS["prod"].yaml_file
    else:
        parts.extend(["--project", shlex.quote(target.project)])
        default_yaml = (
            TARGETS["staging"].yaml_file
            if target.project == TARGETS["staging"].project
            else "other.yaml"
        )
    if target.yaml_file != default_yaml:
        parts.extend(["--yaml", shlex.quote(target.yaml_file)])
    parts.extend(["--version", shlex.quote(version)])
    return " ".join(parts)
