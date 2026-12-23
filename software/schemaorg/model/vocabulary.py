"""Immutable pre-indexed container for the schema.org vocabulary."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from rdflib import URIRef

from schemaorg.model.terms import (
    DataType,
    DataTypeValue,
    EnumerationValue,
    SchemaProperty,
    SchemaTerm,
    SchemaType,
    TermKind,
)
from schemaorg.sdo_uri import SDO, SdoUri
from schemaorg.version import VersionItem


def _freeze(raw: Mapping[URIRef, set[URIRef]]) -> Mapping[URIRef, tuple[URIRef, ...]]:
    return MappingProxyType({u: tuple(sorted(vs, key=str)) for u, vs in raw.items()})


def _reachable_types(
    roots: Iterable[URIRef],
    subs_raw: Mapping[URIRef, set[URIRef]],
    terms: Mapping[URIRef, SchemaTerm],
) -> set[URIRef]:
    found: set[URIRef] = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur not in found and isinstance(terms.get(cur), SchemaType):
            found.add(cur)
            stack.extend(subs_raw.get(cur, ()))
    return found


@dataclass(frozen=True)
class Vocabulary:
    """Immutable vocabulary container with single-source TermKind and hierarchy indexes."""

    version: VersionItem | None = None
    terms: Mapping[URIRef, SchemaTerm] = field(default_factory=dict)

    kinds: Mapping[URIRef, TermKind] = field(init=False)
    declared_properties: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)
    expected_type_for: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)
    parents: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)
    subs: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)
    enumeration_members: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)
    ancestors: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)
    all_properties: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)
    supersedes: Mapping[URIRef, tuple[URIRef, ...]] = field(init=False)

    def __post_init__(self) -> None:
        terms = dict(self.terms)
        declared_raw: dict[URIRef, set[URIRef]] = {}
        expected_raw: dict[URIRef, set[URIRef]] = {}
        parents_raw: dict[URIRef, set[URIRef]] = {}
        subs_raw: dict[URIRef, set[URIRef]] = {}
        supersedes_raw: dict[URIRef, set[URIRef]] = {}

        for u, term in terms.items():
            if isinstance(term, SchemaProperty):
                for d in term.domainIncludes:
                    declared_raw.setdefault(d, set()).add(u)
                for r in term.rangeIncludes:
                    expected_raw.setdefault(r, set()).add(u)

            parent_cls = (
                SchemaProperty if isinstance(term, SchemaProperty) else SchemaType
            )
            direct = {
                sup for sup in term.supers if isinstance(terms.get(sup), parent_cls)
            }
            if direct:
                parents_raw[u] = direct
                for parent in direct:
                    subs_raw.setdefault(parent, set()).add(u)

            for target in term.supersededBy:
                supersedes_raw.setdefault(target, set()).add(u)

        # Compute enumeration and datatype class trees from rdfs:subClassOf before
        # adding rdf:type datatype parent links so non-datatype rdf:types cannot leak.
        enum_set = _reachable_types((SDO.Enumeration,), subs_raw, terms)
        dt_class_set = _reachable_types(
            (u for u, t in terms.items() if isinstance(t, DataType)),
            subs_raw,
            terms,
        )

        # DataType children (Boolean -> DataType, True -> Boolean) link via rdf:type.
        for u, term in terms.items():
            if isinstance(term, (DataType, DataTypeValue)):
                dt_parents = {
                    rt for rt in term.rdf_types if rt != u and rt in dt_class_set
                }
                if dt_parents:
                    parents_raw.setdefault(u, set()).update(dt_parents)
                    for parent in dt_parents:
                        subs_raw.setdefault(parent, set()).add(u)

        enum_members_raw: dict[URIRef, set[URIRef]] = {}
        for u, term in terms.items():
            if isinstance(term, EnumerationValue):
                for rt in term.rdf_types:
                    if rt in enum_set:
                        enum_members_raw.setdefault(rt, set()).add(u)

        parents = _freeze(parents_raw)
        memo: dict[URIRef, tuple[URIRef, ...]] = {}

        def _ancestors(u: URIRef, visiting: frozenset[URIRef]) -> tuple[URIRef, ...]:
            if u in memo:
                return memo[u]
            if u in visiting:
                raise ValueError(f"Cycle in hierarchy involving {u}")
            raw: list[URIRef] = []
            for sup in parents.get(u, ()):
                raw.append(sup)
                raw.extend(_ancestors(sup, visiting | {u}))
            memo[u] = tuple(reversed(dict.fromkeys(reversed(raw))))
            return memo[u]

        ancestors = {u: _ancestors(u, frozenset()) for u in terms}
        kinds: dict[URIRef, TermKind] = {}
        for u, term in terms.items():
            if isinstance(term, SchemaProperty):
                kinds[u] = TermKind.PROPERTY
            elif isinstance(term, EnumerationValue):
                kinds[u] = TermKind.ENUMERATIONVALUE
            elif isinstance(term, DataTypeValue):
                kinds[u] = TermKind.DATATYPE
            elif u in enum_set:
                kinds[u] = TermKind.ENUMERATION
            elif u in dt_class_set:
                kinds[u] = TermKind.DATATYPE
            else:
                kinds[u] = TermKind.TYPE

        declared = _freeze(declared_raw)
        all_props = {
            u: tuple(
                sorted(
                    {
                        *declared.get(u, ()),
                        *(p for anc in ancestors[u] for p in declared.get(anc, ())),
                    },
                    key=str,
                )
            )
            for u, term in terms.items()
            if not isinstance(term, SchemaProperty)
        }

        for name, value in (
            ("terms", MappingProxyType(terms)),
            ("kinds", MappingProxyType(kinds)),
            ("declared_properties", declared),
            ("expected_type_for", _freeze(expected_raw)),
            ("parents", parents),
            ("subs", _freeze(subs_raw)),
            ("enumeration_members", _freeze(enum_members_raw)),
            ("ancestors", MappingProxyType(ancestors)),
            ("all_properties", MappingProxyType(all_props)),
            ("supersedes", _freeze(supersedes_raw)),
        ):
            object.__setattr__(self, name, value)

    def term(self, uri: URIRef | str) -> SchemaTerm | None:
        return self.terms.get(SdoUri(uri).uri)

    def kind_of(self, uri: URIRef | str) -> TermKind:
        return self.kinds.get(SdoUri(uri).uri, TermKind.REFERENCE)

    def without_retired(self) -> Vocabulary:
        """Return a Vocabulary excluding retired (attic) terms."""
        return Vocabulary(
            version=self.version,
            terms={u: t for u, t in self.terms.items() if not t.is_retired()},
        )

    def enumeration_parents(self, term: EnumerationValue) -> tuple[URIRef, ...]:
        enums = (rt for rt in term.rdf_types if self.kinds.get(rt) == TermKind.ENUMERATION)
        return tuple(sorted(enums, key=str))

    def term_counts(self) -> dict[str, int]:
        """Return term counts by kind, derived directly from self.kinds."""
        counts = Counter(self.kinds.values())
        return {
            **{
                k.value: counts.get(k, 0)
                for k in TermKind
                if k != TermKind.REFERENCE
            },
            "All": len(self.terms),
        }

    def parent_paths(self, uri: URIRef | str) -> tuple[tuple[str, ...], ...]:
        """Return all root-to-term breadcrumb paths from the unified hierarchy."""
        target = SdoUri(uri).uri
        if target not in self.terms:
            return ()

        def walk(u: URIRef, seen: frozenset[URIRef]) -> list[tuple[str, ...]]:
            cur = self.terms[u]
            ps = set(self.parents.get(u, ()))
            if isinstance(cur, EnumerationValue):
                ps.update(self.enumeration_parents(cur))
            ordered = sorted(
                (p for p in ps if p not in seen),
                key=lambda p: SdoUri(p).term_name(),
            )
            if not ordered:
                return [(cur.id,)]
            return [
                (*path, cur.id) for p in ordered for path in walk(p, seen | {u})
            ]

        paths = walk(target, frozenset())
        if self.kinds[target] == TermKind.PROPERTY:
            paths = [("Thing", "Property", *p) for p in paths]
        return tuple(paths)
