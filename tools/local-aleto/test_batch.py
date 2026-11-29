from contextlib import closing
import json
from pathlib import Path
import queue
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import aleto_directory
import batch_store
from batch_panel import selected_entries
from test_local_store import app

BMW='https://aleto.ua/ua/car/bmw-3-g20-19-/'
AUDI='https://aleto.ua/ua/car/audi-a4-b9-2016-2021/'
SECOND=BMW+'page-2/'
HTML="""<ul><li><a href="/ua/mark/bmw/3/">3 Series</a><ul>
<li><a href="/ua/car/bmw-3-g20-19-/">3 Series G20 2019 - 2026</a></li>
</ul></li></ul>"""


def entry(name, model, url):
    return dict(manufacturer=name,model=model,generation='',first_year=None,last_year=None,url=url)


def record(article, url):
    return dict(source_article=article,part_name='Зеркало правое',oem='X',price_uah='100.00',
                price_usd='',observed_at='2026-11-29T10:00:00+00:00',category='Кузов',
                subcategory='Дзеркала',source_page=url,source_url='https://aleto.ua/detail/test/',condition='used')


class BatchTest(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(setattr,app,'DATA_DIR',app.DATA_DIR)
        self.addCleanup(setattr,app,'DB_PATH',app.DB_PATH)
        app.DATA_DIR=Path(temp.name)
        app.DB_PATH=app.DATA_DIR/'local_aleto.sqlite3'
        self.rows=[entry('BMW','3 Series',BMW),entry('Audi','A4',AUDI)]

    def test_directory_from_sitemap_and_hierarchy(self):
        raw=('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
             '<url><loc>https://aleto.ua/ua/mark/bmw/</loc></url>'
             '<url><loc>https://aleto.ua/car/bmw-3-g20-19-/</loc></url></urlset>').encode()
        client=Mock()
        client.read.side_effect=[raw,HTML.encode()]
        rows=aleto_directory.discover(client,['https://aleto.ua/sitemap-categories.xml'],1000,
                                      app.source_url,app.decode_html_page,lambda text:None)
        self.assertEqual(rows,[{**entry('Bmw','3 Series',BMW),'generation':'G20','first_year':2019,'last_year':2026}])
        with closing(app.connect_db()) as db:
            batch_store.replace_directory(db,rows)
            self.assertTrue(batch_store.pref(db,'directory_updated_at'))
            self.assertEqual(batch_store.directory(db)[0]['model'],'3 Series')
            with self.assertRaises(ValueError):
                batch_store.replace_directory(db,[])
            self.assertEqual(len(batch_store.directory(db)),1)

    def test_selection_order_duplicates_and_recover(self):
        self.assertEqual(selected_entries(self.rows,'many',['BMW','Audi'],[]),self.rows)
        self.assertEqual(selected_entries(self.rows,'model',{'BMW'},self.rows[:1]),self.rows[:1])
        with closing(app.connect_db()) as db:
            self.assertEqual(batch_store.enqueue(db,self.rows),2)
            self.assertEqual(batch_store.enqueue(db,self.rows),0)
            first=batch_store.claim(db,'alphabet')
            self.assertEqual(first['url'],AUDI)
            self.assertIsNone(batch_store.claim(db,'selected'))
        with closing(app.connect_db()) as db:
            batch_store.recover(db)
            self.assertEqual(db.execute("SELECT status FROM batch_queue WHERE id=?",(first['id'],)).fetchone()[0],'paused')
            with db:
                batch_store.finish(db,first['id'],'completed')
            self.assertEqual(batch_store.enqueue(db,self.rows),0)
            self.assertEqual(batch_store.claim(db,'selected')['url'],BMW)

    def test_worker_lock_excludes_second_instance(self):
        with batch_store.worker_lock(app.DB_PATH):
            with self.assertRaises(ValueError):
                with batch_store.worker_lock(app.DB_PATH):
                    self.fail('second lock acquired')

    def worker(self, fetch):
        owner=app.MainWindow.__new__(app.MainWindow)
        owner.busy=False
        owner.stop=threading.Event()
        owner.cancel_requested=False
        owner.batch_source=SimpleNamespace(read=fetch)
        owner.events=queue.Queue()
        owner.job_id=None
        owner.status=Mock()
        owner.workflow_hint=Mock()
        owner._set_busy=Mock()
        return owner

    def test_real_existing_crawler_pause_resume_and_price_refresh(self):
        calls=[]
        def initially(url,*_):
            calls.append(url)
            if url==SECOND:
                raise app.SourceError('SOURCE_HTTP_403')
            return b'fixture'
        def extract(_body,url):
            return ([record('a' if url==BMW else 'b',url)], [SECOND] if url==BMW else [],0,1)
        with closing(app.connect_db()) as db:
            batch_store.enqueue(db,[self.rows[0]])
            row=batch_store.claim(db,'selected')
        class Inline:
            def __init__(self, *, target, daemon):
                self.target=target
            def start(self):
                self.target()
        with patch.object(app.threading,'Thread',Inline),patch.object(app,'decode_html_page',return_value=('fixture',0)),patch.object(app,'extract_page',side_effect=extract):
            owner=self.worker(initially)
            owner.start(batch=dict(row))
            self.assertEqual(calls,[BMW,SECOND])
            with closing(app.connect_db()) as db:
                paused=db.execute('SELECT * FROM batch_queue').fetchone()
                self.assertEqual((paused['status'],paused['pages']),('paused',1))
                self.assertTrue(batch_store.pref(db,'blocked'))
                self.assertIsNone(batch_store.claim(db,'selected'))
                self.assertEqual(db.execute('SELECT count(*) FROM catalogue_records').fetchone()[0],1)
                with db:
                    batch_store.set_pref(db,'blocked','')
                    batch_store.set_pref(db,'mode','optimize')
                    db.execute("UPDATE batch_queue SET status='queued'")
                resumed=batch_store.claim(db,'selected')
            recovered=Mock(return_value=b'fixture')
            self.worker(recovered).start(batch=dict(resumed))
            recovered.assert_called_once_with(SECOND,app.MAX_BYTES_PAGE,('text/html',))
            with closing(app.connect_db()) as db:
                finished=db.execute('SELECT * FROM batch_queue').fetchone()
                self.assertEqual((finished['status'],finished['pages'],finished['offers']),('completed',2,2))
                self.assertEqual(db.execute("SELECT count(*) FROM batch_normalized WHERE status='review'").fetchone()[0],2)
                self.assertEqual(batch_store.enqueue(db,[self.rows[0]]),0)
                self.assertEqual(batch_store.enqueue(db,[self.rows[0]],refresh=True),1)
                refresh=batch_store.claim(db,'selected')
            updated=Mock(return_value=b'fixture')
            self.worker(updated).start(batch=dict(refresh))
            self.assertEqual([call.args[0] for call in updated.call_args_list],[BMW,SECOND])
            with closing(app.connect_db()) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM catalogue_records').fetchone()[0],2)
                self.assertEqual(db.execute('SELECT count(*) FROM collection_runs').fetchone()[0],3)

    def test_transient_network_retry_and_denial(self):
        source=Mock()
        source.read.side_effect=[app.SourceError('SOURCE_HTTP_503'),b'ok']
        stop=Mock()
        stop.wait.return_value=False
        self.assertEqual(app.batch_read(source,BMW,stop),b'ok')
        stop.wait.assert_called_once_with(3)
        source.reset_mock()
        source.read.side_effect=app.SourceError('SOURCE_HTTP_429')
        with self.assertRaises(app.SourceError):
            app.batch_read(source,BMW,stop)
        self.assertEqual(source.read.call_count,1)

    def test_automatic_prices_are_bound_to_persisted_operator_consent(self):
        owner=self.worker(Mock())
        owner.catalogue_client=SimpleNamespace(connected=True,actor_id='another-user')
        with closing(app.connect_db()) as db,db:
            db.execute("""INSERT INTO jobs(id,manufacturer,model,generation,catalogue,status,created_at)
                          VALUES (1,'BMW','3','',?,'completed','2026-11-29')""",(BMW,))
            batch_store.set_pref(db,'mode','auto')
            batch_store.set_pref(db,'auto_actor','approved-user')
        with closing(app.connect_db()) as db:
            with self.assertRaisesRegex(ValueError,'поточного користувача'):
                owner._batch_postprocess(db,1,'completed')
            self.assertEqual(db.execute('SELECT count(*) FROM studio_sync').fetchone()[0],0)


    def test_coordinator_schedules_next_after_each_completed_catalogue(self):
        with closing(app.connect_db()) as db:
            batch_store.enqueue(db,self.rows)
        owner=self.worker(Mock())
        owner.batch_active=True
        owner.batch_lock=None
        owner.batch_entry=None
        scheduled=[]
        owner.root=SimpleNamespace(after=lambda delay,callback:scheduled.append(callback))
        seen=[]

        def complete(*, batch):
            seen.append(batch['url'])
            with closing(app.connect_db()) as db,db:
                self.assertEqual(db.execute("SELECT count(*) FROM batch_queue WHERE status='running'").fetchone()[0],1)
                batch_store.finish(db,batch['id'],'completed')
            owner._batch_done(False)

        owner.start=complete
        owner._batch_next()
        while scheduled:
            scheduled.pop(0)()
        self.assertEqual(seen,[BMW,AUDI])
        self.assertFalse(owner.batch_active)
