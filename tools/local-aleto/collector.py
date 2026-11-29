# -*- coding: utf-8 -*-
"""CarPot Local Aleto — local Windows GUI and safe staging CSV handoff.

Uses only Python standard library. Scrapes only the selected public Aleto
catalogue, respects robots.txt and crawl delays, and never bypasses HTTP 403.
No credentials are collected or stored. Catalogue upload remains the existing
browser-authenticated, preview-first staging workflow.
"""
from __future__ import annotations

import codecs
import csv
from datetime import datetime, timezone
from contextlib import closing
from html.parser import HTMLParser
from io import BytesIO
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import sqlite3
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, unquote
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import local_store
import studio_store
import batch_store
import crawl_store
import aleto_directory
import price_sync
from normalization import normalize
from catalogue_client import CatalogueClient

JOB_STATUS = {
    'queued': 'Очікує продовження', 'paused': 'Призупинено', 'failed': 'Помилка збору',
    'partial': 'Потрібна перевірка', 'completed': 'Збір завершено', 'limited': 'Досягнуто ліміту',
    'cancelled': 'Скасовано',
}

APP_NAME = 'CarPot Local Aleto'
VERSION = '2.0.0'
CARPOT_URL = 'https://confident-sparkle-warehouse-staging.up.railway.app/administration/catalogue/import'
SEED_DB = Path(__file__).resolve().parent / 'migration' / 'local_aleto.sqlite3'
DATA_DIR = Path(os.getenv('LOCALAPPDATA', str(Path.home()))) / 'CarPot' / 'LocalAleto'
DB_PATH = DATA_DIR / 'local_aleto.sqlite3'
USER_AGENT = 'CarPotCatalogueWorker/1.0'
MIN_INTERVAL_SECONDS = 3
MAX_BYTES_PAGE = 512 * 1024
MAX_BYTES_ROBOTS = 128 * 1024
MAX_BYTES_SITEMAP = 8 * 1024 * 1024
MAX_PAGES = 1000
MAX_RECORDS = 50000
MAX_CSV_BYTES = 8 * 1024 * 1024  # Warehouse has a separate 16-MiB hard limit
MAX_CSV_ROWS = 2000
REQUEST_TIMEOUT = 20
SITEMAPS = (
    'https://aleto.ua/sitemap-categories.xml',
    'https://aleto.ua/sitemap-categories-new.xml',
)
CSV_COLUMNS = (
    'schema_version', 'source', 'source_article', 'manufacturer', 'model',
    'generation', 'year_from', 'year_to', 'category', 'subcategory',
    'part_name', 'oem', 'condition', 'side', 'position', 'price_uah',
    'price_usd', 'source_url', 'observed_at', 'source_record',
)
PROHIBITED_PATH = {'personal', 'register', 'cart', 'search', 'search-adv'}
DARK = '#101821'
PANEL = '#192532'
FIELD = '#243341'
TEXT = '#F2F5F7'
MUTED = '#A7B5C1'
ACCENT = '#00B5A4'
SITEMAP_NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
PRODUCTION_YEARS = re.compile(r'(?:^|-)((?:19|20)\d{2})(?:-((?:19|20)\d{2}))?(-?)$')
SHORT_YEARS = re.compile(r'(?:^|-)(\d{2})-(?:(\d{2}))?$')


def clean(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def source_url(url, base=None):
    if not isinstance(url, str) or not url or len(url) > 2000 or '\\' in url or '\ufffd' in url or any(ord(c) < 33 for c in url):
        raise ValueError('Некоректна адреса джерела')
    resolved = urljoin(base, url) if base else url
    parsed = urlsplit(resolved)
    if (parsed.scheme != 'https' or parsed.hostname not in ('aleto.ua', 'www.aleto.ua')
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or parsed.fragment):
        raise ValueError('Дозволено лише публічні HTTPS-сторінки aleto.ua')
    parts = unquote(parsed.path).lower().split('/')
    if any(x in ('.', '..') or x in PROHIBITED_PATH for x in parts):
        raise ValueError('Ця частина сайту недоступна для збору')
    return resolved


def catalogue_url(url):
    result = source_url(url)
    if not re.fullmatch(r'/(?:ua/)?car/[a-z0-9-]+/', urlsplit(result).path, re.I):
        raise ValueError('Вкажіть посилання на каталог автомобіля /car/.../')
    return result


def within_catalogue(target, root):
    """Keep only selected model URLs, allowing Aleto's RU/UA locale switch."""
    a, b = urlsplit(target), urlsplit(root)
    if a.hostname != b.hostname or a.scheme != b.scheme or a.scheme != 'https':
        return False

    def catalogue_model(path):
        pieces = path.strip('/').split('/')
        if pieces and pieces[0] == 'ua':
            pieces = pieces[1:]
        if len(pieces) < 2 or pieces[0] != 'car':
            return None
        return pieces[1].lower()

    return bool(catalogue_model(b.path)
                and catalogue_model(a.path) == catalogue_model(b.path))



def _make_slug(value):
    # Account for Cyrillic brand names entered by accident: user can also paste
    # the exact catalogue URL, which remains the most reliable selection.
    return re.sub(r'[^a-z0-9]+', '-', value.lower()).strip('-')


def _nearest_year(short, year):
    return year + (short - year + 50) % 100 - 50


def find_candidates(xml, manufacturer, model, year=None, generation=''):
    if len(xml) > MAX_BYTES_SITEMAP:
        raise ValueError('Завеликий sitemap')
    decoded = xml.decode('utf-8-sig')
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', decoded, re.I):
        raise ValueError('Некоректний sitemap')
    brand_key = _make_slug(manufacturer)
    model_key = _make_slug(model)
    # VIN decoders may already include the make in the model (e.g. 'Polestar 2').
    # Avoid 'polestar-polestar-2', which hides valid Aleto catalogue links.
    key_prefix = model_key if model_key == brand_key or model_key.startswith(brand_key + '-') else brand_key + '-' + model_key
    gen_key = _make_slug(generation)
    found = {}
    source = ElementTree.iterparse(BytesIO(xml), events=('start', 'end'))
    _, root = next(source)
    if root.tag != SITEMAP_NS + 'urlset':
        raise ValueError('Некоректний формат sitemap')
    for event, item in source:
        if event != 'end' or item.tag != SITEMAP_NS + 'url':
            continue
        raw = item.findtext(SITEMAP_NS + 'loc')
        root.clear()
        if not raw:
            continue
        try:
            url = source_url(raw.strip())
        except ValueError:
            continue
        parsed = urlsplit(url)
        match = re.fullmatch(r'/(?:ua/)?car/([a-z0-9-]+)/?', parsed.path)
        if not match or parsed.query:
            continue
        slug = match.group(1)
        if slug != key_prefix and not slug.startswith(key_prefix + '-'):
            continue
        suffix = slug[len(key_prefix):]
        y = PRODUCTION_YEARS.search(suffix)
        first = int(y.group(1)) if y else None
        last = int(y.group(2)) if y and y.group(2) else first
        if y and y.group(3):
            last = None
        if not y:
            y = SHORT_YEARS.search(suffix)
            if y:
                first = _nearest_year(int(y.group(1)), year or 2000)
                last = _nearest_year(int(y.group(2)), first) if y.group(2) else None
                if last is not None and last < first:
                    first = last = None
        if year and ((first and year < first) or (last and year > last)):
            continue
        variant = suffix[:y.start()] if y else suffix
        if gen_key and variant and f'-{gen_key}-' not in variant + '-':
            continue
        existing = found.get(slug)
        if not existing or parsed.path.startswith('/ua/') and '/ua/' not in existing:
            found[slug] = url
    return [found[k] for k in sorted(found)]


def find_brand_page_candidates(html, page_url, manufacturer, model, year=None, generation=''):
    """Find catalogues linked on Aleto's public manufacturer page.

    The sitemap can omit recently added catalogues. Reuse the same URL and
    model/year checks rather than trusting arbitrary manufacturer-page links.
    """
    if len(html) > 2 * 1024 * 1024:
        raise ValueError('Завелика сторінка марки')
    links = set()

    class Links(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag != 'a' or len(links) >= 10000:
                return
            href = dict(attrs).get('href')
            if not href:
                return
            try:
                url = source_url(href, page_url)
            except ValueError:
                return
            if re.fullmatch(r'/(?:ua/)?car/[a-z0-9-]+/?', urlsplit(url).path):
                links.add(url)

    links_parser = Links(convert_charrefs=True)
    links_parser.feed(html.decode('utf-8-sig'))
    links_parser.close()
    root = ElementTree.Element(SITEMAP_NS + 'urlset')
    for url in sorted(links):
        item = ElementTree.SubElement(root, SITEMAP_NS + 'url')
        ElementTree.SubElement(item, SITEMAP_NS + 'loc').text = url
    return find_candidates(ElementTree.tostring(root, encoding='utf-8'),
                           manufacturer, model, year, generation)


class SourceError(Exception):
    pass


class SourceClient:
    def __init__(self, stop_event=None):
        self.stop = stop_event or threading.Event()
        self.next_at = 0.0
        self.policies = {}

    def _sleep(self):
        while time.monotonic() < self.next_at:
            if self.stop.wait(min(0.2, max(0.0, self.next_at - time.monotonic()))):
                raise InterruptedError('Збір призупинено')
        if self.stop.is_set():
            raise InterruptedError('Збір призупинено')

    def _curl_get(self, url, max_size, types):
        """On Windows reuse the curl.exe HTTP/1.1 client that was verified locally."""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix='response-', suffix='.tmp',
                                         dir=DATA_DIR, delete=False) as temporary:
            path = Path(temporary.name)
        try:
            args = [shutil.which('curl.exe'), '--http1.1', '--location',
                    '--proto', '=https', '--proto-redir', '=https',
                    '--max-redirs', '3', '--silent', '--show-error',
                    '--max-time', str(REQUEST_TIMEOUT), '--connect-timeout', '10',
                    '--max-filesize', str(max_size),
                    '-A', USER_AGENT,
                    '-H', 'Accept-Encoding: identity',
                    '-H', 'Accept: text/html,application/xml,text/xml,text/plain;q=0.8',
                    '--output', str(path), '--write-out',
                    '%{http_code}\n%{content_type}\n%{url_effective}', url]
            result = subprocess.run(args, capture_output=True, check=False,
                                    creationflags=0x08000000 if os.name == 'nt' else 0,
                                    timeout=REQUEST_TIMEOUT + 5)
            metadata = result.stdout.decode('utf-8', 'replace').splitlines()
            if len(metadata) < 3:
                raise SourceError('curl.exe: ' + result.stderr.decode('utf-8', 'replace')[:180])
            status, kind, effective = metadata[-3:]
            source_url(effective)
            if status != '200':
                raise SourceError('SOURCE_HTTP_' + status)
            if result.returncode:
                raise SourceError('curl.exe: ' + result.stderr.decode('utf-8', 'replace')[:180])
            content_type = kind.split(';')[0].strip().lower()
            if content_type not in types:
                raise SourceError('Неочікуваний тип відповіді: ' + content_type)
            if path.stat().st_size > max_size:
                raise SourceError('Сторінка перевищує ліміт розміру')
            return response_data(path.read_bytes(), kind)
        except subprocess.TimeoutExpired:
            raise SourceError('Перевищено час очікування curl.exe') from None
        finally:
            path.unlink(missing_ok=True)

    def _get(self, url, max_size, types):
        self._sleep()
        try:
            if os.name == 'nt' and shutil.which('curl.exe'):
                return self._curl_get(url, max_size, types)
            request = Request(url, headers={
                'User-Agent': USER_AGENT,
                'Accept-Encoding': 'identity',
                'Accept': 'text/html,application/xml,text/xml,text/plain;q=0.8',
            })
            with urlopen(request, timeout=REQUEST_TIMEOUT) as reply:
                source_url(reply.geturl())  # Reject redirects off the approved source.
                content_type = reply.headers.get_content_type()
                if content_type not in types:
                    raise SourceError('Неочікуваний тип відповіді: ' + content_type)
                if reply.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                    raise SourceError('Непідтримуване стиснення відповіді')
                data = reply.read(max_size + 1)
                if len(data) > max_size:
                    raise SourceError('Розмір сторінки перевищує ліміт')
                return response_data(data, reply.headers.get('Content-Type', content_type))
        except HTTPError as exc:
            raise SourceError(f'SOURCE_HTTP_{exc.code}') from None
        except URLError as exc:
            raise SourceError('Помилка мережі: ' + str(exc.reason)[:120]) from None
        except TimeoutError:
            raise SourceError('Перевищено час очікування відповіді') from None
        finally:
            self.next_at = time.monotonic() + MIN_INTERVAL_SECONDS

    def read(self, url, max_size, types):
        url = source_url(url)
        host = urlsplit(url).hostname
        if host not in self.policies:
            robots = f'https://{host}/robots.txt'
            text = self._get(robots, MAX_BYTES_ROBOTS, ('text/plain',)).decode('utf-8-sig')
            if not any(x.lower().startswith('user-agent:') for x in text.splitlines()):
                raise SourceError('Не вдалося перевірити robots.txt')
            policy = RobotFileParser()
            policy.parse(text.splitlines())
            self.policies[host] = policy
        policy = self.policies[host]
        if not policy.can_fetch(USER_AGENT, url):
            raise SourceError('ROBOTS_DISALLOWED: збір цієї сторінки заборонено')
        delay = policy.crawl_delay(USER_AGENT) or 0
        rate = policy.request_rate(USER_AGENT)
        if rate and rate.requests:
            delay = max(delay, rate.seconds / rate.requests)
        try:
            return self._get(url, max_size, types)
        finally:
            self.next_at = max(self.next_at, time.monotonic() + delay)



class HtmlBytes(bytes):
    def __new__(cls, data, content_type):
        value = super().__new__(cls, data)
        match = re.search(r'\bcharset\s*=\s*["\']?([a-zA-Z0-9_-]+)', content_type, re.I)
        value.charset = match.group(1) if match else ''
        return value


def response_data(data, content_type):
    return HtmlBytes(data, content_type) if content_type.split(';', 1)[0].strip().lower() == 'text/html' else data


def source_blocked(error):
    text=str(error)
    return text.startswith(('SOURCE_HTTP_401','SOURCE_HTTP_403','SOURCE_HTTP_429',
                            'ROBOTS_DISALLOWED','Не вдалося перевірити robots.txt'))


def batch_read(source, url, stop, *, read=None):
    read = read or source.read
    for attempt in range(3):
        try:
            return read(url,MAX_BYTES_PAGE,('text/html',))
        except SourceError as error:
            text=str(error)
            transient=text.startswith(('SOURCE_HTTP_000','SOURCE_HTTP_408','SOURCE_HTTP_5','Помилка мережі',
                                       'Перевищено час очікування','curl.exe:'))
            if attempt==2 or not transient or source_blocked(error):
                raise
            if stop.wait(3 * (2 ** attempt)):
                raise InterruptedError('Чергу призупинено')


class Node:
    def __init__(self, tag, attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    def text(self):
        return clean(' '.join(x.text() if isinstance(x, Node) else x for x in self.children))

    def all(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.all()

    def has(self, cls):
        return cls in self.attrs.get('class', '').split()

    def find(self, cls=None, tag=None, attr=None):
        return next((x for x in self.all() if (not cls or x.has(cls))
                     and (not tag or x.tag == tag)
                     and (not attr or attr in x.attrs)), None)


class HTMLTree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node('root')
        self.stack = [self.root]
        self.nodes = 0

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if self.nodes > 25000 or len(self.stack) > 90:
            raise SourceError('Сторінка HTML занадто складна')
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in ('area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link',
                       'meta', 'param', 'source', 'track', 'wbr'):
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def price_text(value, currency):
    suffix = {'uah': r'(?:грн\.?|₴|UAH)', 'usd': r'(?:\$|USD)'}[currency]
    text = clean(value)
    if not text:
        return ''
    match = re.fullmatch(r'(\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*' + suffix, text, re.I)
    if not match:
        raise ValueError('Некоректний формат ціни')
    from decimal import Decimal
    amount = Decimal(re.sub(r'[ \u00a0\u202f]', '', match.group(1)).replace(',', '.'))
    if not amount.is_finite() or amount <= 0 or amount > Decimal('9999999999.99'):
        raise ValueError('Некоректне значення ціни')
    return str(amount.quantize(Decimal('0.01')))


def decode_html_page(raw):
    """Use BOM, HTTP charset, then HTML meta; tolerate isolated bad bytes."""
    if not isinstance(raw, bytes):
        raise TypeError('HTML має бути байтовим вмістом')
    declared = re.search(
        rb'<meta\b[^>]{0,500}?\bcharset\s*=\s*["\']?\s*([a-zA-Z0-9_-]+)',
        raw[:8192], re.I,
    )
    header = getattr(raw, 'charset', '')
    meta = declared.group(1).decode('ascii') if declared else ''
    charset = header or meta or 'utf-8'
    has_utf16_bom = raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    if raw.startswith(codecs.BOM_UTF8):
        charset = 'utf-8-sig'
    elif has_utf16_bom:
        charset = 'utf-16'
    if charset.lower() == 'win-1251':
        charset = 'cp1251'
    try:
        encoding = codecs.lookup(charset).name
    except LookupError:
        encoding = ''
    if encoding not in ('utf-8', 'utf-8-sig', 'utf-16', 'utf-16-le', 'utf-16-be', 'cp1251'):
        raise SourceError('Непідтримуване кодування HTML: ' + charset[:32])
    if encoding == 'utf-16' and not has_utf16_bom:
        encoding = 'utf-16-le'
    try:
        return raw.decode(encoding), 0
    except UnicodeDecodeError:
        repaired = raw.decode(encoding, errors='replace')
        bad = repaired.count('\ufffd')
        if bad > max(50, len(raw) // 500):
            raise SourceError('HTML_ENCODING_MISMATCH: сторінка має забагато пошкоджених символів')
        return repaired, bad


def extract_page(html, url):
    tree = HTMLTree()
    tree.feed(html)
    tree.close()
    cards = [x for x in tree.root.all() if x.has('detail-item')]
    if len(cards) > 1000:
        raise SourceError('На сторінці забагато карток')
    rows, errors = [], 0
    for card in cards:
        try:
            area = card.find(cls='detail-item-title')
            anchor = area.find(tag='a', attr='href') if area else None
            if anchor is None:
                raise ValueError('Не знайдено посилання на товар')
            title = area.text()
            article = oem = ''
            props = card.find(cls='detail-item-chars')
            for item in props.all() if props else []:
                if item.tag != 'small':
                    continue
                bold = item.find(tag='b')
                if bold is None:
                    continue
                label, value = item.text().lower(), bold.text()
                if 'арт' in label:
                    if article and article != value:
                        raise ValueError('Різні артикули')
                    article = value
                elif 'ориг' in label or 'oem' in label:
                    if oem and oem != value:
                        raise ValueError('Різні OEM')
                    oem = value
            if not article or not title:
                raise ValueError('Немає артикула або назви')
            if '\ufffd' in article or '\ufffd' in title or '\ufffd' in oem:
                raise ValueError('Пошкоджене кодування в критичних полях товару')
            category = subcategory = ''
            script = card.find(tag='script')
            if script:
                for key in ('item_category2', 'item_category3'):
                    found = re.search(r'\b' + key + r'\s*:\s*([\'\"])(.*?)\1', script.text())
                    if found:
                        if key == 'item_category2':
                            category = clean(found.group(2))
                        else:
                            subcategory = clean(found.group(2))
            uah, usd = card.find(cls='detail-item-uprice'), card.find(cls='detail-item-price')
            part_link = source_url(anchor.attrs['href'], url)
            condition = card.find(cls='detail-item-labels')
            rows.append(dict(source_article=article, oem=oem, part_name=title,
                             price_uah=price_text(uah.text(), 'uah') if uah else '',
                             price_usd=price_text(usd.text(), 'usd') if usd else '',
                             category=category, subcategory=subcategory,
                             condition=condition.text() if condition else '',
                             source_url=part_link, source_page=url,
                             observed_at=datetime.now(timezone.utc).isoformat()))
        except (ValueError, KeyError, TypeError):
            errors += 1
    # Parse catalogue navigation independently from product card HTML. Aleto
    # mixes /car/ and /ua/car/ paths, and category/page links can be outside
    # product-card containers.
    class CatalogueLinks(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.urls = []
            self.bad = 0
            self.seen = set()

        def handle_starttag(self, tag, attrs):
            if tag != 'a' or len(self.urls) >= 1500:
                return
            options = dict(attrs)
            href = options.get('href')
            if not href:
                return
            rel = options.get('rel', '')
            classes = options.get('class', '').split()
            if not ('detail-cat-item' in classes or 'next' in rel.split()
                    or re.search(r'(?:page-\d+|[?&](?:page|PAGEN_\d+)=\d+|/page/\d+)', href, re.I)):
                return
            try:
                path = href.split('#', 1)[0]
                if not path:
                    return
                candidate = source_url(path, url)
                if within_catalogue(candidate, url) and candidate not in self.seen:
                    self.seen.add(candidate)
                    self.urls.append(candidate)
            except ValueError:
                self.bad += 1

    collector = CatalogueLinks()
    collector.feed(html)
    collector.close()
    links = collector.urls
    errors += collector.bad
    if not cards and not links:
        raise SourceError('UNRECOGNIZED_OR_EMPTY_HTML: жодних товарів або посилань')
    return rows, links, errors, len(cards)


def connect_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    fresh = not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
    if fresh:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            manufacturer TEXT NOT NULL, model TEXT NOT NULL, year INTEGER,
            generation TEXT NOT NULL, catalogue TEXT NOT NULL,
            status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pages (
            job_id INTEGER NOT NULL REFERENCES jobs(id), url TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', errors INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(job_id,url)
        );
        CREATE TABLE IF NOT EXISTS parts (
            job_id INTEGER NOT NULL REFERENCES jobs(id), page TEXT NOT NULL,
            article TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(job_id,page,article)
        );
        CREATE INDEX IF NOT EXISTS parts_by_job ON parts(job_id);
    ''')
    local_store.migrate(con, DB_PATH, fresh=fresh)
    if con.execute('PRAGMA user_version').fetchone()[0] != 20:
        studio_store.prepare(con, DB_PATH, fresh=fresh)
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='batch_queue'").fetchone():
        batch_store.prepare(con)
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='catalogue_category_links'").fetchone():
        crawl_store.prepare(con)
    return con


def job_stats(con, job_id):
    records, unique, priced, oem, ready = con.execute("""
        WITH grouped AS (
            SELECT article,count(*) AS observations,
                   MAX(COALESCE(json_extract(payload,'$.price_uah'),'')<>'' OR
                       COALESCE(json_extract(payload,'$.price_usd'),'')<>'') AS priced,
                   MAX(COALESCE(json_extract(payload,'$.oem'),'')<>'') AS oem,
                   SUM(COALESCE(json_extract(payload,'$.category'),'')<>'' AND
                       COALESCE(json_extract(payload,'$.subcategory'),'')<>'') AS ready
            FROM catalogue_records WHERE job_id=? AND json_valid(payload) GROUP BY article
        )
        SELECT COALESCE(sum(observations),0),count(*),COALESCE(sum(priced),0),
               COALESCE(sum(oem),0),COALESCE(sum(ready),0) FROM grouped
    """,(job_id,)).fetchone()
    pages = dict(con.execute('SELECT status,COUNT(*) FROM pages WHERE job_id=? GROUP BY status',(job_id,)))
    efficiency = con.execute('''SELECT e.* FROM collection_runs r JOIN crawl_efficiency e ON e.run_id=r.id
                                WHERE r.job_id=? ORDER BY r.id DESC LIMIT 1''', (job_id,)).fetchone()
    offers = con.execute("""SELECT count(*) FROM (
        SELECT DISTINCT article,json_extract(payload,'$.part_name'),json_extract(payload,'$.oem'),
            json_extract(payload,'$.source_url'),json_extract(payload,'$.condition'),
            json_extract(payload,'$.price_uah'),json_extract(payload,'$.price_usd')
        FROM catalogue_records WHERE job_id=? AND json_valid(payload))""", (job_id,)).fetchone()[0]
    category_links = con.execute('SELECT count(*) FROM catalogue_category_links WHERE job_id=?',
                                 (job_id,)).fetchone()[0]
    return dict(records=records, unique=unique, offers=offers, prices=priced, oem=oem, ready=ready,
                pages=pages, category_links=category_links, efficiency=dict(efficiency) if efficiency else {})


def _csv_cell(value):
    v = '' if value is None else str(value)
    if v.lstrip()[:1] in ('=', '+', '-', '@') or v.startswith(('\t', '\r', '\n')):
        return "'" + v
    return v


def normalize_part_name(value):
    return normalize(value)


def build_export_row(record, job, rules=None):
    provenance = {
        'article': record['source_article'],
        'title': record['part_name'], 'oem': record['oem'],
        'category': record['category'], 'subcategory': record['subcategory'],
        'source_page': record['source_page'], 'checked_at': record['observed_at'],
        'data_origin': record.get('data_origin', 'public_html_local'), 'parser': VERSION,
    }
    if job['year']:
        provenance['selected_year'] = str(job['year'])
    return {
        'schema_version': '2', 'source': 'aleto',
        'source_article': record['source_article'],
        'manufacturer': job['manufacturer'], 'model': job['model'],
        'generation': job['generation'], 'year_from': '', 'year_to': '',
        'category': record['category'], 'subcategory': record['subcategory'],
        'part_name': normalize(record['part_name'], rules), 'oem': record['oem'],
        'condition': record['condition'], 'side': '', 'position': '',
        'price_uah': record['price_uah'], 'price_usd': record['price_usd'],
        'source_url': record['source_url'], 'observed_at': record['observed_at'],
        'source_record': json.dumps(provenance, ensure_ascii=False, separators=(',', ':')),
    }


def export_csv(job_id, directory):
    dest = Path(directory)
    dest.mkdir(parents=True, exist_ok=True)
    con = connect_db()
    try:
        job = con.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not job:
            raise ValueError('Завдання не знайдено')
        rules = dict(con.execute('SELECT original,canonical FROM name_rules'))
        records = con.execute('SELECT payload FROM catalogue_records WHERE job_id=? ORDER BY rowid', (job_id,)).fetchall()
        ready, rejected = [], []
        for item in records:
            value = json.loads(item['payload'])
            if not value['category'] or not value['subcategory']:
                rejected.append(value)
            else:
                ready.append(build_export_row(value, job, rules))
        if not ready:
            raise ValueError('Немає записів із повною категорією та підкатегорією для імпорту')
        slug = re.sub(r'[^A-Za-z0-9_-]', '-', f"{job['manufacturer']}-{job['model']}-{job['year'] or 'all'}")[:85]
        names = []
        import io
        current = []
        current_bytes = 3  # UTF-8 BOM
        header_buf = io.StringIO(newline='')
        csv.writer(header_buf).writerow(CSV_COLUMNS)
        header_bytes = len(header_buf.getvalue().encode('utf-8'))
        current_bytes += header_bytes

        def encode_row(row):
            output = io.StringIO(newline='')
            writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
            writer.writerow({k: _csv_cell(row[k]) for k in CSV_COLUMNS})
            return len(output.getvalue().encode('utf-8'))

        def flush():
            nonlocal current_bytes
            if not current:
                return
            output = dest / f'CarPot-Aleto-{slug}-{len(names)+1:03}.csv'
            with output.open('w', encoding='utf-8-sig', newline='') as file:
                writer = csv.DictWriter(file, fieldnames=CSV_COLUMNS)
                writer.writeheader()
                for row in current:
                    writer.writerow({k: _csv_cell(row[k]) for k in CSV_COLUMNS})
            names.append(output)
            current.clear()
            current_bytes = 3 + header_bytes

        for value in ready:
            size = encode_row(value)
            if size + 3 + header_bytes > MAX_CSV_BYTES:
                raise ValueError('Один запис перевищує ліміт файлу')
            if current and (len(current) >= MAX_CSV_ROWS or
                            current_bytes + size > MAX_CSV_BYTES):
                flush()
            current.append(value)
            current_bytes += size
        flush()
        if rejected:
            raw_path = dest / f'CarPot-Aleto-{slug}-needs-taxonomy.json'
            raw_path.write_text(json.dumps(rejected, ensure_ascii=False, indent=2), encoding='utf-8')
        return names, len(ready), len(rejected)
    finally:
        con.close()


class Collector:
    """Parser and queue controller driven by a desktop event loop."""

    def _vehicle(self):
        make = clean(self.brand.get())
        model = clean(self.model.get())
        if not make or not model:
            raise ValueError('Вкажи марку і модель автомобіля')
        yr = clean(self.year.get())
        year = int(yr) if yr else None
        if year and not 1886 <= year <= 2100:
            raise ValueError('Рік має бути в межах 1886–2100')
        return make, model, year, clean(self.generation.get())

    def find_catalogues(self):
        if self.busy:
            return
        try:
            make, model, year, gen = self._vehicle()
        except (ValueError, TypeError) as exc:
            self.events.put(('error', str(exc)))
            return
        self.stop.clear()
        self._set_busy(True)
        self.status.set('Пошук каталогів Aleto…')
        def task():
            try:
                source = SourceClient(self.stop)
                found = set()
                for sitemap in SITEMAPS:
                    raw = source.read(sitemap, MAX_BYTES_SITEMAP, ('text/xml', 'application/xml'))
                    found.update(find_candidates(raw, make, model, year, gen))
                if not found:
                    # Aleto's manufacturer directory may list models omitted by sitemaps.
                    brand_url = f'https://aleto.ua/ua/mark/{_make_slug(make)}/'
                    try:
                        page = source.read(brand_url, 2 * 1024 * 1024, ('text/html',))
                        found.update(find_brand_page_candidates(page, brand_url, make, model, year, gen))
                    except (SourceError, UnicodeError, ValueError) as exc:
                        # Searching is advisory; the user can still paste a valid
                        # catalogue URL manually without losing the vehicle.
                        self.events.put(('status', 'Сторінка марки недоступна: ' + str(exc)[:100]))
                self.events.put(('candidates', sorted(found)))
            except InterruptedError:
                self.events.put(('status', 'Пошук зупинено'))
            except Exception as exc:
                self.events.put(('error', str(exc)))
            finally:
                self.events.put(('busy', False))
        threading.Thread(target=task, daemon=True).start()

    def start(self, *, update_prices=False, batch=None):
        if self.busy:
            return
        try:
            if batch:
                make, model, year, gen = (batch[key] for key in ('manufacturer','model','year','generation'))
                url = catalogue_url(batch['url'])
                update_prices = bool(batch['refresh'])
            else:
                make, model, year, gen = self._vehicle()
                url = catalogue_url(clean(self.catalogue.get()))
        except (ValueError, TypeError) as exc:
            if batch:
                with closing(connect_db()) as con, con:
                    batch_store.finish(con,batch['id'],'failed',str(exc))
                self.root.after(0,self._batch_next)
            else:
                self.events.put(('error', str(exc)))
            return
        self.stop.clear()
        self.cancel_requested = False
        current_job = batch['job_id'] if batch else self.job_id
        vehicle_id = None
        if not batch:
            selected = next((row for row in self.vehicles if row['id'] == self.vehicle_id), None)
            if selected and (selected['manufacturer'], selected['model'], selected['year'], selected['generation']) == (make, model, year, gen):
                vehicle_id = self.vehicle_id
        self._set_busy(True)
        self.status.set(f'Збір запчастин · {make} {model}…')
        self.workflow_hint.set('Збір активний. Прогрес і кількість деталей видно в таблиці праворуч.')
        def task():
            batch_state, batch_error, blocked = 'failed', '', False
            collection_committed = False
            try:
                con = connect_db()
                try:
                    if batch:
                        existing = con.execute('SELECT * FROM jobs WHERE id=?',(current_job,)).fetchone()
                        if update_prices and not existing:
                            raise ValueError('У каталозі ще немає зібраних сторінок')
                    else:
                        existing = con.execute("""SELECT * FROM jobs WHERE catalogue=? AND manufacturer=? AND model=?
                            AND COALESCE(year,0)=? AND generation=? AND vehicle_id IS ?
                            AND status IN ('paused','failed','queued','completed','partial','limited')
                            ORDER BY id DESC LIMIT 1""", (url,make,model,year or 0,gen,vehicle_id)).fetchone()
                        if update_prices:
                            existing=con.execute("""SELECT * FROM jobs WHERE id=? AND catalogue=? AND manufacturer=?
                                AND model=? AND year IS ? AND generation=? AND vehicle_id IS ?""",
                                (current_job,url,make,model,year,gen,vehicle_id)).fetchone()
                            if not existing:
                                raise ValueError('Відкрийте збережений збір для цього автомобіля')
                    if update_prices and (not batch or not batch['initialized']):
                        changed=con.execute("UPDATE pages SET status='queued' WHERE job_id=? AND status='done'",
                                            (existing['id'],)).rowcount
                        if not changed:
                            raise ValueError('У завданні ще немає перевірених сторінок')
                    if existing:
                        job_id = existing['id']
                        con.execute('UPDATE jobs SET status=?, error=? WHERE id=?', ('queued', '', job_id))
                        con.execute("UPDATE pages SET status='queued' WHERE job_id=? AND status='failed'", (job_id,))
                        if not update_prices and (not batch or not batch['initialized']) and existing['status'] in ('completed', 'partial', 'limited'):
                            # Reopen the root: detect pages previously missed, keep parts.
                            con.execute("UPDATE pages SET status='queued' WHERE job_id=? AND url=?",
                                        (job_id, url))
                            self.events.put(('log', 'Пошук пропущених сторінок у збереженому зборі'))
                        self.events.put(('log', f'Відновлення завдання #{job_id}'))
                    else:
                        job_id = con.execute('''INSERT INTO jobs(manufacturer,model,year,generation,catalogue,status,created_at,vehicle_id)
                                                VALUES (?,?,?,?,?,?,?,?)''',
                                             (make, model, year, gen, url, 'queued',
                                              datetime.now(timezone.utc).isoformat(), vehicle_id)).lastrowid
                        con.execute('INSERT INTO pages(job_id,url) VALUES (?,?)', (job_id, url))
                        self.events.put(('log', f'Нове завдання #{job_id}'))
                    with con:
                        con.execute("UPDATE collection_runs SET status='interrupted',finished_at=? WHERE job_id=? AND status='running'",
                                    (studio_store.now(),job_id))
                        run_id = studio_store.run_start(con,job_id,update_prices)
                        con.execute('INSERT INTO crawl_efficiency(run_id) VALUES (?)', (run_id,))
                        if batch:
                            con.execute('UPDATE batch_queue SET job_id=?,initialized=1 WHERE id=?',(job_id,batch['id']))
                    if not batch:
                        self.events.put(('job', job_id))
                    source = self.batch_source if batch else SourceClient(self.stop)
                    hit_page_limit = False
                    known = {}
                    for saved in con.execute("""SELECT url,status,errors FROM pages WHERE job_id=?
                                                ORDER BY status='done' AND errors=0 DESC,rowid""", (job_id,)):
                        known.setdefault(crawl_store.page_key(saved['url']), saved['url'])
                    page_count = len(known)
                    aliases = set()
                    seen_articles = {row[0] for row in con.execute(
                        'SELECT DISTINCT article FROM catalogue_records WHERE job_id=?', (job_id,))}
                    run_time = studio_store.now()
                    seen_prices = set()
                    last_update = float('-inf')

                    def read_page(target, *args):
                        with con:
                            con.execute('UPDATE crawl_efficiency SET requests=requests+1 WHERE run_id=?', (run_id,))
                        return source.read(target, *args)
                    while not self.stop.is_set():
                        page = con.execute("SELECT url FROM pages WHERE job_id=? AND status='queued' ORDER BY rowid LIMIT 1", (job_id,)).fetchone()
                        if page is None:
                            break
                        page_url = page['url']
                        key = crawl_store.page_key(page_url)
                        representative = known[key]
                        if representative != page_url and con.execute(
                                "SELECT 1 FROM pages WHERE job_id=? AND url=? AND status='done' AND errors=0",
                                (job_id, representative)).fetchone():
                            with con:
                                con.execute("UPDATE pages SET status='alias',errors=0 WHERE job_id=? AND url=?",
                                            (job_id, page_url))
                                if page_url not in aliases:
                                    aliases.add(page_url)
                                    con.execute('UPDATE crawl_efficiency SET aliases=aliases+1 WHERE run_id=?', (run_id,))
                            continue
                        known[key] = page_url
                        self.events.put(('status', f'{make} {model} · ' + urlsplit(page_url).path))
                        if batch:
                            raw = batch_read(source,page_url,self.stop,read=read_page)
                        else:
                            raw = read_page(page_url, MAX_BYTES_PAGE, ('text/html',))
                        try:
                            data, encoding_warnings = decode_html_page(raw)
                        except SourceError as decoding_error:
                            if not (str(decoding_error).startswith('HTML_ENCODING_')
                                    or str(decoding_error).startswith('Непідтримуване кодування HTML:')):
                                raise
                            # A single malformed catalogue page must not stop
                            # the rest of the already discovered page queue.
                            # Keep it failed for explicit review/retry.
                            with con:
                                con.execute(
                                    "UPDATE pages SET status='failed', errors=1 "
                                    "WHERE job_id=? AND url=?", (job_id, page_url))
                                con.execute('UPDATE collection_runs SET processed=processed+1,errors=errors+1 WHERE id=?',(run_id,))
                            self.events.put(('log', 'Пропущено пошкоджену сторінку: '
                                                    + urlsplit(page_url).path + ' · '
                                                    + str(decoding_error)[:90]))
                            if not batch:
                                self.events.put(('refresh', None))
                            continue
                        records, links, errors, cards = extract_page(data, page_url)
                        if encoding_warnings:
                            self.events.put(('log', f'Увага: виправлено {encoding_warnings} некоректних символів HTML'))
                        articles = {record['source_article'] for record in records}
                        no_new_articles = not (articles - seen_articles)
                        seen_articles.update(articles)
                        previous_alias_count = len(aliases)
                        with con:
                            for record in records:
                                record['observed_at'] = run_time
                                price_key = (record['source_article'], record['price_uah'], record['price_usd'])
                                if price_key not in seen_prices:
                                    local_store.record_prices(con, job_id, record)
                                    seen_prices.add(price_key)
                            offers = crawl_store.save_records(con, job_id, page_url, records)
                            repeated = crawl_store.fingerprint(con, job_id, page_url, offers)
                            for link in links:
                                if update_prices or not within_catalogue(link, url):
                                    continue
                                link_key = crawl_store.page_key(link)
                                if link_key in known:
                                    if known[link_key] != link:
                                        aliases.add(link)
                                    continue
                                if page_count >= MAX_PAGES:
                                    hit_page_limit = True
                                    break
                                con.execute('INSERT INTO pages(job_id,url) VALUES (?,?)', (job_id, link))
                                known[link_key] = link
                                page_count += 1
                            con.execute("""UPDATE crawl_efficiency SET aliases=aliases+?,repeated=repeated+?,
                                           no_new_articles=no_new_articles+?,encoding_warnings=encoding_warnings+?
                                           WHERE run_id=?""",
                                        (len(aliases)-previous_alias_count,repeated,no_new_articles,encoding_warnings,run_id))
                            con.execute('UPDATE pages SET status=?, errors=? WHERE job_id=? AND url=?',
                                        ('done', errors, job_id, page_url))
                            con.execute('UPDATE collection_runs SET processed=processed+1,errors=errors+? WHERE id=?',(errors,run_id))
                        if time.monotonic() - last_update >= 15:
                            last_update = time.monotonic()
                            if batch:
                                with con:
                                    batch_store.progress(con,batch['id'],job_stats(con,job_id))
                            else:
                                self.events.put(('refresh', None))
                        self.events.put(('log', f'{cards} карток; {len(records)} записів; '
                                                f'{len(links)} посилань; артикулів {len(seen_articles)}'))
                        if not update_prices and con.execute(
                                'SELECT count(*) FROM catalogue_records WHERE job_id=?', (job_id,)
                        ).fetchone()[0] >= MAX_RECORDS:
                            self.events.put(('log', 'Досягнуто ліміт записів; збір зупинено'))
                            break
                    with con:
                        crawl_store.finish(con, job_id)
                        if self.stop.is_set():
                            status, error = ('cancelled' if self.cancel_requested else 'paused'), ''
                        else:
                            pending = con.execute("SELECT COUNT(*) FROM pages WHERE job_id=? AND status='queued'", (job_id,)).fetchone()[0]
                            faults = con.execute('SELECT COALESCE(SUM(errors),0) FROM pages WHERE job_id=?', (job_id,)).fetchone()[0]
                            status = 'limited' if hit_page_limit or pending else ('partial' if faults else 'completed')
                            error = 'Деякі сторінки або записи потребують перевірки' if status == 'partial' else ''
                        con.execute('UPDATE jobs SET status=?,error=? WHERE id=?', (status, error, job_id))
                        studio_store.run_finish(con,run_id,status)
                    collection_committed = True
                    batch_state, batch_error = status,error
                    if batch and status in ('completed','partial','limited'):
                        with con:
                            batch_store.progress(con,batch['id'],job_stats(con,job_id))
                        self._batch_postprocess(con,job_id,status)
                    self.events.put(('status', 'Збір: ' + JOB_STATUS.get(status, status)))
                finally:
                    con.close()
            except InterruptedError:
                status = 'cancelled' if self.cancel_requested else 'paused'
                batch_state = status
                if 'job_id' in locals() and not collection_committed:
                    with closing(connect_db()) as db, db:
                        db.execute('UPDATE jobs SET status=? WHERE id=?', (status, job_id))
                        if 'run_id' in locals():
                            studio_store.run_finish(db,run_id,status)
                self.events.put(('status', JOB_STATUS[status]))
            except Exception as exc:
                batch_error = str(exc)
                blocked = bool(batch and source_blocked(exc))
                batch_state = 'paused' if blocked else 'partial' if collection_committed else 'failed'
                self.events.put(('error', batch_error))
                # Failure is not retried automatically; Cloudflare 403 is terminal until operator action.
                try:
                    with closing(connect_db()) as con, con:
                        if 'job_id' in locals() and not collection_committed:
                            con.execute('UPDATE jobs SET status=?,error=? WHERE id=?', ('failed', str(exc)[:300], job_id))
                        if 'run_id' in locals() and not collection_committed:
                            studio_store.run_finish(con,run_id,'failed')
                except Exception:
                    pass
            finally:
                if batch:
                    try:
                        with closing(connect_db()) as con, con:
                            batch_store.finish(con,batch['id'],batch_state,batch_error,blocked=blocked)
                    finally:
                        self.events.put(('busy',False))
                        self.events.put(('batch_done',blocked))
                else:
                    self.events.put(('refresh', None))
                    self.events.put(('busy', False))
        threading.Thread(target=task, daemon=True).start()

    def refresh_directory(self):
        if self.busy:
            return
        self.stop.clear()
        self._set_busy(True)

        def work():
            try:
                source = SourceClient(self.stop)
                entries = aleto_directory.discover(source,SITEMAPS,MAX_BYTES_SITEMAP,source_url,decode_html_page,
                                                    lambda text:self.events.put(('status',text)))
                with closing(connect_db()) as con:
                    batch_store.replace_directory(con,entries)
                self.events.put(('status',f'Довідник оновлено: {len(entries)} каталогів'))
                self.events.put(('directory',None))
            except Exception as error:
                self.events.put(('error',str(error)))
            finally:
                self.events.put(('busy',False))
        threading.Thread(target=work,daemon=True).start()

    def begin_batch(self, *, resume=False):
        if self.busy or self.batch_active:
            return
        lock = batch_store.worker_lock(DB_PATH)
        try:
            lock.__enter__()
        except (ValueError,OSError) as error:
            self.status.set(str(error))
            return
        self.batch_lock = lock
        try:
            with closing(connect_db()) as con:
                batch_store.recover(con)
                if batch_store.pref(con,'blocked') and not resume:
                    self.status.set('Доступ Aleto обмежено. Перевірте джерело перед продовженням.')
                    self._release_batch()
                    return
                if resume:
                    with con:
                        batch_store.set_pref(con,'blocked','')
                        con.execute("UPDATE batch_queue SET status='queued' WHERE status='paused'")
            self.batch_source = SourceClient(self.stop)
            self.batch_active = True
            self._batch_next()
        except (ValueError,OSError,sqlite3.Error) as error:
            self.status.set(str(error))
            self._release_batch()

    def _batch_next(self):
        if not self.batch_active:
            self._release_batch()
            return
        if self.busy:
            self.root.after(300,self._batch_next)
            return
        try:
            with closing(connect_db()) as con:
                order=batch_store.pref(con,'sort','selected')
                row=batch_store.claim(con,order)
        except (OSError,ValueError,sqlite3.Error) as error:
            self.status.set(str(error))
            self._release_batch()
            return
        if row is None:
            self.status.set('Немає завдань, готових до запуску')
            self._release_batch()
            return
        self.batch_entry=row['id']
        self.start(batch=dict(row))

    def _batch_done(self, blocked):
        if blocked or not self.batch_active:
            self._release_batch()
        else:
            self.root.after(0,self._batch_next)

    def _release_batch(self):
        self.batch_active=False
        self.batch_entry=None
        self.batch_source=None
        if self.batch_lock:
            self.batch_lock.__exit__(None,None,None)
            self.batch_lock=None

    def stop_batch(self, *, cancel=False):
        self.batch_active=False
        if self.batch_entry is not None:
            self.cancel_requested=cancel
            self.stop.set()
            self.status.set('Зупинка черги після поточного запиту…')

    def _batch_postprocess(self, con, job_id, status):
        mode=batch_store.pref(con,'mode','collect')
        if mode=='collect':
            return
        batch_store.optimize(con,job_id)
        if mode not in ('preview','auto') or status!='completed' or self.stop.is_set():
            return
        if not self.catalogue_client.connected:
            raise ValueError('Збір збережено. Для Preview потрібна сесія Warehouse Staging.')
        rules=dict(con.execute('SELECT original,canonical FROM name_rules'))
        limits=None
        if mode=='auto':
            actor=batch_store.pref(con,'auto_actor')
            if not actor or actor!=self.catalogue_client.actor_id:
                raise ValueError('Сесію змінено. Погодьте правила автоімпорту для поточного користувача.')
            limits={currency: batch_store.pref(con,'ceiling_'+currency) for currency in ('uah','usd')}
        bundles,skipped=price_sync.batch_rows(con,job_id,lambda row,job:build_export_row(row,job,rules),
                                              CSV_COLUMNS,ceilings=limits)
        if not bundles:
            return
        notify=lambda text:self.events.put(('status',text))
        reviewed=price_sync.preview(con,self.catalogue_client,job_id,bundles,notify,stopped=self.stop.is_set)
        if mode=='auto' and reviewed and not self.stop.is_set():
            if skipped or any(report['skipped_rows'] or report['unresolved_total'] for _,_,report in reviewed):
                raise ValueError('Ціни залишено у Preview: є пропущені або неоднозначні спостереження')
            price_sync.apply(con,self.catalogue_client,reviewed,notify,stopped=self.stop.is_set)

    def pause(self):
        self.stop.set()
        self.status.set('Призупинення після поточного запиту…')

    def cancel(self):
        if self.busy:
            self.cancel_requested = True
            self.stop.set()

