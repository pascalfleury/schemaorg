"""Thin Jinja2 view adapter over SchemaTerm and Vocabulary."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import functools
from typing import TypeVar

import rdflib
from rdflib import URIRef

from schemaorg import markdown
from schemaorg.collaborators import Collaborator, CollaboratorRegistry
from schemaorg.model import (
    EnumerationValue,
    SchemaProperty,
    SchemaTerm,
    TermKind,
    Vocabulary,
)
from schemaorg.sdo_uri import SDO, SdoUri

_PURE_ENUM_ANCESTORS: frozenset[URIRef] = frozenset(
    {SDO.Thing, SDO.Intangible, SDO.Enumeration}
)


@dataclass(frozen=True)
class ReferenceView:
    """External non-schema.org URI referenced as a supertype or equivalent."""

    id: str
    uri: str
    label: str
    termType: TermKind = TermKind.REFERENCE
    pending: bool = False
    retired: bool = False
    superseded: bool = False
    extLayer: str = ""


class TermView:
    """Read-only template view joining a flat SchemaTerm with its Vocabulary."""

    def __init__(self, term: SchemaTerm, catalog: TermViewCatalog) -> None:
        self._term = term
        self._catalog = catalog

    @property
    def id(self) -> str:
        return self._term.id

    @property
    def uri(self) -> str:
        return str(self._term.uri)

    @property
    def label(self) -> str:
        return self._term.label or self._term.id

    @property
    def termType(self) -> TermKind:
        return self._catalog.vocab.kinds[self._term.uri]

    @functools.cached_property
    def comment(self) -> str:
        if not self._term.comment:
            return ""
        return markdown.Markdown.parse(self._term.comment, wpre="/").strip()

    @functools.cached_property
    def _layer(self) -> str:
        return self._catalog.vocab.layer(self._term.uri)

    @property
    def pending(self) -> bool:
        return self._layer == "pending"

    @property
    def retired(self) -> bool:
        return self._layer == "attic"

    @property
    def extLayer(self) -> str:
        return "" if self._layer == "core" else self._layer

    @property
    def supersededBy(self) -> str:
        if not self._term.supersededBy:
            return ""
        return SdoUri(self._term.supersededBy[0]).term_name()

    @property
    def superseded(self) -> bool:
        return bool(self._term.supersededBy)

    @functools.cached_property
    def supersedes(self) -> tuple[str, ...]:
        uris = self._catalog.vocab.supersedes.get(self._term.uri, ())
        return tuple(SdoUri(u).term_name() for u in uris)

    @functools.cached_property
    def sources(self) -> tuple[str, ...]:
        return tuple(str(u) for u in self._term.source)

    @functools.cached_property
    def acknowledgements(self) -> tuple[Collaborator, ...]:
        if self._catalog.collaborators is None:
            return ()
        return self._catalog.collaborators.for_term(self._term)

    @functools.cached_property
    def supers(self) -> TermSeq[TermView | ReferenceView]:
        parent_uris = {
            *self._term.supers,
            *self._catalog.vocab.parents.get(self._term.uri, ()),
        }
        raw = sorted(parent_uris, key=lambda u: SdoUri(u).term_name())
        return self._catalog.views_or_refs(raw)

    @functools.cached_property
    def subs(self) -> TermSeq[TermView]:
        return self._catalog.views(
            self._catalog.vocab.subs.get(self._term.uri, ())
        )

    @functools.cached_property
    def equivalents(self) -> TermSeq[TermView | ReferenceView]:
        raw = sorted(
            self._term.equivalents,
            key=lambda u: self._catalog.prefixed_id(str(u)),
        )
        return self._catalog.views_or_refs(raw)

    @functools.cached_property
    def properties(self) -> TermSeq[TermView]:
        return self._catalog.views(
            self._catalog.vocab.declared_properties.get(self._term.uri, ())
        )

    @functools.cached_property
    def allproperties(self) -> TermSeq[TermView]:
        return self._catalog.views(
            self._catalog.vocab.all_properties.get(self._term.uri, ())
        )

    @functools.cached_property
    def expectedTypeFor(self) -> TermSeq[TermView]:
        return self._catalog.views(
            self._catalog.vocab.expected_type_for.get(self._term.uri, ())
        )

    @functools.cached_property
    def enumerationMembers(self) -> TermSeq[TermView]:
        return self._catalog.views(
            self._catalog.vocab.enumeration_members.get(self._term.uri, ())
        )

    @functools.cached_property
    def domainIncludes(self) -> TermSeq[TermView]:
        if not isinstance(self._term, SchemaProperty):
            return TermSeq()
        return self._catalog.views(self._term.domainIncludes)

    @functools.cached_property
    def rangeIncludes(self) -> TermSeq[TermView]:
        if not isinstance(self._term, SchemaProperty):
            return TermSeq()
        return self._catalog.views(self._term.rangeIncludes)

    @functools.cached_property
    def inverse(self) -> TermView | None:
        if not isinstance(self._term, SchemaProperty) or not self._term.inverseOf:
            return None
        return self._catalog.get(self._term.inverseOf[0])

    @functools.cached_property
    def enumerationParents(self) -> TermSeq[TermView]:
        if not isinstance(self._term, EnumerationValue):
            return TermSeq()
        return self._catalog.views(
            self._catalog.vocab.enumeration_parents(self._term)
        )

    @functools.cached_property
    def termStack(self) -> TermSeq[TermView]:
        ancestors = self._catalog.vocab.ancestors.get(self._term.uri, ())
        # Pure enumerations omit inherited Thing/Enumeration properties on term pages,
        # unless they or an intermediate ancestor declare properties.
        if self.termType == TermKind.ENUMERATION and not self.properties:
            declared = self._catalog.vocab.declared_properties
            if not any(
                declared.get(anc)
                for anc in ancestors
                if anc not in _PURE_ENUM_ANCESTORS
            ):
                return TermSeq()
        return self._catalog.views(ancestors)

    @functools.cached_property
    def superPaths(self) -> tuple[tuple[str, ...], ...]:
        return self._catalog.vocab.parent_paths(self._term.uri)


_TView = TypeVar("_TView", bound=TermView | ReferenceView, covariant=True)


class TermSeq(tuple[_TView, ...]):
    """Tuple of TermView/ReferenceView items exposing a convenience .ids tuple."""

    def __new__(cls, items: Iterable[_TView] = ()) -> TermSeq[_TView]:
        return super().__new__(cls, items)

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(x.id for x in self)


class TermViewCatalog:
    """Memoized TermView lookup and prefix formatting."""

    def __init__(
        self,
        vocab: Vocabulary | None = None,
        namespaces: Mapping[str, str] | None = None,
        collaborators: CollaboratorRegistry | None = None,
    ) -> None:
        self.vocab: Vocabulary = vocab if vocab is not None else Vocabulary()
        self.namespaces: tuple[tuple[str, str], ...] = tuple(
            sorted((k, v) for k, v in (namespaces or {}).items() if k)
        )
        self.collaborators = collaborators
        self._views: dict[URIRef, TermView] = {
            u: TermView(self.vocab.terms[u], self)
            for u in sorted(self.vocab.terms, key=str)
        }

    @classmethod
    def from_graph(
        cls,
        graph: rdflib.Graph,
        vocab: Vocabulary,
        collaborators: CollaboratorRegistry | None = None,
    ) -> TermViewCatalog:
        ns = {str(p): str(u) for p, u in graph.namespaces() if str(p)}
        return cls(vocab=vocab, namespaces=ns, collaborators=collaborators)

    def get(self, uri_or_id: URIRef | str) -> TermView | None:
        if not uri_or_id:
            return None
        return self._views.get(SdoUri(uri_or_id).uri)

    def all_views(self, layer: str | None = None) -> list[TermView]:
        if not layer:
            return list(self._views.values())
        return [v for v in self._views.values() if self.vocab.layer(v._term.uri) == layer]

    def views(self, uris: Iterable[URIRef]) -> TermSeq[TermView]:
        return TermSeq(
            v for u in uris if (v := self._views.get(u)) is not None
        )

    def views_or_refs(
        self, uris: Iterable[URIRef]
    ) -> TermSeq[TermView | ReferenceView]:
        items: list[TermView | ReferenceView] = []
        for u in uris:
            if (view := self._views.get(u)) is not None:
                items.append(view)
            else:
                s = str(u)
                items.append(ReferenceView(id=s, uri=s, label=self.prefixed_id(s)))
        return TermSeq(items)

    def prefixed_id(self, uri: str) -> str:
        for prefix, ns_uri in self.namespaces:
            if uri.startswith(ns_uri):
                local = uri.removeprefix(ns_uri)
                if local and not any(c in local for c in "/#:"):
                    return f"{prefix}:{local}"
        return uri
