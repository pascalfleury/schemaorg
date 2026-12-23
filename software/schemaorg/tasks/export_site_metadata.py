"""Floating task that writes the 8 Domain.DOCS site metadata files."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path

from schemaorg.layout import Domain, OutputLayout, ReleaseFile
from schemaorg.model import Vocabulary
from schemaorg.progress import ProgressReporter
from schemaorg.renderers import (
    CountsRenderer,
    render_jsonld_tree,
    render_sitemap,
)
from schemaorg.site_bundle import SiteBundle
from schemaorg.tasks.render_jobs import RenderJob, write_render_jobs
from schemaorg.version import VersionItem

_REQUIRED_RELEASE_FILES: tuple[ReleaseFile, ...] = (
    ReleaseFile.CONTEXT,
    ReleaseFile.OWL,
)


def plan_site_docs(
    vocab: Vocabulary,
    version: VersionItem,
    release_dir: Path,
    output_layout: OutputLayout,
) -> list[RenderJob]:
    """Plan website supporting files under Domain.DOCS."""
    docs_file = partial(output_layout.file, Domain.DOCS)
    counts = CountsRenderer(vocab, version)
    return [
        RenderJob(
            "Context",
            partial(
                Path.read_text, release_dir / ReleaseFile.CONTEXT, encoding="utf-8"
            ),
            (
                (docs_file("jsonldcontext.jsonld"), None),
                (docs_file("jsonldcontext.json"), None),
                (docs_file("jsonldcontext.json.txt"), None),
            ),
        ),
        RenderJob.single(
            "Tree",
            docs_file("tree.jsonld"),
            partial(render_jsonld_tree, vocab),
        ),
        RenderJob.single("jsoncounts", docs_file("jsoncounts.json"), counts.json),
        RenderJob.single("jsonpcounts", docs_file("jsonpcounts.js"), counts.jsonp),
        RenderJob.single(
            "Owl",
            docs_file("schemaorg.owl"),
            partial(Path.read_text, release_dir / ReleaseFile.OWL, encoding="utf-8"),
        ),
        RenderJob.single(
            "Sitemap",
            docs_file("sitemap.xml"),
            partial(render_sitemap, vocab, version),
        ),
    ]


@dataclass(frozen=True)
class ExportSiteMetadataTask:
    """Writes the 8 Domain.DOCS metadata files (context, tree, counts, owl, sitemap)."""

    bundle: SiteBundle
    output_layout: OutputLayout
    progress: ProgressReporter

    @staticmethod
    def check_required_release_files(release_dir: Path) -> None:
        """Raise FileNotFoundError if required release artifacts are missing."""
        for filename in _REQUIRED_RELEASE_FILES:
            required = release_dir / filename
            if not required.is_file():
                raise FileNotFoundError(
                    f"Release file not found: {required}. "
                    "Generate release files first."
                )

    def run(self) -> list[Path]:
        release_dir = self.bundle.release_file.parent
        self.check_required_release_files(release_dir)

        jobs = plan_site_docs(
            self.bundle.catalog.vocab,
            self.bundle.target_version,
            release_dir,
            self.output_layout,
        )
        return write_render_jobs(
            jobs, self.progress, "Exporting site metadata files"
        )
