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

    def test_rejects_oversized_input(self):
        with self.assertRaises(ValueError):
            parse_source_lines("x" * (512 * 1024 + 1))


if __name__ == "__main__":
    unittest.main()
