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
