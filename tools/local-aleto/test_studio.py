from contextlib import closing
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock

import normalization
import price_sync
import studio_store
from test_local_store import app, build_v1


class StudioTest(TestCase):
    def test_resume_and_confirm_fresh_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            app.DATA_DIR = Path(directory)
            app.DB_PATH = app.DATA_DIR / 'local_aleto.sqlite3'
            build_v1(app.DB_PATH)
            with closing(app.connect_db()) as db:
                report = {'counts': {'prices': {'inserted': 1}}, 'skipped_rows': 0}
                ready = {'status': 'ready', 'report': report, 'preview_token': 'a'*64}
                remote = Mock()
                remote.upload_catalogue.return_value = {'id': 'one'}
                remote.catalogue_job.return_value = ready
                remote.preview_catalogue.return_value = ready
                remote.apply_catalogue.return_value = {'status': 'applied', 'report': {'committed': True}}
                batches, skipped = price_sync.batch_rows(db,1,app.build_export_row,app.CSV_COLUMNS)
                self.assertEqual((len(batches), skipped), (1, 0))
                result = price_sync.preview(db,remote,1,batches,lambda _:None)
                self.assertEqual(len(result),1)
                self.assertTrue(remote.upload_catalogue.call_args.kwargs['price_only'])
            with closing(app.connect_db()) as db:
                result = price_sync.preview(db,remote,1,batches,lambda _:None)
                self.assertEqual(remote.upload_catalogue.call_count,1)
                remote.preview_catalogue.return_value = {**ready,'report':{'different': True}}
                with self.assertRaises(ValueError):
                    price_sync.apply(db,remote,result,lambda _:None)
                remote.apply_catalogue.assert_not_called()
                remote.preview_catalogue.return_value = ready
                price_sync.apply(db,remote,result,lambda _:None)
                self.assertEqual(studio_store.metrics(db)['synced'],1)
                remote.apply_catalogue.assert_called_once_with('one','a'*64,confirm=True)

    def test_synonyms_do_not_strip_qualifiers(self):
        self.assertEqual(normalization.normalize('Зеркало правое  в сборе'), 'Дзеркало праве в сборе')
        self.assertEqual(normalization.normalize('HV АКБ'), 'HV акумулятор')
        self.assertEqual(normalization.normalize('Дверная карта задняя'), 'Обшивка дверей задня')
        self.assertEqual(normalization.normalize('engine control unit B4204'), 'Блок керування двигуном B4204')
