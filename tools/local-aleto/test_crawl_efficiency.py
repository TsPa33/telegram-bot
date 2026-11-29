from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import batch_store
import crawl_store
import test_batch
from test_batch import BMW, entry
from test_local_store import app


class InlineThread:
    def __init__(self, *, target, daemon):
        self.target = target

    def start(self):
        self.target()


def card(article, category, price='100', oem='X'):
    return (f'<div class="detail-item"><div class="detail-item-title">'
            f'<a href="/detail/{article}/">Фара</a></div>'
            f'<div class="detail-item-chars"><small>Арт: <b>{article}</b></small>'
            f'<small>OEM: <b>{oem}</b></small></div>'
            f'<div class="detail-item-uprice">{price} грн</div>'
            f'<script>item_category2:"{category}",item_category3:"Фари"</script></div>')


def link(target):
    return f'<a class="detail-cat-item" href="{target}">Далі</a>'


class CrawlEfficiencyTest(TestCase):
    def test_page_identity_is_conservative(self):
        first = crawl_store.page_key(BMW)
        self.assertEqual(first, crawl_store.page_key(BMW + 'page-1/'))
        self.assertEqual(first, crawl_store.page_key(BMW.replace('aleto.ua', 'ALETO.ua:443')))
        for url in (BMW.replace('/ua/', '/'), BMW + '?', BMW + 'page-2/',
                    BMW + 'page-1/?filter=1', BMW + 'body/page-1/', BMW + 'page-2/page-1/',
                    BMW + '?a=1&b=2', BMW + '?b=2&a=1', BMW + '?page=1',
                    BMW.replace('aleto.ua', 'www.aleto.ua')):
            self.assertNotEqual(first, crawl_store.page_key(url))
        self.assertNotEqual(crawl_store.page_key(BMW + '?a=1&b=2'),
                            crawl_store.page_key(BMW + '?b=2&a=1'))

    def test_header_bom_and_invalid_cp1251_byte(self):
        data = '<meta charset="utf-8"><body>Фара</body>'.encode('cp1251') + b'\x98'
        decoded, warnings = app.decode_html_page(app.HtmlBytes(data, 'text/html; charset="windows-1251"'))
        self.assertIn('Фара', decoded)
        self.assertEqual(warnings, 1)
        text = '<html>Фара</html>'
        self.assertEqual(app.decode_html_page(app.HtmlBytes(text.encode('utf-16'),
                                                            'text/html; charset=windows-1251')), (text, 0))

    def collect(self, directory, *, batch, baseline=False):
        root = BMW
        category = root + 'body/'
        tail = root + '?filter=brakes'
        alias = root + 'page-1/'
        body_alias = category + 'page-1/'
        empty_growth = [root + f'page-{number}/' for number in range(2, 255)]
        root_html = card('A', 'Освітлення') + link(alias + '#products') + link(category) + link(empty_growth[0])
        category_html = card('A', 'Кузов') + link(body_alias)
        docs = {root: root_html, alias: root_html, category: category_html,
                body_alias: category_html, tail: card('A', 'Гальма', '450', 'Y') + card('A', 'Освітлення') + card('B', 'Гальма')}
        for current, next_page in zip(empty_growth, [*empty_growth[1:], tail]):
            docs[current] = card('A', 'Освітлення') + link(next_page)
        seen = []

        def read(url, *_):
            seen.append(url)
            return docs[url].encode('utf-8') + (b'\xff' if url == root else b'')

        with patch.object(app, 'DATA_DIR', directory), patch.object(app, 'DB_PATH', directory/'test.db'):
            job = None
            if batch:
                with closing(app.connect_db()) as db:
                    batch_store.enqueue(db, [entry('BMW','3 Series',root)])
                    job = dict(batch_store.claim(db, 'selected'))
            owner = test_batch.BatchTest.worker(self, read)
            owner._vehicle = lambda: ('BMW','3 Series',None,'')
            owner.catalogue = Mock()
            owner.catalogue.get.return_value = root
            owner.vehicles = []
            identity = (lambda url: url) if baseline else crawl_store.page_key
            with patch.object(app.threading, 'Thread', InlineThread), patch.object(app,'SourceClient',return_value=owner.batch_source), patch.object(crawl_store,'page_key',identity):
                owner.start(batch=job)
            with closing(app.connect_db()) as db:
                errors = [event[1] for event in list(owner.events.queue) if event[0]=='error']
                self.assertEqual(errors, [])
                self.assertEqual(db.execute('SELECT status FROM jobs').fetchone()[0], 'completed')
                if batch:
                    self.assertEqual(db.execute('SELECT status FROM batch_queue').fetchone()[0], 'completed')
                stats = app.job_stats(db, 1)
                self.assertGreaterEqual(stats['efficiency']['no_new_articles'], 253)
                self.assertGreaterEqual(stats['efficiency']['repeated'], 253)
                self.assertEqual(stats['efficiency']['encoding_warnings'], 1)
                self.assertEqual(stats['efficiency']['requests'], len(seen))
                self.assertEqual(stats['efficiency']['aliases'], 0 if baseline else 2)
                self.assertEqual((stats['unique'], stats['offers'], stats['category_links']), (2, 3, 4))
                category_links = {tuple(row) for row in db.execute('SELECT article,category,subcategory FROM catalogue_category_links')}
                offers = {tuple(row) for row in db.execute(
                    """SELECT article,json_extract(payload,'$.oem'),json_extract(payload,'$.price_uah') FROM crawl_offers""")}
                prices = {tuple(row) for row in db.execute('SELECT article,currency,price FROM price_history')}
        self.assertIn(tail, seen)
        return len(seen), (offers, prices, category_links)

    def test_individual_and_batch_preserve_result_and_avoid_alias_fetches(self):
        with TemporaryDirectory() as scratch:
            base = Path(scratch)
            baseline, expected = self.collect(base/'baseline', batch=False, baseline=True)
            self.assertEqual(baseline, 258)
            self.assertIn(('A','Y','450.00'), expected[0])
            self.assertIn(('A','Кузов','Фари'), expected[2])
            for batch in (False, True):
                with self.subTest(batch=batch):
                    count, result = self.collect(base/str(batch), batch=batch)
                    self.assertEqual(count, 256)
                    self.assertEqual(result, expected)
