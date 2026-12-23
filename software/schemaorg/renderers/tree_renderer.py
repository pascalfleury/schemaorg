"""JSON-LD class-hierarchy tree renderer for website documentation."""

from __future__ import annotations

import json
import re
from typing import Any

from rdflib.term import URIRef

from schemaorg import markdown
from schemaorg.model import Vocabulary
from schemaorg.renderers.canonicalize import sort_dict
from schemaorg.sdo_uri import SDO, SdoUri

_HTML_TAG_RE: re.Pattern[str] = re.compile(r"<[^<]+?>")
_SENTENCE_END_RE: re.Pattern[str] = re.compile(r"[.!?](\s|$)")


def strip_html_tags(source: str) -> str:
    """Strip all HTML tags from source."""
    return _HTML_TAG_RE.sub("", source) if source else ""


def shorten_on_sentence(source: str, length_hint: int = 250) -> str:
    """Shorten source at a sentence boundary near length_hint."""
    if not source:
        return ""
    source = source.strip()
    if len(source) <= length_hint:
        return source
    for match in _SENTENCE_END_RE.finditer(source):
        end_pos = match.start() + 1
        if end_pos > length_hint:
            return f"{source[:end_pos]}.."
    return f"{source[:length_hint]}.."


def _tree_node(
    vocab: Vocabulary,
    uri: URIRef,
    visitset: set[URIRef],
    term_dict: dict[str, Any] | None = None,
) -> dict[str, Any]:
    termdesc = vocab.term(uri)
    if termdesc is None:
        raise ValueError(f"No description for term {uri}")

    node: dict[str, Any] = term_dict if term_dict is not None else {}
    rendered_comment = (
        markdown.Markdown.parse(termdesc.comment, wpre="/").strip()
        if termdesc.comment
        else ""
    )
    node.update({
        "@type": "rdfs:Class",
        "@id": f"schema:{termdesc.id}",
        "name": termdesc.label or termdesc.id,
        "description": shorten_on_sentence(strip_html_tags(rendered_comment)),
    })

    if termdesc.supers:
        sups = [
            f"schema:{u.term_name()}" if (u := SdoUri(sup)).is_sdo() else str(sup)
            for sup in termdesc.supers
        ]
        node["rdfs:subClassOf"] = sups[0] if len(sups) == 1 else sups

    layer = termdesc.layer
    if layer in ("pending", "attic"):
        node[layer] = True

    if uri not in visitset:
        visitset.add(uri)
        children = [
            _tree_node(vocab, sub, visitset)
            for sub in vocab.subs.get(uri, ())
            if vocab.term(sub) is not None
        ]
        if children:
            node["children"] = children
    return node


def render_jsonld_tree(vocab: Vocabulary) -> str:
    """JSON-LD class hierarchy rooted at schema:Thing for docs/tree.jsonld."""
    context: dict[str, Any] = {
        "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
        # Legacy output: no trailing slash.
        "schema": str(SdoUri.for_layer()),
        "rdfs:subClassOf": {"@type": "@id"},
        "description": "rdfs:comment",
        "children": {"@reverse": "rdfs:subClassOf"},
    }
    data = _tree_node(
        vocab, SDO.Thing, visitset=set(), term_dict={"@context": context}
    )
    return json.dumps(sort_dict(data), indent=3)
