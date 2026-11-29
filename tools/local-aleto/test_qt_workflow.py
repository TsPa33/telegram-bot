from unittest import TestCase

from qt_workflow import classify


class OptimizationRulesTest(TestCase):
    def test_component_context_and_critical_source_attributes(self):
        data = dict(part_name='Фара передня ліва Volvo XC60', category='Кузов',
                    subcategory='Оптика', oem='OEM-123', price_uah='2500.00')
        product, issues = classify(data,{})
        self.assertEqual(issues,[])
        self.assertEqual((product['canonical_type'],product['side'],product['position']),
                         ('Фара','ліва','передня'))
        self.assertEqual((product['oem'],product['price_uah'],product['original_category']),
                         ('OEM-123','2500.00','Кузов'))
        uncertain, review = classify({**data,'part_name':'Кронштейн фари Volvo XC60'}, {})
        self.assertEqual(uncertain['canonical_type'],'')
        self.assertTrue(review)

    def test_offer_summary_retains_conflicting_variants_and_collapses_history(self):
        from qt_workflow import summarize
        common = dict(source_article='1014587',canonical_type='Фара',part_name='Фара',
                      oem='OEM-123',source_url='https://aleto.ua/detail/1014587/',side='ліва')
        group = [({**common,'price_uah':'2500.00','category':'Кузов'},[]),
                 ({**common,'price_uah':'2400.00','category':'Освітлення'},[])]
        self.assertEqual(len(list(summarize(group))),1)
        self.assertEqual(len(list(summarize(group+[({**common,'side':'права'},[])]))),2)

    def test_visor_hook_keeps_driver_position_separate(self):
        from qt_workflow import classify
        record = dict(part_name='Гачок кріплення водійського козирка Volvo XC90',category='Салон',
                      subcategory='Козирки',source_article='TEST',oem='')
        output,issues=classify(record,{})
        self.assertFalse(issues)
        self.assertEqual(output['canonical_type'],'Гачок кріплення сонцезахисного козирка')
        self.assertEqual(output['technical_features']['seat_position'],['driver'])
        self.assertEqual(output['side'],'')
