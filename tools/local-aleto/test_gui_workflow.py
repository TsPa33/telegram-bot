"""Functional Windows acceptance, rendered on native Qt with a public XC60 snapshot."""
from contextlib import closing
import csv
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase, skipUnless
from unittest.mock import patch

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtWidgets import QMessageBox, QPushButton
except ImportError:
    QT = False
else:
    QT = True

import batch_store
import collector
import crawl_store
import qt_workflow as workflow


class WarehouseFixture:
    """Deterministic client transport for the native Windows UI acceptance."""
    actor_id = 'isolated-test-operator'
    connected = True

    def __init__(self):
        self.jobs = {}
        self.committed = []

    def canonical_catalogue(self, params, notify):
        assert params['manufacturer']=='Volvo' and params['model']=='XC60'
        return [{'canonical_type_id':'type','name':'Фара Volvo XC60'}]

    def studio_profiles(self):
        return list(workflow.OPERATIONS)

    def upload_catalogue(self, raw, filename, *, profile):
        rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        count = len({r['source_article'] for r in rows})
        assert rows and profile=='prices'
        assert all(r['manufacturer']=='Volvo' and (r['price_uah'] or r['price_usd']) for r in rows)
        remote = f'fixture-{len(self.jobs)+1:04d}'
        self.jobs[remote] = dict(id=remote,format='studio-'+profile,status='uploaded',
            report={'counts':{'offers':{'inserted':count,'updated':0},
                              'prices':{'inserted':count,'updated':0}},
                    'unresolved_total':0,'skipped_rows':0,'committed':False},preview_token='b'*64)
        return self.jobs[remote]

    def catalogue_job(self, job):
        return dict(self.jobs[job])

    def preview_catalogue(self, job):
        self.jobs[job]['status'] = 'ready'
        return dict(self.jobs[job])

    def apply_catalogue(self, job, token, *, confirm):
        assert confirm and token == self.jobs[job]['preview_token']
        self.committed.append(job)
        self.jobs[job].update(status='applied',report={**self.jobs[job]['report'],'committed':True})
        return dict(self.jobs[job])


ROOT = 'https://aleto.ua/car/volvo-xc60-2018-2023/'
OTHER = 'https://aleto.ua/ua/car/volvo-xc90-16-/'


def seed_xc60():
    data = json.loads(Path(__file__).with_name('fixtures').joinpath('xc60-public.json').read_text(encoding='utf-8'))
    with closing(workflow.connect()) as db,db:
        db.execute("""INSERT INTO jobs(id,manufacturer,model,generation,catalogue,status,created_at)
                    VALUES (1,'Volvo','XC60','II',?,'completed','2026-11-27T09:35:00Z')""",(ROOT,))
        db.execute("INSERT INTO pages VALUES (1,?,'done',0)",(ROOT,))
        crawl_store.save_records(db,1,ROOT,data)
        db.execute("""INSERT INTO collection_runs(job_id,mode,started_at,finished_at,status,processed)
                    VALUES (1,'collect','2026-11-27T09:35:00Z','2026-11-27T09:35:04Z','completed',1)""")
    with closing(workflow.connect()) as db:
        directory = [dict(manufacturer='Volvo',model='XC90',generation='II',first_year=2016,
                          last_year=None,url=OTHER),
                     dict(manufacturer='Volvo',model='XC60',generation='II',first_year=2018,
                          last_year=2023,url=ROOT)]
        batch_store.replace_directory(db,directory)
        batch_store.enqueue(db,directory[:1])
        batch_store.claim(db,'selected')
    return len(data)


@skipUnless(QT,'PySide6 dependency required for the native GUI acceptance')
class GUIWorkflowTest(TestCase):
    def test_xc60_library_optimization_comparison_preview_and_apply(self):
        from qt_studio import Studio, application, selected
        app = application()
        fixture = WarehouseFixture()
        with TemporaryDirectory() as temporary, patch.object(collector,'DATA_DIR',Path(temporary)), patch.object(
                collector,'DB_PATH',Path(temporary)/'catalogue.sqlite3'):
            count = seed_xc60()
            window = Studio(fixture)
            self.addCleanup(window.close)
            window.show()
            app.processEvents()
            screen = app.primaryScreen().availableGeometry()
            window.resize(min(1440,screen.width()),min(900,screen.height()))
            window.move(screen.topLeft()+QPoint(0,0))

            def capture(name):
                app.processEvents()
                target = os.getenv('CARPOT_SCREENSHOTS')
                if target:
                    folder = Path(target)
                    folder.mkdir(parents=True,exist_ok=True)
                    self.assertTrue(window.grab().save(str(folder/f'{name}.png')))

            def click(text):
                widget = next((b for b in window.pages[window.screen].findChildren(QPushButton) if b.text()==text),None)
                self.assertIsNotNone(widget,text)
                self.assertTrue(widget.isEnabled(),text)
                widget.click()
                app.processEvents()

            def wait(screen):
                expires = time.monotonic()+12
                while time.monotonic()<expires:
                    app.processEvents()
                    if not window.task_busy:
                        break
                    time.sleep(0.02)
                self.assertEqual(window.screen,screen,window.status.text())

            capture('01-overview')
            click('Відкрити бібліотеку')
            self.assertEqual(window.rows[1]['articles'],count)
            capture('02-library')
            from PySide6.QtWidgets import QTableWidget
            window.pages['library'].findChild(QTableWidget).selectRow(0)
            click('Відкрити каталог')
            self.assertEqual(window.detail_id,1)
            capture('03-vehicle')
            click('Оптимізувати каталог')
            wait('optimize')
            with closing(workflow.connect()) as db:
                stats = db.execute('SELECT * FROM qt_optimization').fetchone()
                self.assertEqual(stats['input_count'],count)
                self.assertGreater(stats['review_count'],0)
            capture('04-optimization')
            window.show_page('batch')
            self.assertIn('XC90',window.batch_stats.text())
            capture('05-batch')
            window.show_page('optimize')
            click('Порівняти вибрані з CarPot')
            wait('compare')
            click('Перейти до Preview')
            self.assertEqual(selected(window.sync_table),[])
            window.sync_table.selectRow(0)
            self.assertEqual(selected(window.sync_table),[1])
            status = window.status.text()
            window.parser.events.put(('status','Volvo XC90 · активна сторінка'))
            window.poll()
            self.assertEqual(window.status.text(),status)
            self.assertEqual(selected(window.sync_table),[1])
            capture('06-synchronization')
            click('Побудувати Preview')
            wait('result')
            self.assertEqual(fixture.committed,[])
            self.assertGreater(len(window.preview_plan[2]),0)
            capture('07-preview')
            with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Yes):
                click('Застосувати всі перевірені записи')
            wait('result')
            self.assertTrue(fixture.committed)
            self.assertTrue(window.applied_report[0][2]['committed'])
            capture('08-import-result')
            window.resize(760,500)
            app.processEvents()
            self.assertTrue(window.scroll.isVisible())
            self.assertTrue(window.nav['sync'].isVisible())
            self.assertEqual(window.minimumWidth(),760)
            window.close()
            app.processEvents()
