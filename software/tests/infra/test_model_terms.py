#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""Unit tests for schemaorg.model (S9-S11, S13)."""

import collections
import unittest

from pydantic import ValidationError
import rdflib
from rdflib import OWL, RDF, RDFS, Literal, Namespace, URIRef

from schemaorg import constants
from schemaorg.graph_loader import GraphLoader
from schemaorg.layout import InputLayout, Issues
from schemaorg.model import (
    DataType,
    DataTypeValue,
    EnumerationValue,
    SDO,
    SchemaProperty,
    SchemaType,
    TermKind,
    Vocabulary,
    VocabularyLoader,
)
from schemaorg.version import VersionItem

FIXTURE_TTL = """
@prefix : <https://schema.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

:Thing a rdfs:Class ;
    rdfs:label "Thing" ;
    rdfs:comment "The most generic type of item." .

:Intangible a rdfs:Class ;
    rdfs:label "Intangible" ;
    rdfs:comment "A utility class." ;
    rdfs:subClassOf :Thing .

:Person a rdfs:Class ;
    rdfs:label "Person" ;
    rdfs:comment "A person." ;
    rdfs:subClassOf :Thing ;
    owl:equivalentClass <http://xmlns.com/foaf/0.1/Person> ;
    :source <http://www.w3.org/wiki/WebSchemas/SchemaDotOrgSources#source_rNews> ;
    :contributor <https://schema.org/docs/collab/rNews> .

:Patient a rdfs:Class ;
    rdfs:label "Patient" ;
    rdfs:comment "A patient." ;
    rdfs:subClassOf :Person ;
    :isPartOf <https://health-lifesci.schema.org> .

:PendingWidget a rdfs:Class ;
    rdfs:label "PendingWidget" ;
    rdfs:comment "A work-in-progress widget." ;
    rdfs:subClassOf :Thing ;
    :isPartOf <https://pending.schema.org> .

:RetiredWidget a rdfs:Class ;
    rdfs:label "RetiredWidget" ;
    rdfs:comment "An archived widget." ;
    rdfs:subClassOf :Thing ;
    :isPartOf <https://attic.schema.org> .

:DataType a rdfs:Class ;
    rdfs:label "DataType" ;
    rdfs:comment "The basic data types." ;
    rdfs:subClassOf rdfs:Class .

:Text a :DataType, rdfs:Class ;
    rdfs:label "Text" ;
    rdfs:comment "Data type: Text." .

:Boolean a :DataType, rdfs:Class ;
    rdfs:label "Boolean" ;
    rdfs:comment "Boolean: True or False." .

:True a :Boolean ;
    rdfs:label "True" ;
    rdfs:comment "The boolean value true." .

:False a :Boolean ;
    rdfs:label "False" ;
    rdfs:comment "The boolean value false." .

:Enumeration a rdfs:Class ;
    rdfs:label "Enumeration" ;
    rdfs:comment "Lists or enumerations." ;
    rdfs:subClassOf :Intangible .

:DayOfWeek a rdfs:Class ;
    rdfs:label "DayOfWeek" ;
    rdfs:comment "The day of the week." ;
    rdfs:subClassOf :Enumeration .

:Monday a :DayOfWeek ;
    rdfs:label "Monday" ;
    rdfs:comment "The day of the week between Sunday and Tuesday." .

:name a rdf:Property ;
    rdfs:label "name" ;
    rdfs:comment "The name of the item." ;
    :domainIncludes :Thing ;
    :rangeIncludes :Text ;
    owl:equivalentProperty <http://purl.org/dc/terms/title> .

:alumniOf a rdf:Property ;
    rdfs:label "alumniOf" ;
    rdfs:comment "An organization that the person is an alumni of." ;
    rdfs:subPropertyOf :name ;
    :domainIncludes :Person ;
    :rangeIncludes :Thing ;
    :inverseOf :alumni .

:alumni a rdf:Property ;
    rdfs:label "alumni" ;
    rdfs:comment "Alumni of an organization." ;
    :domainIncludes :Thing ;
    :rangeIncludes :Person ;
    :inverseOf :alumniOf .

:actors a rdf:Property ;
    rdfs:label "actors" ;
    rdfs:comment "Actors performing in the movie." ;
    :domainIncludes :Thing ;
    :rangeIncludes :Person ;
    :supersededBy :actor .

:actor a rdf:Property ;
    rdfs:label "actor" ;
    rdfs:comment "An actor." ;
    :domainIncludes :Thing ;
    :rangeIncludes :Person .
"""


def _build_fixture_graph() -> rdflib.Graph:
    g = rdflib.Graph(bind_namespaces="core")
    g.parse(data=FIXTURE_TTL, format="turtle")
    return g


class TestModelTermsFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.graph = _build_fixture_graph()
        self.version = VersionItem("30.1", "2026-09-16")
        self.vocab = VocabularyLoader(self.graph, version=self.version).load()

    def test_type_fields(self) -> None:
        person = self.vocab.terms[SDO.Person]
        self.assertIsInstance(person, SchemaType)
        self.assertEqual(person.id, "Person")
        self.assertEqual(person.label, "Person")
        self.assertEqual(person.comment, "A person.")
        self.assertEqual(person.supers, (SDO.Thing,))
        self.assertEqual(
            person.equivalents,
            (URIRef("http://xmlns.com/foaf/0.1/Person"),),
        )
        self.assertEqual(
            person.source,
            (URIRef("http://www.w3.org/wiki/WebSchemas/SchemaDotOrgSources#source_rNews"),),
        )
        self.assertEqual(
            person.contributor,
            (URIRef("https://schema.org/docs/collab/rNews"),),
        )
        with self.assertRaises(ValidationError):
            person.label = "Mutated"  # type: ignore[misc]

    def test_property_fields(self) -> None:
        alumni_of = self.vocab.terms[SDO.alumniOf]
        assert isinstance(alumni_of, SchemaProperty)
        self.assertEqual(alumni_of.id, "alumniOf")
        self.assertEqual(alumni_of.supers, (SDO.name,))
        self.assertEqual(alumni_of.domainIncludes, (SDO.Person,))
        self.assertEqual(alumni_of.rangeIncludes, (SDO.Thing,))
        self.assertEqual(alumni_of.inverseOf, (SDO.alumni,))

        actors = self.vocab.terms[SDO.actors]
        assert isinstance(actors, SchemaProperty)
        self.assertEqual(actors.supersededBy, (SDO.actor,))
        self.assertEqual(self.vocab.supersedes[SDO.actor], (SDO.actors,))

    def test_datatype_and_boolean_literals(self) -> None:
        self.assertIsInstance(self.vocab.terms[SDO.DataType], DataType)
        self.assertIsInstance(self.vocab.terms[SDO.Boolean], DataType)
        self.assertIsInstance(self.vocab.terms[SDO["True"]], DataTypeValue)
        self.assertIsInstance(self.vocab.terms[SDO["False"]], DataTypeValue)
        for uri in (SDO.DataType, SDO.Boolean, SDO["True"], SDO["False"]):
            self.assertEqual(self.vocab.kind_of(uri), TermKind.DATATYPE)
        self.assertEqual(
            self.vocab.subs[SDO.DataType],
            (SDO.Boolean, SDO.Text),
        )
        self.assertEqual(
            self.vocab.subs[SDO.Boolean],
            (SDO["False"], SDO["True"]),
        )
        self.assertEqual(self.vocab.ancestors[SDO.Boolean], (SDO.DataType,))
        self.assertEqual(
            self.vocab.ancestors[SDO["True"]],
            (SDO.Boolean, SDO.DataType),
        )
        self.assertEqual(
            self.vocab.parent_paths(SDO["True"]),
            (("DataType", "Boolean", "True"),),
        )

    def test_enumeration_and_values(self) -> None:
        self.assertEqual(
            {u for u, k in self.vocab.kinds.items() if k == TermKind.ENUMERATION},
            {SDO.Enumeration, SDO.DayOfWeek},
        )
        monday = self.vocab.terms[SDO.Monday]
        assert isinstance(monday, EnumerationValue)
        self.assertEqual(monday.id, "Monday")
        self.assertEqual(self.vocab.enumeration_parents(monday), (SDO.DayOfWeek,))
        self.assertEqual(
            self.vocab.enumeration_members[SDO.DayOfWeek],
            (SDO.Monday,),
        )

    def test_reverse_indexes_and_closure(self) -> None:
        self.assertEqual(
            self.vocab.declared_properties[SDO.Person],
            (SDO.alumniOf,),
        )
        self.assertEqual(
            self.vocab.expected_type_for[SDO.Person],
            (SDO.actor, SDO.actors, SDO.alumni),
        )
        self.assertEqual(
            self.vocab.ancestors[SDO.Patient],
            (SDO.Person, SDO.Thing),
        )
        self.assertEqual(
            self.vocab.all_properties[SDO.Patient],
            (SDO.actor, SDO.actors, SDO.alumni, SDO.alumniOf, SDO.name),
        )

    def test_immutability(self) -> None:
        with self.assertRaises(TypeError):
            self.vocab.terms[SDO.Thing] = self.vocab.terms[SDO.Person]  # type: ignore[index]
        with self.assertRaises(TypeError):
            self.vocab.kinds[SDO.Thing] = TermKind.PROPERTY  # type: ignore[index]

    def test_layers_and_equality(self) -> None:
        self.assertEqual(self.vocab.terms[SDO.Person].layer, "core")
        self.assertEqual(self.vocab.terms[SDO.Patient].layer, "health-lifesci")
        self.assertEqual(self.vocab.terms[SDO.PendingWidget].layer, "pending")
        self.assertEqual(self.vocab.terms[SDO.RetiredWidget].layer, "attic")
        self.assertFalse(self.vocab.terms[SDO.Person].is_retired())
        self.assertTrue(self.vocab.terms[SDO.RetiredWidget].is_retired())
        multi = SchemaType(
            uri=SDO.MultiRetired,
            isPartOf=(
                URIRef("https://archive.schema.org"),
                URIRef("https://attic.schema.org"),
            ),
        )
        self.assertTrue(multi.is_retired())
        self.assertEqual(multi.layer, "attic")
        live = self.vocab.without_retired()
        self.assertNotIn(SDO.RetiredWidget, live.terms)
        self.assertNotIn(SDO.RetiredWidget, live.subs[SDO.Thing])
        self.assertEqual(len(live.terms), len(self.vocab.terms) - 1)

        reordered_graph = rdflib.Graph(bind_namespaces="core")
        for triple in reversed(list(self.graph)):
            reordered_graph.add(triple)
        vocab2 = VocabularyLoader(reordered_graph, version=self.version).load()
        self.assertEqual(self.vocab, vocab2)

        mutated_graph = _build_fixture_graph()
        mutated_graph.add((SDO.name, SDO.rangeIncludes, SDO.Person))
        vocab3 = VocabularyLoader(mutated_graph, version=self.version).load()
        self.assertNotEqual(self.vocab.term(SDO.name), vocab3.term(SDO.name))

    def test_rejects_http_schema_org_uris(self) -> None:
        http_graph = rdflib.Graph(bind_namespaces="core")
        http_graph.parse(
            data='<http://schema.org/Person> a <http://www.w3.org/2000/01/rdf-schema#Class> .',
            format="turtle",
        )
        with self.assertRaisesRegex(ValueError, "Expected https://"):
            VocabularyLoader(http_graph).load()

    def test_ignores_external_classes_with_blank_node_superclasses(self) -> None:
        graph = _build_fixture_graph()
        ext_cls = URIRef("http://example.org/ExternalRestrictionClass")
        bnode = rdflib.BNode()
        graph.add((ext_cls, RDF.type, RDFS.Class))
        graph.add((ext_cls, RDFS.subClassOf, bnode))
        graph.add((ext_cls, SDO.source, Literal("plain-text-source")))

        vocab = VocabularyLoader(graph).load()
        self.assertNotIn(ext_cls, vocab.terms)
        self.assertIn(SDO.Person, vocab.terms)

    def test_rejects_hierarchy_cycle(self) -> None:
        graph = _build_fixture_graph()
        graph.add((SDO.Thing, RDFS.subClassOf, SDO.Patient))
        with self.assertRaisesRegex(ValueError, "Cycle in hierarchy"):
            VocabularyLoader(graph).load()

    def test_datatype_value_predicates_and_direct_subclass_instances(self) -> None:
        graph = _build_fixture_graph()
        graph.parse(
            data=(
                "@prefix : <https://schema.org/> .\n"
                "@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ":True owl:equivalentClass <http://example.org/True> ; :supers :Thing .\n"
                ':BareVal a :DataType ; rdfs:label "BareVal" ; owl:equivalentClass <http://example.org/Bare> .\n'
                ':SubDT a rdfs:Class ; rdfs:subClassOf :DataType ; rdfs:label "SubDT" .\n'
                ':SubVal a :SubDT ; rdfs:label "SubVal" .\n'
            ),
            format="turtle",
        )
        vocab = VocabularyLoader(graph).load()

        true_term = vocab.terms[SDO["True"]]
        self.assertIsInstance(true_term, DataTypeValue)
        self.assertEqual(true_term.supers, ())
        self.assertEqual(true_term.equivalents, (URIRef("http://example.org/True"),))

        bare = vocab.terms[SDO.BareVal]
        self.assertIsInstance(bare, DataTypeValue)
        self.assertEqual(bare.equivalents, (URIRef("http://example.org/Bare"),))
        self.assertEqual(vocab.ancestors[SDO.BareVal], (SDO.DataType,))

        sub_val = vocab.terms[SDO.SubVal]
        self.assertIsInstance(sub_val, DataTypeValue)
        self.assertEqual(vocab.kind_of(SDO.SubDT), TermKind.DATATYPE)
        self.assertEqual(
            vocab.parent_paths(SDO.SubVal),
            (("DataType", "SubDT", "SubVal"),),
        )

    def test_dual_typed_property_and_datatype_non_datatype_rdf_type(self) -> None:
        graph = _build_fixture_graph()
        graph.parse(
            data=(
                "@prefix : <https://schema.org/> .\n"
                "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                ':propBool a rdf:Property, :Boolean ; rdfs:label "propBool" ; :domainIncludes :Thing .\n'
                ':WeirdDT a :DataType, rdfs:Class, :DayOfWeek ; rdfs:label "WeirdDT" .\n'
            ),
            format="turtle",
        )
        vocab = VocabularyLoader(graph).load()

        self.assertIsInstance(vocab.terms[SDO.propBool], SchemaProperty)
        self.assertEqual(vocab.kind_of(SDO.propBool), TermKind.PROPERTY)

        self.assertEqual(vocab.kind_of(SDO.WeirdDT), TermKind.DATATYPE)
        self.assertNotIn(SDO.WeirdDT, vocab.subs.get(SDO.DayOfWeek, ()))
        self.assertEqual(vocab.ancestors[SDO.WeirdDT], (SDO.DataType,))

    def test_parent_paths_guards_enum_value_cycle(self) -> None:
        graph = _build_fixture_graph()
        graph.add((SDO.DayOfWeek, RDFS.subClassOf, SDO.Monday))
        graph.add((SDO.DayOfWeek, RDFS.subClassOf, SDO.name))
        vocab = VocabularyLoader(graph).load()
        self.assertNotIn(SDO.Monday, vocab.parents[SDO.DayOfWeek])
        self.assertNotIn(SDO.name, vocab.parents[SDO.DayOfWeek])
        self.assertEqual(
            vocab.parent_paths(SDO.Monday),
            (("Thing", "Intangible", "Enumeration", "DayOfWeek", "Monday"),),
        )


class TestVocabularyLoaderRealGraph(unittest.TestCase):
    def test_real_vocabulary_counts(self) -> None:
        files = Issues(InputLayout(constants.PROJECT_ROOT)).get_ttl_files()
        graph = GraphLoader().load(files)
        vocab = VocabularyLoader(graph).load()

        counts = vocab.term_counts()
        self.assertIn(counts["Type"], range(700, 1500))
        self.assertIn(counts["Property"], range(1200, 2500))
        self.assertIn(counts["Enumeration"], range(70, 200))
        self.assertIn(counts["Enumerationvalue"], range(400, 1000))
        self.assertGreaterEqual(counts["Datatype"], 18)
        self.assertEqual(counts["All"], len(vocab.terms))
        self.assertEqual(
            sum(v for k, v in counts.items() if k != "All"),
            counts["All"],
        )
        by_kind = collections.Counter(vocab.kinds.values())
        for kind in (
            TermKind.TYPE,
            TermKind.PROPERTY,
            TermKind.DATATYPE,
            TermKind.ENUMERATION,
            TermKind.ENUMERATIONVALUE,
        ):
            self.assertEqual(counts[kind.value], by_kind[kind])


if __name__ == "__main__":
    unittest.main()
