"""Flat immutable RDF models and canonical TermKind for schema.org terms."""

from __future__ import annotations

import enum
from typing import Annotated, Any, Optional

from pydantic import ConfigDict, field_validator
from pydantic_rdf import BaseRdfModel, WithPredicate
from rdflib import OWL, RDF, RDFS, URIRef

from schemaorg.sdo_uri import SDO, SdoUri


class TermKind(enum.StrEnum):
    """Canonical classification of a schema.org term (or external reference)."""

    TYPE = "Type"
    PROPERTY = "Property"
    DATATYPE = "Datatype"
    ENUMERATION = "Enumeration"
    ENUMERATIONVALUE = "Enumerationvalue"
    REFERENCE = "Reference"


class SchemaTerm(BaseRdfModel):
    """Flat immutable base shape for schema.org terms; references are always URIRefs."""

    model_config = ConfigDict(frozen=True)
    _rdf_namespace = SDO

    label: Annotated[Optional[str], WithPredicate(RDFS.label)] = None
    comment: Annotated[Optional[str], WithPredicate(RDFS.comment)] = None
    isPartOf: Annotated[tuple[URIRef, ...], WithPredicate(SDO.isPartOf)] = ()
    source: Annotated[tuple[URIRef, ...], WithPredicate(SDO.source)] = ()
    contributor: Annotated[tuple[URIRef, ...], WithPredicate(SDO.contributor)] = ()
    supersededBy: Annotated[tuple[URIRef, ...], WithPredicate(SDO.supersededBy)] = ()
    rdf_types: Annotated[tuple[URIRef, ...], WithPredicate(RDF.type)] = ()
    supers: Annotated[tuple[URIRef, ...], WithPredicate(RDFS.subClassOf)] = ()
    equivalents: Annotated[tuple[URIRef, ...], WithPredicate(OWL.equivalentClass)] = ()

    @field_validator("*", mode="after")
    @classmethod
    def _sort_uri_tuples(cls, value: Any) -> Any:
        if (
            isinstance(value, tuple)
            and len(value) > 1
            and all(isinstance(item, URIRef) for item in value)
        ):
            return tuple(sorted(value, key=str))
        return value

    @property
    def id(self) -> str:
        return SdoUri(self.uri).term_name()

    def is_retired(self) -> bool:
        return any(SdoUri(p).is_retired() for p in self.isPartOf)

    @property
    def layer(self) -> str:
        if self.is_retired():
            return "attic"
        if not self.isPartOf:
            return "core"
        return SdoUri(self.isPartOf[0]).layer() or "core"


class SchemaType(SchemaTerm):
    """Schema.org class (rdfs:Class)."""

    rdf_type = RDFS.Class


class DataType(SchemaType):
    """Schema.org primitive data type class (schema:DataType)."""

    rdf_type = SDO.DataType


class DataTypeValue(SchemaTerm):
    """Literal value instance of a schema:DataType (e.g. True, False)."""

    rdf_type = SDO.DataType


class SchemaProperty(SchemaTerm):
    """Schema.org property (rdf:Property)."""

    rdf_type = RDF.Property

    supers: Annotated[tuple[URIRef, ...], WithPredicate(RDFS.subPropertyOf)] = ()
    domainIncludes: Annotated[tuple[URIRef, ...], WithPredicate(SDO.domainIncludes)] = ()
    rangeIncludes: Annotated[tuple[URIRef, ...], WithPredicate(SDO.rangeIncludes)] = ()
    inverseOf: Annotated[tuple[URIRef, ...], WithPredicate(SDO.inverseOf)] = ()
    equivalents: Annotated[tuple[URIRef, ...], WithPredicate(OWL.equivalentProperty)] = ()


class EnumerationValue(SchemaTerm):
    """Member instance of a schema:Enumeration subclass."""

    rdf_type = SDO.Enumeration
