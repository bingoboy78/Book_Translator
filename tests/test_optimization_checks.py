import unittest,tempfile
from pathlib import Path
from booktranslate.quality import assess
from booktranslate.workflow import flags_for


class OptimizationChecks(unittest.TestCase):
    def test_ai_term_declensions_do_not_trigger_retranslation_of_correct_russian(self):
        from booktranslate.quality import term_present
        for target,text in [('обучающие данные','Размер обучающих данных достаточен.'),('языковая модель','Работа языковых моделей.'),
                            ('модель','Переобучение моделей.'),('признаки','Количество признаков.'),('классификация','Для классификации.')]:
            with self.subTest(target=target):self.assertTrue(term_present(target,text))
        self.assertFalse(term_present('модель','Моделирование процесса.'))
        self.assertFalse(term_present('обучающие данные','Обученные сотрудники ввели данные.'))
    def test_equivalent_percent_ranges_keep_units_and_values(self):
        for source,target in [('Use 10% to 20%.','Используйте 10–20%.'),('Use 10% to 20%.','Используйте от 10 до 20 %.'),
                              ('Use -10% to -5%.','Используйте от -10 до -5%.'),('Use 1.5% to 2.5%.','Используйте 1,5–2,5%.')]:
            with self.subTest(target=target):self.assertNotIn('numbers_changed',assess(source,target))
        for target in ('Используйте 10–30%.','Используйте 10–20‰.','Используйте 10% до 20.','Используйте -10–20%.','Используйте 10% -20%.','Используйте 10 -20%.'):
            with self.subTest(target=target):self.assertIn('numbers_changed',assess('Use 10% to 20%.',target))

    def test_cross_part_duplication_is_flagged_but_source_repetition_is_preserved(self):
        a='Понимание отношения пользователей к ИИ необходимо для разработки удобных интерфейсов.'
        unit={'parts':[{'id':'a','source':'Measurable impacts and opportunities for automation.'},
                       {'id':'b','source':'Understanding user trust and experience is essential for effective interfaces.'}]}
        self.assertIn('repeated_fragment',flags_for(unit,{'a':a,'b':a},[]))
        unit['parts'][0]['source']=unit['parts'][1]['source']
        self.assertNotIn('repeated_fragment',flags_for(unit,{'a':a,'b':a},[]))

    def test_targeted_rows_decode_metadata_and_refuse_missing_ids(self):
        from booktranslate.store import Store
        from booktranslate.model import Config,Block
        base=Path(__file__).parent/'.tmp';base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            root=Path(tmp);src=root/'s.pdf';src.write_bytes(b'source')
            with Store.create(root/'job',src,Config(),{},[Block('a','First','text','p1',{'key':'value'}),Block('b','Second','text','p1')]) as s:
                statements=[];s.db.set_trace_callback(statements.append)
                result=s.rows_for(['b'])
                self.assertEqual(set(result),{'b'});self.assertEqual(result['b']['meta'],{})
                self.assertEqual(result['b']['flags'],[])
                self.assertTrue(all('WHERE id IN' in q for q in statements if q.startswith('SELECT')))
                with self.assertRaises(KeyError):s.rows_for(['missing'])

    def test_split_flags_treats_glossary_as_soft_and_catches_final_repeated_sentence(self):
        from booktranslate.quality import split_flags, term_present
        critical, soft = split_flags(['glossary:prompt engineering', 'too_long', 'numbers_changed', 'repeated_sentence'])
        self.assertEqual(critical, ['numbers_changed', 'repeated_sentence'])
        self.assertEqual(soft, ['glossary:prompt engineering', 'too_long'])
        self.assertTrue(term_present('проектирование запросов к модели', 'Основы проектирования запросов к модели.'))
        self.assertTrue(term_present('семантический поиск', 'Получение документов с помощью семантического поиска.'))
        sent = 'Это достаточно длинное предложение, которое случайно повторилось в самом конце.'
        self.assertIn('repeated_sentence', assess('Long sentence repeated twice at the end.', sent + ' ' + sent))
        self.assertNotIn('no_russian', assess('abhj3k', 'abhj3k'))
        self.assertIn('no_russian', assess('English sentence', 'English sentence'))
