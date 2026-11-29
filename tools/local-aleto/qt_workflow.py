"""Local optimization, explicit selection and staging import for Catalogue Studio."""
from collections import defaultdict
from contextlib import closing
import csv
from hashlib import sha256
import io
import json
import re

import collector
import price_sync
from crawl_store import json_text
from normalization import normalize, rule_key
from studio_store import now

OPERATIONS = {
    'prices': 'Передати ціни',
    'oem': 'Доповнити OEM',
    'catalogue': 'Доповнити каталог',
    'all': 'Синхронізувати все',
}
TYPES = (
    (r'\b(?:фара|headlamp|headlight)\b', 'Фара', 'Електрика', 'Освітлення'),
    (r'\b(?:дзеркало|mirror)\b', 'Дзеркало', 'Кузов', 'Дзеркала'),
    (r'\b(?:бампер|bumper)\b', 'Бампер', 'Кузов', 'Бампери'),
    (r'\b(?:крило|крыло|fender)\b', 'Крило', 'Кузов', 'Крила'),
    (r'\b(?:двері|дверь|door)\b', 'Двері', 'Кузов', 'Двері'),
    (r'\b(?:акумулятор|battery)\b', 'Акумулятор', 'Електрика', 'Акумулятори'),
    (r'\b(?:блок керування двигуном|ecu)\b', 'Блок керування двигуном', 'Двигун', 'Електроніка двигуна'),
    (r'\b(?:радіатор|радиатор|radiator)\b', 'Радіатор', 'Охолодження', 'Радіатори'),
    (r'\b(?:супорт|суппорт|caliper)\b', 'Гальмівний супорт', 'Гальмівна система', 'Супорти'),
    (r'\b(?:амортизатор|shock absorber)\b', 'Амортизатор', 'Підвіска', 'Амортизатори'),
)
SIDE = ((r'\b(?:лів\w*|лев\w*|left|lh)\b', 'ліва'), (r'\b(?:прав\w*|right|rh)\b', 'права'))
POSITION = ((r'\b(?:передн\w*|front)\b', 'передня'), (r'\b(?:задн\w*|rear)\b', 'задня'))


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS qt_optimization (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id), input_revision TEXT NOT NULL,
            optimized_at TEXT NOT NULL, input_count INTEGER NOT NULL, offer_count INTEGER NOT NULL,
            duplicate_count INTEGER NOT NULL, review_count INTEGER NOT NULL, compared_at TEXT
        );
        CREATE TABLE IF NOT EXISTS qt_review (
            job_id INTEGER NOT NULL REFERENCES jobs(id), article TEXT NOT NULL,
            payload TEXT NOT NULL, issue TEXT NOT NULL,
            PRIMARY KEY(job_id,article,payload)
        );
    """)


def ensure_schema(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='qt_review'").fetchone():
        prepare(db)


def connect():
    db = collector.connect_db()
    ensure_schema(db)
    return db


def revision(db, job_id):
    return db.execute("""SELECT coalesce(max(id),0)||':'||coalesce(sum(processed),0)
                        FROM collection_runs WHERE job_id=?""", (job_id,)).fetchone()[0]


def library(db):
    rows = db.execute("""
        WITH records AS (
            SELECT job_id,count(*) AS occurrences,count(DISTINCT article) AS articles,
               count(DISTINCT CASE WHEN json_extract(payload,'$.oem')<>'' THEN article END) AS oem,
               count(DISTINCT CASE WHEN json_extract(payload,'$.price_uah')<>'' OR
                   json_extract(payload,'$.price_usd')<>'' THEN article END) AS prices
            FROM catalogue_records WHERE json_valid(payload) GROUP BY job_id
        )
        SELECT j.*,r.articles,r.oem,r.prices,r.occurrences,op.optimized_at,op.input_revision,op.review_count,
            op.compared_at,
            (SELECT min(started_at) FROM collection_runs WHERE job_id=j.id) AS first_run,
            (SELECT max(finished_at) FROM collection_runs WHERE job_id=j.id) AS last_run,
            (SELECT status FROM studio_sync WHERE job_id=j.id ORDER BY updated_at DESC,id DESC LIMIT 1) AS synced,
            (SELECT count(*) FROM crawl_offers WHERE job_id=j.id AND EXISTS(
                SELECT 1 FROM crawl_observations l WHERE l.job_id=j.id AND l.digest=crawl_offers.digest))
                AS normalized_offers,
            (SELECT count(DISTINCT p.article) FROM parts p WHERE p.job_id=j.id AND NOT EXISTS(
                SELECT 1 FROM crawl_offers o JOIN crawl_observations l USING (job_id,digest)
                WHERE o.job_id=p.job_id AND o.article=p.article AND l.page=p.page)) AS legacy_offers
        FROM jobs j JOIN records r ON r.job_id=j.id
        LEFT JOIN qt_optimization op ON op.job_id=j.id
        ORDER BY j.id DESC
    """).fetchall()
    ranges = {collector.batch_store.catalogue_key(r['url']): (r['first_year'],r['last_year'])
              for r in db.execute('SELECT url,first_year,last_year FROM aleto_directory')}
    result = []
    for row in rows:
        item = dict(row)
        item['offers'] = row['normalized_offers'] + row['legacy_offers']
        first, last = ranges.get(collector.batch_store.catalogue_key(row['catalogue']), (None,None))
        if first is None:
            path = row['catalogue'].rstrip('/').rsplit('/',1)[-1]
            years = collector.PRODUCTION_YEARS.search(path)
            if years:
                first, last = years[1], years[2]
        item['years'] = f"{first}–{last or '…'}" if first else str(row['year'] or '—')
        item['optimized'] = bool(row['optimized_at'] and row['input_revision'] == revision(db,row['id']))
        item['ready'] = item['optimized'] and row['status'] in ('completed','partial','limited')
        result.append(item)
    return result


def classify(record, rules):
    value = {**record,'original_category':record['category'],'original_subcategory':record['subcategory']}
    name = value['part_name']
    value['part_name'] = normalize(name, rules)
    key = rule_key(value['part_name'])
    matches = [item[1:] for item in TYPES if re.search(item[0], key)]
    # A known multiword component owns its more generic trailing word.
    if key.startswith('обшивка дверей'):
        matches = [('Обшивка дверей','Салон','Обшивки дверей')]
    issues = []
    if len(matches) == 1:
        canonical, category, subcategory = matches[0]
        value['canonical_type'] = canonical
        value['category'], value['subcategory'] = category, subcategory
    else:
        value['canonical_type'] = ''
        issues.append('Неоднозначний тип' if matches else 'Немає точного правила типу')
    for field, choices in (('side',SIDE),('position',POSITION)):
        found = [label for pattern,label in choices if re.search(pattern,key)]
        value[field] = found[0] if len(found) == 1 else ''
        if len(found) > 1:
            issues.append('Конфлікт сторони' if field == 'side' else 'Конфлікт розташування')
    return value, issues


def optimize(db, job_id):
    before = revision(db,job_id)
    rules = dict(db.execute('SELECT original,canonical FROM name_rules'))
    observations = db.execute("""SELECT payload FROM catalogue_records WHERE job_id=? AND json_valid(payload)
                                ORDER BY article,json_extract(payload,'$.observed_at') DESC,page,rowid""", (job_id,)).fetchall()
    if not observations:
        raise ValueError('Каталог не містить зібраних пропозицій')
    groups = defaultdict(list)
    for item in observations:
        record = json.loads(item[0])
        groups[record['source_article']].append(classify(record,rules))
    outputs = []
    duplicates = 0
    review = 0
    for article, group in groups.items():
        newest = group[0][0]['observed_at']
        latest = [(value,issues) for value,issues in group if value['observed_at'] == newest]
        # Evaluate current conflicts without overwriting any historical OEM or price.
        identity = ('oem','price_uah','price_usd','side','position','source_url','condition','part_name')
        conflicts = [field for field in identity if len({value.get(field) for value,_ in latest if value.get(field)}) > 1]
        distinct = set()
        for value, issues in group:
            key = json_text({k:v for k,v in value.items() if k not in ('source_page',)})
            if key in distinct:
                duplicates += 1
                continue
            distinct.add(key)
            reason = '; '.join([*issues, *(['Суперечливі дані: ' + ', '.join(conflicts)] if conflicts else [])])
            outputs.append((job_id,article,json_text(value),reason))
        review += any(issues for _,issues in group) or bool(conflicts)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if revision(db,job_id) != before or db.execute(
                "SELECT 1 FROM collection_runs WHERE job_id=? AND status='running'", (job_id,)).fetchone():
            raise ValueError('Дочекайтеся завершення збору цього каталогу та повторіть оптимізацію.')
        db.execute('DELETE FROM qt_review WHERE job_id=?',(job_id,))
        db.executemany('INSERT INTO qt_review VALUES (?,?,?,?)',outputs)
        db.execute('INSERT OR REPLACE INTO qt_optimization VALUES (?,?,?,?,?,?,?,NULL)',
                   (job_id,before,now(),len(observations),len(groups),duplicates,review))
    return len(observations),len(groups),duplicates,review


def import_batches(db, job_id, profile):
    job = db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
    optimized = db.execute('SELECT * FROM qt_optimization WHERE job_id=?',(job_id,)).fetchone()
    if not optimized or optimized['input_revision'] != revision(db,job_id) or job['status'] not in ('completed','partial','limited'):
        raise ValueError('Спочатку оптимізуйте завершений каталог.')
    if not optimized['compared_at']:
        raise ValueError('Спочатку порівняйте каталог із CarPot.')
    rows = db.execute('SELECT article,payload,issue FROM qt_review WHERE job_id=? ORDER BY article,payload',(job_id,))
    grouped = defaultdict(list)
    withheld = set()
    for article,payload,issue in rows:
        record = json.loads(payload)
        if 'Суперечливі дані:' in issue or (issue and profile in ('catalogue','all')):
            withheld.add(article)
            continue
        if (profile == 'prices' and not (record['price_uah'] or record['price_usd'])) or (profile == 'oem' and not record['oem']):
            continue
        source = {**record,'category':record.get('original_category',record['category']),
                  'subcategory':record.get('original_subcategory',record['subcategory'])}
        row = collector.build_export_row(source,job)
        row.update(part_name=record['canonical_type'] or record['part_name'],side=record['side'],
                   position=record['position'],category=record['category'],subcategory=record['subcategory'])
        row['category'] = row['category'] or 'Ринкові пропозиції'
        row['subcategory'] = row['subcategory'] or 'Пропозиції Aleto'
        grouped[article].append(row)

    def encode(values):
        output = io.StringIO(newline='')
        writer = csv.DictWriter(output,fieldnames=collector.CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(values)
        return output.getvalue().encode('utf-8-sig')

    header_size = len(encode([]))
    size = header_size
    blocks, current = [], []
    for article,values in grouped.items():
        if article in withheld:
            continue
        # Avoid splitting one source article across jobs. Price observations
        # with equivalent amount/time are independent of repeated taxonomy.
        if profile in ('prices','oem'):
            distinct = {}
            for row in values:
                fields = ('observed_at','price_uah','price_usd','source_url','condition') if profile=='prices' else ('oem','source_url')
                distinct.setdefault(tuple(row[k] for k in fields),row)
            values = list(distinct.values())
        if len(values) > 1500:
            withheld.add(article)
            continue
        incoming = len(encode(values))-header_size
        if incoming+header_size>8*1024*1024:
            withheld.add(article)
            continue
        if current and (len(current)+len(values)>1500 or size+incoming>8*1024*1024):
            blocks.append(encode(current))
            current = []
            size = header_size
        current.extend(values)
        size += incoming
    if current:
        blocks.append(encode(current))
    return blocks,len(withheld)


def preview_jobs(db, client, ids, profile, notify):
    if profile not in client.studio_profiles():
        raise ValueError('Warehouse Staging не підтримує цей режим для поточного облікового запису.')
    plan, withheld = [], 0
    for job_id in ids:
        bundles, review = import_batches(db,job_id,profile)
        withheld += review
        for payload in bundles:
            digest = sha256(f'{profile}:{client.actor_id}:'.encode()+payload).hexdigest()
            with db:
                db.execute('INSERT OR IGNORE INTO studio_sync(job_id,batch_hash,payload,updated_at) VALUES (?,?,?,?)',
                           (job_id,digest,payload,now()))
            record = db.execute('SELECT id,server_id FROM studio_sync WHERE job_id=? AND batch_hash=?',(job_id,digest)).fetchone()
            remote_id = record['server_id']
            if not remote_id:
                remote_id = client.upload_catalogue(payload,f'aleto-{profile}-{digest[:16]}.csv',profile=profile)['id']
                price_sync.update(db,record['id'],'uploaded',server_id=remote_id)
            current = price_sync.wait(client,remote_id,client.catalogue_job(remote_id),notify)
            if current.get('format') != 'studio-'+profile:
                raise ValueError('Формат збереженого імпорту не відповідає режиму.')
            if current['status'] != 'applied':
                current = price_sync.wait(client,remote_id,client.preview_catalogue(remote_id),notify)
            price_sync.update(db,record['id'],current['status'],report=current['report'])
            plan.append((record['id'],remote_id,current['report'],current['status']))
    return plan,withheld
