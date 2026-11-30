import unittest
from uuid import uuid4
from app.services.master_catalogue_import import build_import
from app.services.master_catalogue_bridge import warehouse_record

class MasterImportTests(unittest.TestCase):
    def setUp(self):
        self.m=dict(id=str(uuid4()),code='TEST',category='BODY',subcategory='Двері',name='Двері')
        self.w=warehouse_record('Кузов','Двері','Двері')
    def test_default_defers(self):
        self.assertEqual(build_import([self.m],[self.w],{})['deferred'],1)
    def test_reuse(self):
        a={self.m['id']:dict(action='reuse',warehouse_id=self.w['id'],evidence='reviewed')}
        p=build_import([self.m],[self.w],a)
        self.assertEqual(p['rows'][0]['warehouse_id'],self.w['id'])
        self.assertEqual(p,build_import([self.m],[self.w],a))
    def test_reject_create_duplicate(self):
        a={self.m['id']:dict(action='create',category='Кузов',subcategory='Двері',name='Двері',evidence='reviewed')}
        self.assertEqual(build_import([self.m],[self.w],a)['rows'][0]['action'],'reuse')
    def test_create_new(self):
        a={self.m['id']:dict(action='create',category='Кузов',subcategory='Двері',name='Двері',evidence='reviewed')}
        self.assertEqual(build_import([self.m],[],a)['rows'][0]['warehouse_id'],self.w['id'])
    def test_reject_unknown(self):
        with self.assertRaises(ValueError):build_import([self.m],[self.w],{'missing':{}})

    def test_duplicate_approved_name(self):
        other={**self.m,'id':str(uuid4()),'code':'OTHER'}
        a={self.m['id']:dict(action='create',category='Кузов',subcategory='Двері',name='Двері',evidence='reviewed'),other['id']:dict(action='create',category='Кузов',subcategory='Інше',name='Двері',evidence='reviewed')}
        with self.assertRaises(ValueError):build_import([self.m,other],[],a)
