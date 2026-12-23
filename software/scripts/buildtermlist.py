#!/usr/bin/env python3
"""CLI shell generating a flat list of schema.org term IDs."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import logging
from pathlib import Path

from schemaorg import constants
from schemaorg.graph_loader import GraphLoader
from schemaorg.layout import InputLayout, Issues, Releases
from schemaorg.model import Vocabulary, VocabularyLoader
from schemaorg.progress import LogProgressReporter
from schemaorg.tasks.export_term_list import ExportTermListTask

log: logging.Logger = logging.getLogger(__name__)


def _load_default_vocab(input_layout: InputLayout) -> Vocabulary:
    releases = Releases(input_layout)
    target = releases.next()
    rel_ttl = releases.file(target)
    ttl_files = (
        [rel_ttl]
        if rel_ttl.is_file()
        else Issues(input_layout).get_ttl_files()
    )
    graph = GraphLoader.load(ttl_files)
    return VocabularyLoader(graph, version=target).load()


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO)

    parser = argparse.ArgumentParser(
        description="Build list of schema.org terms."
    )
    parser.add_argument(
        "-t",
        "--tagtype",
        action="store_true",
        help="Add a termtype to name",
    )
    parser.add_argument("-o", "--output", required=True, help="output file")
    args = parser.parse_args(argv)

    vocab = _load_default_vocab(InputLayout(constants.PROJECT_ROOT))
    ExportTermListTask(
        vocab=vocab,
        include_tags=bool(args.tagtype),
        output_path=Path(args.output),
        progress=LogProgressReporter(logger=log, log_steps=False),
    ).run()


if __name__ == "__main__":
    main()
