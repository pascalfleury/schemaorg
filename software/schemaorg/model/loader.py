"""Loader that populates flat pydantic-rdf models and builds a Vocabulary."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import functools
from typing import TypeVar, cast

import rdflib
from rdflib import RDF, RDFS, URIRef

from schemaorg.model.terms import (
    DataType,
    DataTypeValue,
    EnumerationValue,
    SchemaProperty,
    SchemaTerm,
    SchemaType,
)
from schemaorg.model.vocabulary import Vocabulary
from schemaorg.sdo_uri import SDO, SdoUri
from schemaorg.version import VersionItem

_T = TypeVar("_T", bound=SchemaTerm)


@functools.cache
def _typed_model(base: type[_T], rdf_type: URIRef) -> type[_T]:
    """Return a cached pydantic-rdf subclass bound to one concrete rdf:type URI."""
    name = f"{base.__name__}_{SdoUri(rdf_type).term_name()}"
    return cast(type[_T], type(name, (base,), {"rdf_type": rdf_type}))


def _sdo_subjects(graph: rdflib.Graph, rdf_type: URIRef) -> set[URIRef]:
    return {
        u
        for u in graph.subjects(RDF.type, rdf_type)
        if isinstance(u, URIRef) and SdoUri(u).is_sdo()
    }


def _load_typed(
    graph: rdflib.Graph,
    base_cls: type[_T],
    rdf_type: URIRef,
    terms: dict[URIRef, SchemaTerm],
    targets: Iterable[URIRef] | None = None,
) -> None:
    """Parse https:// schema.org subjects of rdf_type into terms as base_cls."""
    uris = [
        u
        for u in (
            targets if targets is not None else graph.subjects(RDF.type, rdf_type)
        )
        if isinstance(u, URIRef) and u not in terms and SdoUri(u).is_sdo()
    ]
    if not uris:
        return
    if rdf_type == base_cls.rdf_type:
        for u in uris:
            terms[u] = base_cls.parse_graph(graph, u)
        return
    sub_cls = _typed_model(base_cls, rdf_type)
    for u in uris:
        terms[u] = base_cls(**sub_cls.parse_graph(graph, u).model_dump())


def _subclasses(
    roots: Iterable[URIRef], sup_to_sub: Mapping[URIRef, set[URIRef]]
) -> set[URIRef]:
    found: set[URIRef] = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur not in found:
            found.add(cur)
            stack.extend(sup_to_sub.get(cur, ()))
    return found


class VocabularyLoader:
    """Extracts SchemaType, DataType, DataTypeValue, SchemaProperty, and EnumerationValue."""

    def __init__(
        self, graph: rdflib.Graph, version: VersionItem | None = None
    ) -> None:
        self.graph = graph
        self.version = version

    def load_terms(self) -> dict[URIRef, SchemaTerm]:
        class_uris = _sdo_subjects(self.graph, RDFS.Class)
        dt_uris = _sdo_subjects(self.graph, SDO.DataType)
        terms: dict[URIRef, SchemaTerm] = {}

        # Primitive datatype classes carry both rdfs:Class and schema:DataType;
        # root schema:DataType itself only carries rdfs:Class.
        _load_typed(self.graph, DataType, SDO.DataType, terms, dt_uris & class_uris)
        if SDO.DataType in class_uris and SDO.DataType not in terms:
            _load_typed(self.graph, DataType, RDFS.Class, terms, (SDO.DataType,))
        _load_typed(self.graph, SchemaType, RDFS.Class, terms, class_uris)

        # Load properties before literal/enumeration values so dual-typed terms stay properties.
        _load_typed(self.graph, SchemaProperty, RDF.Property, terms)

        sup_to_sub: dict[URIRef, set[URIRef]] = {}
        for u, term in terms.items():
            if isinstance(term, SchemaType):
                for sup in term.supers:
                    if sup in class_uris:
                        sup_to_sub.setdefault(sup, set()).add(u)

        # Datatype value instances (e.g. True, False, or bare rdf:type schema:DataType).
        dt_roots = {u for u, t in terms.items() if isinstance(t, DataType)}
        for dt_uri in sorted(_subclasses(dt_roots, sup_to_sub) | {SDO.DataType}, key=str):
            _load_typed(self.graph, DataTypeValue, dt_uri, terms)

        # Enumeration members have rdf:type <SubEnumeration> (e.g. schema:DayOfWeek).
        if SDO.Enumeration in class_uris:
            for ec in sorted(_subclasses((SDO.Enumeration,), sup_to_sub), key=str):
                _load_typed(self.graph, EnumerationValue, ec, terms)

        return terms

    def load(self, version: VersionItem | None = None) -> Vocabulary:
        return Vocabulary(
            version=version or self.version,
            terms=self.load_terms(),
        )
