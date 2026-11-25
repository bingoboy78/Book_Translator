import unittest
from booktranslate import translation


class ModelSelectionTests(unittest.TestCase):
    def test_selects_installed_translategemma_without_prompt(self):
        select = translation.select_installed_model
        self.assertEqual(select([{'name':'llama3:latest'}, {'name':'translategemma:4b'}]), 'translategemma:4b')
        self.assertEqual(select([{'name':'translategemma:4b'}, {'name':'translategemma:12b'}]), 'translategemma:12b')
        self.assertEqual(select([{'name':'translategemma:latest'}]), 'translategemma:latest')
        for entries in ([], [{'name':'llama3:latest'}]):
            with self.assertRaisesRegex(translation.TranslationError, 'TranslateGemma'):
                select(entries)
