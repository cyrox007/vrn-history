"""Metric rules: historical symbols are data, not modern search aliases."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from scripts.ocr_pilot import distance, errors, normalized, verified_file


class OCRPilotMetricTests(unittest.TestCase):
    def test_unicode_and_whitespace(self):
        self.assertEqual(normalized("ѣ  і\r\nѳ  ъ"), "ѣ і ѳ ъ")
        self.assertEqual(errors("ἁ\n ѳ", "α\u0314 ѳ"),
                         dict(characters=3, character_errors=0, words=2, word_errors=0))

    def test_historical_letters_and_case_are_errors(self):
        self.assertEqual(errors("Ѳеодоръ", "Феодор")["character_errors"], 2)
        self.assertEqual(errors("Мѣсто", "место")["character_errors"], 2)
        self.assertEqual(errors("слово, слово", "слово слово")["word_errors"], 1)

    def test_edit_distance_empty_or_extra(self):
        self.assertEqual(distance("abc", ""), 3)
        self.assertEqual(distance("", "abc"), 3)
        self.assertEqual(distance("kitten", "sitting"), 3)
        with self.assertRaises(ValueError):
            errors(" ", "literal")

    def test_bounds_and_frozen_input(self):
        with self.assertRaises(ValueError):
            distance("a" * 5000, "b" * 5000)
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data = b"example"
            (root / "reference.txt").write_bytes(data)
            digest = sha256(data).hexdigest()
            self.assertEqual(verified_file(root, "reference.txt", digest, len(data)), data)
            with self.assertRaises(ValueError):
                verified_file(root, "reference.txt", "0" * 64, len(data))
            with self.assertRaises(ValueError):
                verified_file(root, "reference.txt", digest, len(data) - 1)
