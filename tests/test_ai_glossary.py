import unittest
from pathlib import Path
from booktranslate.quality import load_glossary,relevant_terms,assess


class AiGlossaryTests(unittest.TestCase):
    def entries(self):return load_glossary(Path(__file__).resolve().parents[1]/'glossary.example.json')

    def test_ai_terms_and_existing_domains_are_present(self):
        entries=self.entries();by={e['source'].lower():e for e in entries}
        self.assertGreaterEqual(len(entries),280);self.assertEqual(len(by),len(entries))
        for term in ('product discovery','requirements elicitation','machine learning','large language model',
                     'retrieval-augmented generation','prompt injection','data leakage','model drift','reinforcement learning'):
            self.assertIn(term,by)
        self.assertNotEqual(by['accuracy']['target'],by['precision']['target'])
        self.assertEqual(by['recall']['target'],'полнота')

    def test_ambiguous_words_do_not_force_ml_sense_in_general_prose(self):
        entries=self.entries()
        selected=relevant_terms('Her recall and inference were impressive.','a personal recollection',entries)
        self.assertFalse({'recall','inference'}&{e['source'].lower() for e in selected})
        selected=relevant_terms('The precision and recall of the classifier improved.','classification metrics',entries)
        self.assertTrue({'precision','recall'}<={e['source'].lower() for e in selected})

    def test_longer_term_does_not_impose_wrong_short_term_but_separate_occurrence_survives(self):
        entries=[{'source':'validation','target':'валидация'}, {'source':'validation set','target':'валидационный набор данных'}]
        selected=relevant_terms('Use a validation set.','training',entries)
        self.assertEqual([e['source'] for e in selected],['validation set'])
        selected=relevant_terms('Validation uses a validation set.','training',entries)
        self.assertEqual({e['source'] for e in selected},{'validation','validation set'})
        self.assertFalse(assess('Use a validation set.','Используйте валидационный набор данных.',relevant_terms('Use a validation set.','',entries)))
