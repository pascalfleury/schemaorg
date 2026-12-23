from __future__ import annotations

import itertools
import unittest

from schemaorg.renderers.tree_renderer import (
    shorten_on_sentence,
    strip_html_tags,
)

SENTENCE = "The quick brown fox jumps over the lazy dog."


class TestStripHtmlTags(unittest.TestCase):
    def testEmpty(self) -> None:
        self.assertEqual(strip_html_tags(""), "")

    def testTag(self) -> None:
        self.assertEqual(strip_html_tags("<strong>Yay!</strong>"), "Yay!")

    def testNoTag(self) -> None:
        self.assertEqual(strip_html_tags("今日は"), "今日は")


class TestShortenOnSentence(unittest.TestCase):
    def setUp(self) -> None:
        self.text = " ".join(itertools.repeat(SENTENCE, 10))

    def testEmpty(self) -> None:
        self.assertEqual(shorten_on_sentence(""), "")

    def testNoCut(self) -> None:
        self.assertEqual(
            shorten_on_sentence(self.text, length_hint=1000), self.text
        )

    def testCuts(self) -> None:
        self.assertEqual(
            shorten_on_sentence(self.text, length_hint=10),
            "The quick brown fox jumps over the lazy dog...",
        )

    def testStripsWhitespaceBeforeLengthCheck(self) -> None:
        self.assertEqual(
            shorten_on_sentence(f"{' ' * 30}{SENTENCE}  ", length_hint=50),
            SENTENCE,
        )


if __name__ == "__main__":
    unittest.main()
