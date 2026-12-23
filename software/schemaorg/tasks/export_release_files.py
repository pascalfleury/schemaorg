"""Floating task that generates schema.org release artifacts."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import rdflib

from schemaorg.executor import SEQUENTIAL, TaskExecutor
from schemaorg.graph_loader import GraphLoader, split_release_graphs
from schemaorg.layout import (
    InputLayout,
    Issues,
    OutputLayout,
    Protocol,
    ReleaseFile,
    Releases,
    Scope,
)
from schemaorg.model import Vocabulary, VocabularyLoader
from schemaorg.progress import ProgressReporter
from schemaorg.renderers import (
    CsvRenderer,
    OwlRenderer,
    RdfRenderer,
    ShapesRenderer,
    graph_layers,
    protocol_swap,
    render_examples,
    render_http_equivs,
    render_jsonld_context,
)
from schemaorg.sdo_uri import SDO
from schemaorg.tasks.render_jobs import RenderJob, write_render_jobs
from schemaorg.version import VersionItem


def plan_scoped(
    scope: Scope,
    graph: rdflib.Graph,
    vocab: Vocabulary,
    version: VersionItem,
    releases: Releases,
) -> list[RenderJob]:
    """Plan RDF and CSV release jobs for one scope."""
    rdf = RdfRenderer(graph)
    if version.is_next():
        return [
            RenderJob.single(
                "RDFExport.turtle",
                releases.file(version, Protocol.HTTPS, scope, ".ttl"),
                partial(rdf.render, "turtle"),
            )
        ]
    csv = CsvRenderer(
        vocab.without_retired() if scope is Scope.CURRENT else vocab
    )
    # Each (https, http) file pair renders once; only post-processing differs.
    swap = protocol_swap(layers=graph_layers(graph))
    scoped_renders: tuple[tuple[str, str, Callable[[], str]], ...] = (
        ("RDFExport.json-ld", ".jsonld", partial(rdf.render, "json-ld")),
        (
            "RDFExport.nquads",
            ".nq",
            partial(rdf.render, "nquads", SDO[version.number()]),
        ),
        ("RDFExport.nt", ".nt", partial(rdf.render, "nt")),
        ("RDFExport.rdf", ".rdf", partial(rdf.render, "rdf")),
        ("RDFExport.turtle", ".ttl", partial(rdf.render, "turtle")),
        ("CSVExports", "-types.csv", csv.types),
        ("CSVExports", "-properties.csv", csv.properties),
    )
    return [
        RenderJob(
            name,
            render,
            (
                (releases.file(version, Protocol.HTTPS, scope, ext), None),
                (releases.file(version, Protocol.HTTP, scope, ext), swap),
            ),
        )
        for name, ext, render in scoped_renders
    ]


def plan_release_unscoped(
    graph: rdflib.Graph,
    vocab: Vocabulary,
    version: VersionItem,
    releases: Releases,
    example_files: Sequence[Path],
) -> list[RenderJob]:
    """Plan vocabulary-wide schema release jobs."""
    shapes = ShapesRenderer(graph)
    examples_path = releases.file(version, filename=ReleaseFile.EXAMPLES)
    specs: tuple[tuple[str, ReleaseFile, Callable[[], str]], ...] = (
        ("Context", ReleaseFile.CONTEXT, partial(render_jsonld_context, graph, vocab)),
        ("Owl", ReleaseFile.OWL, OwlRenderer(vocab, version).render),
        ("Httpequivs", ReleaseFile.HTTP_EQUIVS, partial(render_http_equivs, vocab)),
        ("Shex_Shacl", ReleaseFile.SHEX_SHAPES, shapes.shex),
        ("Shex_Shacl", ReleaseFile.SHACL_SHAPES, shapes.shacl),
        ("Shex_Shacl", ReleaseFile.SHACL_SUBCLASSES, shapes.subclasses),
        (
            "Examples",
            ReleaseFile.EXAMPLES,
            partial(render_examples, example_files, output_path=examples_path),
        ),
    )
    return [
        RenderJob.single(name, releases.file(version, filename=rf), fn)
        for name, rf, fn in specs
    ]


@dataclass(frozen=True)
class ExportReleaseFilesTask:
    """Loads source TTL/example files and writes schema release artifacts (9 for next, 35 for numbered)."""

    input_layout: InputLayout
    output_layout: OutputLayout
    version: VersionItem
    progress: ProgressReporter
    executor: TaskExecutor = SEQUENTIAL

    def run(self) -> list[Path]:
        releases = Releases(self.output_layout, self.input_layout.version())
        version = releases.resolve(self.version)
        issues = Issues(self.input_layout)

        with self.progress.task(
            f"Loading source graph ({version.number()})",
            total=3,
            unit="steps",
        ) as p:
            p.step("parsing Turtle files")
            source_graph = GraphLoader.load(issues.get_ttl_files())
            p.advance(1)
            p.step("preparing export graphs")
            all_graph, current_graph = split_release_graphs(source_graph)
            p.advance(1)
            p.step("loading vocabulary")
            vocab = VocabularyLoader(all_graph, version=version).load()
            p.advance(1)

        jobs = [
            *plan_scoped(Scope.ALL, all_graph, vocab, version, releases),
            *plan_scoped(Scope.CURRENT, current_graph, vocab, version, releases),
            *plan_release_unscoped(
                all_graph,
                vocab,
                version,
                releases,
                issues.get_example_files(),
            ),
        ]

        written = write_render_jobs(
            jobs,
            self.progress,
            f"Exporting release files ({version.number()})",
            self.executor,
        )

        expected_paths = set(written)
        for existing in releases.dir(version).iterdir():
            if existing.is_file() and existing not in expected_paths:
                existing.unlink()

        return written
