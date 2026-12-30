import unittest

from app.services.source_import import parse_source_lines


class SourceImportParserTests(unittest.TestCase):
    def test_parses_plain_urls_and_named_rows(self):
        items, errors = parse_source_lines(
            "# comment\n"
            "Primary,https://example.com/tvbox.json\n"
            "Backup|https://backup.example/config.json\n"
            "https://third.example/api\n"
        )
        self.assertEqual(
            items,
            [
                (2, "Primary", "https://example.com/tvbox.json"),
                (3, "Backup", "https://backup.example/config.json"),
                (4, "third.example", "https://third.example/api"),
            ],
        )
        self.assertEqual(errors, [])

    def test_skips_invalid_and_duplicate_lines(self):
        items, errors = parse_source_lines(
            "not-a-url\n"
            "https://example.com/config.json\n"
            "https://example.com/config.json\n"
        )
        self.assertEqual(len(items), 1)
        self.assertEqual([item["line"] for item in errors], ["1", "3"])

    def test_mixed_formats_and_duplicates_preserve_first_occurrence(self):
        items, errors = parse_source_lines(
            "https://plain.example/api\\n"
            "Named,https://named.example/config\\n"
            "Pipe|https://pipe.example/tvbox\\n"
            "Again|https://plain.example/api\\n"
        )
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0][1], "plain.example")
        self.assertEqual(items[1][1], "Named")
        self.assertEqual(items[2][1], "Pipe")
        self.assertEqual(errors[0]["line"], "4")

    def test_accepts_input_at_512_kib_boundary(self):
        prefix = "https://example.com/"
        line = prefix + "a" * (512 * 1024 - len(prefix))
        items, errors = parse_source_lines(line)
        self.assertEqual(len(items), 1)
        self.assertEqual(errors, [])

    def test_rejects_oversized_input(self):
        with self.assertRaises(ValueError):
            parse_source_lines("x" * (512 * 1024 + 1))


if __name__ == "__main__":
    unittest.main()
