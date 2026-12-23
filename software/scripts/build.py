#!/usr/bin/env python3
"""Unified development and CI builder for Schema.org artifacts, site, and checks.

Runs up to four stages in order, all enabled by default:
    1. schema   -- export release files into data/releases/<version>/
    2. tests    -- run the unit test suite in software/tests/
    3. validate -- validate JSON-LD examples against generated SHACL shapes
    4. site     -- render static docs, term pages, and site metadata into software/site/

Skip any stage with --no-schema, --no-tests, --no-validate, or --no-site.
When --no-schema is passed, downstream stages read existing release artifacts
from <output-dir>/releases/<version>/ (if present with -o) or from checked-in
data/releases/<version>/ (default 'next').

Common usage:
    build                                           # Full local build & check (next)
    build --no-site --no-tests --no-validate        # Regenerate data/releases/next/ only
    build --no-schema --no-site                     # CI checks: tests + SHACL validation
    build -o /tmp/sdo && dev_server --dir /tmp/sdo  # Isolated build + local preview
    build --no-schema --no-tests --no-validate --terms Person Event
                                                    # Partial rebuild of specific term pages
    build --version 30.1 --no-schema --no-tests --no-validate
                                                    # Render a published release
    build -j 1                                      # Run sequentially for debugging
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import logging
import os
from pathlib import Path
import sys

from rich.console import Console

from schemaorg import constants
from schemaorg.build import BuildOptions, run_build
from schemaorg.layout import Domain, InputLayout, NEXT_VERSION
from schemaorg.progress import make_progress_reporter
from schemaorg.rich_ext import configure_rich_logging


def parse_args(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "build",
    description: str | None = None,
    default_schema: bool = True,
    default_site: bool = True,
    default_tests: bool = True,
    default_validate: bool = True,
) -> BuildOptions:
    parser = argparse.ArgumentParser(
        prog=prog,
        allow_abbrev=False,
        description=description
        or (
            f"Build {constants.SITENAME} schema release files and static site, "
            "run unit tests, and validate JSON-LD examples. All four stages are "
            "enabled by default; pass --no-<stage> to skip any stage."
        ),
    )
    parser.add_argument(
        "--schema",
        action=argparse.BooleanOptionalAction,
        default=default_schema,
        help=(
            "Generate schema release artifacts (default: %(default)s; with "
            "--no-schema, reads existing artifacts from <output-dir>/releases/<ver>/ "
            "if present, else data/releases/<ver>/)."
        ),
    )
    parser.add_argument(
        "--site",
        action=argparse.BooleanOptionalAction,
        default=default_site,
        help="Build static site pages and metadata (default: %(default)s).",
    )
    parser.add_argument(
        "--tests",
        action=argparse.BooleanOptionalAction,
        default=default_tests,
        help="Run the unit test suite (default: %(default)s).",
    )
    parser.add_argument(
        "--validate",
        action=argparse.BooleanOptionalAction,
        default=default_validate,
        help="Validate JSON-LD examples against SHACL shapes (default: %(default)s).",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=str,
        default=None,
        metavar="PATH",
        help=(
            "Redirect all generated outputs (releases/ and site files) into "
            "PATH instead of the standard layout (data/releases/<ver>/ and "
            "software/site/)."
        ),
    )
    parser.add_argument(
        "--version",
        default=NEXT_VERSION,
        help="Target version: 'next', 'latest', or declared X.Y (default: %(default)s).",
    )
    parser.add_argument(
        "--clean",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Clear site output directory before full site builds "
            "(default: %(default)s; skipped for --terms/--pages; preserves "
            "releases/ when -o is used)."
        ),
    )
    parser.add_argument(
        "--terms",
        nargs="+",
        default=[],
        metavar="ID",
        help="Render only the specified term page IDs (implies partial site build).",
    )
    parser.add_argument(
        "--pages",
        nargs="+",
        default=[],
        metavar="NAME",
        help="Render only the specified docs page names (implies partial site build).",
    )
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        metavar="N",
        help="Number of parallel workers; 1 = sequential (default: CPU count).",
    )
    ns = parser.parse_args(argv)
    if ns.output_dir is not None and not ns.output_dir.strip():
        parser.error("--output-dir must not be empty")
    if ns.jobs is not None and ns.jobs < 1:
        parser.error("--jobs must be >= 1")
    return BuildOptions(
        schema=ns.schema,
        site=ns.site,
        tests=ns.tests,
        validate=ns.validate,
        output_dir=Path(ns.output_dir) if ns.output_dir is not None else None,
        version=ns.version,
        clean=ns.clean,
        terms=tuple(ns.terms),
        pages=tuple(ns.pages),
        jobs=ns.jobs,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    prog: str = "build",
    description: str | None = None,
    default_schema: bool = True,
    default_site: bool = True,
    default_tests: bool = True,
    default_validate: bool = True,
) -> None:
    console = Console()
    configure_rich_logging(console, level=logging.WARNING)
    options = parse_args(
        argv,
        prog=prog,
        description=description,
        default_schema=default_schema,
        default_site=default_site,
        default_tests=default_tests,
        default_validate=default_validate,
    )
    input_layout = InputLayout(constants.PROJECT_ROOT)
    try:
        input_layout.check_complete()
    except FileNotFoundError as exc:
        sys.stderr.write(f"{exc}\n")
        sys.exit(os.EX_CONFIG)

    exit_code = run_build(
        options=options,
        input_layout=input_layout,
        default_site_dir=constants.PROJECT_ROOT / Domain.SITE,
        tests_dir=constants.PROJECT_ROOT / Domain.TESTS,
        progress=make_progress_reporter(console),
    )
    if exit_code:
        sys.exit(exit_code)


def _main_stage_alias(
    prog: str,
    argv: Sequence[str] | None = None,
    *,
    schema: bool = False,
    site: bool = False,
    tests: bool = False,
    validate: bool = False,
) -> None:
    disabled = [
        f"--no-{name}"
        for name, enabled in (
            ("schema", schema),
            ("site", site),
            ("tests", tests),
            ("validate", validate),
        )
        if not enabled
    ]
    desc = (
        f"Alias for `build {' '.join(disabled)}`. "
        "Pass any `--<stage>` flag to re-enable additional stages."
    )
    main(
        argv,
        prog=prog,
        description=desc,
        default_schema=schema,
        default_site=site,
        default_tests=tests,
        default_validate=validate,
    )


def main_schema(argv: Sequence[str] | None = None) -> None:
    """Console alias `build_schema`: regenerate release schema files only."""
    _main_stage_alias("build_schema", argv, schema=True)


def main_site(argv: Sequence[str] | None = None) -> None:
    """Console alias `build_site`: build static site pages and metadata only."""
    _main_stage_alias("build_site", argv, site=True)


def main_tests(argv: Sequence[str] | None = None) -> None:
    """Console alias `run_tests`: run the unit test suite only."""
    _main_stage_alias("run_tests", argv, tests=True)


def main_validate(argv: Sequence[str] | None = None) -> None:
    """Console alias `validate_examples`: run SHACL example validation only."""
    _main_stage_alias("validate_examples", argv, validate=True)


if __name__ == "__main__":
    main()
