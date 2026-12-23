"""Explicit 1-to-N render jobs and atomic parallel file writer."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
import os
from pathlib import Path
import secrets

from schemaorg.executor import SEQUENTIAL, TaskExecutor
from schemaorg.progress import ProgressReporter
from schemaorg.renderers import PostProcessor


def _temp_path(path: Path, nonce: str) -> Path:
    return path.parent / f".{path.name}.{nonce}.tmp"


def _atomic_write_text(path: Path, content: str, nonce: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _temp_path(path, nonce)
    fh = open(tmp_path, "x", encoding="utf-8")
    try:
        with fh:
            fh.write(content)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class RenderJob:
    """One render callable written to one or more (path, post-processor) targets."""

    name: str
    render: Callable[[], str]
    outputs: tuple[tuple[Path, PostProcessor | None], ...]

    @classmethod
    def single(
        cls, name: str, path: Path, render: Callable[[], str]
    ) -> RenderJob:
        return cls(name=name, render=render, outputs=((path, None),))

    def run(self, nonce: str | None = None) -> list[tuple[str, str]]:
        tag = nonce if nonce is not None else secrets.token_hex(6)
        rendered = self.render()
        done: list[tuple[str, str]] = []
        for path, post in self.outputs:
            content = post(rendered) if post is not None else rendered
            _atomic_write_text(path, content, tag)
            done.append((self.name, path.name))
        return done


def write_render_jobs(
    jobs: Sequence[RenderJob],
    progress: ProgressReporter,
    description: str,
    executor: TaskExecutor = SEQUENTIAL,
) -> list[Path]:
    """Execute render jobs (optionally in parallel) and return written paths."""
    paths = [path for job in jobs for path, _ in job.outputs]
    nonce = secrets.token_hex(6)
    try:
        with progress.task(description, total=len(paths), unit="files") as p:
            for finished in executor.map(partial(RenderJob.run, nonce=nonce), jobs):
                for name, filename in finished:
                    p.step(f"{name} ({filename})")
                    p.advance(1)
    except BaseException:
        for path in paths:
            _temp_path(path, nonce).unlink(missing_ok=True)
        raise
    return paths
