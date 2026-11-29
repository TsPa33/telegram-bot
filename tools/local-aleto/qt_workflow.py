"""Local optimization, explicit selection and staging import for Catalogue Studio."""
from collections import defaultdict
from contextlib import closing
import csv
from hashlib import sha256
import io
import json
import re

import collector
import canonical_vocabulary
import price_sync
from crawl_store import json_text
from normalization import normalize, rule_key
from studio_store import now

OPERATIONS = {
    'prices': 'Завантажити ціни',
    'catalogue': 'Завантажити запчастини',
    'all': 'Оновити всі дані',
}
# Match the component at the start of a title. "Кронштейн фари" is a
# bracket, even though it mentions a headlight.
TYPE_GROUPS = {
    'Освітлення': (
        ('Передні фари','Фара',r'фара|headlamp|headlight'),
        ('Протитуманні фари','Протитуманна фара',r'протитуманна фара|противотуманная фара|fog lamp'),
        ('Задні ліхтарі','Задній ліхтар',r'задній ліхтар|задний фонарь|tail lamp'),
        ('Внутрішнє освітлення','Плафон',r'плафон'),
    ),
    'Кузов та зовнішні деталі': (
        ('Дзеркала','Дзеркало',r'дзеркало|зеркало|mirror'),
        ('Капот і бампери','Бампер',r'бампер|bumper'),
        ('Капот і бампери','Капот',r'капот|hood|bonnet'),
        ('Двері та крила','Крило',r'крило|крыло|fender'),
        ('Двері та крила','Двері',r'двері|дверь|door(?! (?:handle|trim|panel))'),
        ('Двері та крила','Ручка дверей',r'ручка дверей|ручка двери|door handle'),
        ('Двері та крила','Склопідіймач',r'склопідіймач|склопідйомник|стеклоподъемник|стеклоподъёмник'),
        ('Замки та механізми','Замок дверей',r'замок дверей|замок двери'),
        ('Скло та ущільнювачі','Лобове скло',r'лобове скло|лобовое стекло|windscreen|windshield'),
        ('Скло та ущільнювачі','Скло дверей',r'скло дверей|стекло двери'),
    ),
    'Салон та інтер’єр': (
        ('Оздоблення салону','Обшивка дверей',r'обшивка дверей|обшивка двери|door trim panel'),
        ('Оздоблення салону','Обшивка стелі',r'обшивка стелі|обшивка потолка'),
        ('Оздоблення салону','Накладка центральної консолі',r'накладка центральн\w+ консол[іи]'),
        ('Сидіння','Сидіння',r'сидіння|сиденье|seat(?! (?:belt|motor))'),
        ('Сидіння','Підголівник',r'підголівник|подголовник|headrest'),
        ('Аудіосистема','Динамік',r'динамік|динамик|speaker'),
        ('Мультимедіа','Дисплей мультимедіа',r'монітор|монитор|дисплей мультимедіа'),
    ),
    'Електрика та електроніка': (
        ('Стартери та генератори','Стартер',r'стартер|starter'),
        ('Стартери та генератори','Генератор',r'генератор|alternator'),
        ('Проводка та живлення','Акумулятор',r'акумулятор|аккумулятор|battery'),
        ('Проводка та живлення','Джгут проводки',r'проводка|джгут проводки|жгут проводки|wiring harness'),
        ('Блоки керування та датчики','Датчик паркування',r'парктронік|парктроник|датчик паркування|датчик парковки'),
        ('Блоки керування та датчики','Датчик сліпих зон',r'датчик сліпих зон|датчик слепых зон|blind spot sensor'),
        ('Блоки керування та датчики','Камера заднього огляду',r'камера заднього огляду|камера заднего вида|rear view camera'),
        ('Реле та запобіжники','Блок запобіжників',r'блок запобіжників|блок предохранителей|fuse box'),
    ),
    'Двигун та його системи': (
        ('Електроніка двигуна','Блок керування двигуном',r'блок керування двигуном|ecu'),
        ('Система охолодження','Радіатор',r'радіатор|радиатор|radiator'),
        ('Система охолодження','Термостат',r'термостат|thermostat'),
        ('Паливна система','Паливна форсунка',r'форсунка паливна|топливная форсунка|fuel injector'),
        ('Впускна та випускна системи','Турбокомпресор',r'турбіна|турбина|турбокомпресор|turbocharger'),
        ('Впускна та випускна системи','Інтеркулер',r'інтеркулер|интеркулер|intercooler'),
        ('Впускна та випускна системи','Каталізатор',r'каталізатор|катализатор|catalyst'),
        ('Впускна та випускна системи','Лямбда-зонд',r'лямбда[- ]зонд|oxygen sensor'),
    ),
    'Підвіска та ходова частина': (
        ('Амортизатори та пружини','Амортизатор',r'амортизатор|shock absorber'),
        ('Маточини та підшипники','Маточина',r'маточина|ступица|wheel hub'),
        ('Деталі підвіски','Підрамник',r'підрамник|подрамник|subframe'),
        ('Деталі підвіски','Важіль підвіски',r'важіль підвіски|рычаг подвески|control arm'),
    ),
    'Кермове управління': (
        ('Кермовий механізм','Кермова рейка',r'кермова рейка|рулевая рейка|steering rack'),
        ('Кермовий механізм','Кермове колесо',r'кермо|руль|рулевое колесо|steering wheel'),
    ),
    'Гальмівна система': (
        ('Гальмівні супорти','Гальмівний супорт',r'супорт|суппорт|caliper'),
        ('Гальмівні диски та колодки','Гальмівний диск',r'гальмівний диск|тормозной диск|диск тормозной|brake disc'),
        ('Гальмівні диски та колодки','Гальмівні колодки',r'гальмівні колодки|тормозные колодки|brake pads'),
        ('ABS та електроніка гальм','Блок ABS',r'блок abs|насос abs|abs pump'),
    ),
    'Кліматична система': (
        ('Кондиціонер','Компресор кондиціонера',r'компресор кондиціонера|компрессор кондиционера|ac compressor'),
        ('Опалення','Вентилятор обігрівача',r'вентилятор пічки|вентилятор печки|heater blower'),
    ),
    'Системи безпеки': (
        ('Подушки безпеки','Подушка безпеки',r'подушка безпеки|подушка безопасности|airbag'),
        ('Ремені безпеки','Ремінь безпеки',r'ремінь безпеки|ремень безопасности|seat belt'),
    ),
    'Трансмісія та привід': (
        ('Коробка передач','Автоматична коробка передач',r'акпп|автоматична коробка передач|automatic transmission'),
        ('Привід коліс','Піввісь',r'піввісь|полуось|drive axle'),
        ('Карданна передача','Карданний вал',r'карданний вал|карданный вал|propeller shaft'),
    ),
}
TYPES = [(re.compile(r'^(?:'+pattern+r')(?=\W|$)'),name,category,subcategory)
         for category,items in TYPE_GROUPS.items() for subcategory,name,pattern in items]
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
        CREATE TABLE IF NOT EXISTS qt_type_rules (
            phrase TEXT NOT NULL, category TEXT NOT NULL, subcategory TEXT NOT NULL, canonical TEXT NOT NULL,
            PRIMARY KEY(phrase,category,subcategory)
        );
        CREATE TABLE IF NOT EXISTS qt_oracle_reference (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
            vehicle_id INTEGER NOT NULL REFERENCES vehicles(id)
        );
        CREATE TABLE IF NOT EXISTS qt_compare_review (
            job_id INTEGER NOT NULL REFERENCES jobs(id), type_name TEXT NOT NULL,
            PRIMARY KEY(job_id,type_name)
        );
    """)


def ensure_schema(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='qt_type_rules'").fetchone():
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
        finished = row['status'] in ('completed','partial','limited')
        item['price_ready'] = finished and bool(row['prices'])
        item['ready'] = item['optimized'] and finished
        result.append(item)
    return result


def classify(record, rules, vehicle=None, type_rules=None):
    value = {**record,'original_category':record['category'],'original_subcategory':record['subcategory']}
    name = value['part_name']
    value['part_name'] = normalize(name, rules)
    key = rule_key(value['part_name'])
    matches = [item[1:] for item in TYPES if item[0].match(key)]
    issues = []
    match, value['technical_features'], ambiguous = canonical_vocabulary.match(value['part_name'],record,vehicle or {})
    approved = (type_rules or {}).get((canonical_vocabulary.review_phrase(value['part_name'],vehicle or {},record),
                                       record['category'],record['subcategory']))
    visor_hook = re.match(r'^(?:гачок|крючок) (?:кріплення|крепления) (?:(?:водійськ\w+|водительск\w+|пасажирськ\w+|пассажирск\w+) )?(?:(?:сонцезахисн\w+|солнцезащитн\w+) )?(?:козирка|козырька)\b',key)
    if visor_hook and not match and not ambiguous:
        matches = [('Гачок кріплення сонцезахисного козирка','Салон','Сонцезахисні козирки')]
        label = visor_hook[0]
        seat = 'driver' if re.search(r'водійськ|водительск',label) else 'passenger' if re.search(r'пасажирськ|пассажирск',label) else None
        if seat:
            value['technical_features']['seat_position'] = [seat]
    if approved and record['category'] and record['subcategory']:
        matches = [(approved,record['category'],record['subcategory'])]
    elif ambiguous:
        matches = []
        issues.append('Кілька канонічних типів CarPot у цьому контексті')
    elif match:
        matches = [match]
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


def source_groups(db, job_id):
    rules = dict(db.execute('SELECT original,canonical FROM name_rules'))
    groups = defaultdict(list)
    rows = db.execute("""SELECT payload FROM catalogue_records WHERE job_id=? AND json_valid(payload)
                         ORDER BY article,json_extract(payload,'$.observed_at') DESC,page,rowid""",(job_id,))
    vehicle = dict(db.execute('SELECT manufacturer,model FROM jobs WHERE id=?',(job_id,)).fetchone())
    approved = {(phrase,cat,sub):name for phrase,cat,sub,name in db.execute('SELECT * FROM qt_type_rules')}
    for item in rows:
        record = json.loads(item[0])
        groups[record['source_article']].append(classify(record,rules,vehicle,approved))
    return groups


def review_groups(db, job_id):
    job=dict(db.execute('SELECT manufacturer,model FROM jobs WHERE id=?',(job_id,)).fetchone())
    groups={}
    rows=db.execute("SELECT article,payload FROM qt_review WHERE job_id=? AND issue<>''",(job_id,))
    for article,payload in rows:
        record=json.loads(payload)
        if record['canonical_type']:
            continue
        name=canonical_vocabulary.review_phrase(record['part_name'],job,record)
        if not name:
            continue
        context=(record.get('original_category',''),record.get('original_subcategory',''))
        key=(name,*context)
        group=groups.setdefault(key,{'articles':set(),'titles':set()})
        group['articles'].add(article)
        group['titles'].add(record['part_name'])
    return groups


def offer_identity(value):
    # Prices, observations and catalogue categories can change independently of
    # the source offer. Keep explicit contradictory attributes on separate rows.
    return tuple(rule_key(value.get(key,'')) for key in
                 ('source_url','oem','condition','side','position')) + (json_text(value.get('technical_features',{})),
                     rule_key(value['canonical_type'] or value['part_name']),)


def summarize(group):
    variants = defaultdict(list)
    for value,issue in group:
        variants[offer_identity(value)].append((value,issue))
    for items in variants.values():
        latest = items[0][0]
        issues = {issue for _,reasons in items for issue in reasons if issue}
        if len(variants)>1:
            issues.add('Відрізняються характеристики пропозицій цього артикула')
        yield latest, '; '.join(sorted(issues))


def optimized_rows(db, job_id, term='', offset=0, limit=100):
    rows = db.execute("""SELECT payload,issue FROM qt_review WHERE job_id=?
                         ORDER BY article,json_extract(payload,'$.observed_at') DESC,payload""",(job_id,))
    groups = defaultdict(list)
    for payload,issue in rows:
        value = json.loads(payload)
        groups[value['source_article']].append((value,[issue] if issue else []))
    needle = term.strip().casefold()
    results = [(value,issue) for group in groups.values() for value,issue in summarize(group)
               if not needle or needle in ' '.join(str(v) for v in value.values()).casefold() or needle in issue.casefold()]
    results.sort(key=lambda row:(not row[1],row[0]['source_article']))
    return results[offset:offset+limit],len(results)


def optimize(db, job_id):
    before = revision(db,job_id)
    groups = source_groups(db,job_id)
    if not groups:
        raise ValueError('Каталог не містить зібраних пропозицій')
    input_count = sum(map(len,groups.values()))
    unique_offers = sum(len({offer_identity(value) for value,_ in group}) for group in groups.values())
    outputs = []
    duplicates = input_count - unique_offers
    review = 0
    for article, group in groups.items():
        newest = group[0][0]['observed_at']
        latest = [(value,issues) for value,issues in group if value['observed_at'] == newest]
        # Evaluate current conflicts without overwriting any historical OEM or price.
        identity = ('oem','price_uah','price_usd','side','position','source_url','condition')
        conflicts = [field for field in identity if len({value.get(field) for value,_ in latest if value.get(field)}) > 1]
        names = {rule_key(value['canonical_type'] or value['part_name']) for value,_ in latest}
        if len(names)>1:
            conflicts.append('тип або назва')
        distinct = set()
        for value, issues in group:
            key = json_text({k:v for k,v in value.items() if k not in ('source_page',)})
            if key in distinct:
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
        db.execute('DELETE FROM qt_compare_review WHERE job_id=?',(job_id,))
        db.executemany('INSERT INTO qt_review VALUES (?,?,?,?)',outputs)
        db.execute('INSERT OR REPLACE INTO qt_optimization VALUES (?,?,?,?,?,?,?,NULL)',
                   (job_id,before,now(),input_count,unique_offers,duplicates,review))
    return input_count,unique_offers,duplicates,review


def ensure_optimized(db, job_id):
    existing = db.execute('SELECT input_revision FROM qt_optimization WHERE job_id=?',(job_id,)).fetchone()
    if not existing or existing[0]!=revision(db,job_id):
        optimize(db,job_id)


def prepare_comparison(db, client, job_id, notify):
    import comparison
    ensure_optimized(db,job_id)
    expected = revision(db,job_id)
    result = comparison.compare(db,client,job_id,notify,optimized=True)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if revision(db,job_id)!=expected:
            raise ValueError('Каталог оновився під час порівняння. Повторіть операцію.')
        db.execute('DELETE FROM qt_compare_review WHERE job_id=?',(job_id,))
        db.executemany('INSERT INTO qt_compare_review VALUES (?,?)',
                       ((job_id,name) for name in result['ambiguous_types']))
        db.execute('UPDATE qt_optimization SET compared_at=? WHERE job_id=?',(now(),job_id))
    return result


def import_batches(db, job_id, profile, *, uploaded=None, require_comparison=True):
    job = db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
    optimized = db.execute('SELECT * FROM qt_optimization WHERE job_id=?',(job_id,)).fetchone()
    if not job or job['status'] not in ('completed','partial','limited'):
        raise ValueError('Виберіть завершений каталог.')
    if profile == 'prices':
        rows = []
        ambiguous = set()
        for article, group in source_groups(db,job_id).items():
            # Validate immutable price observations separately from taxonomy.
            dates = defaultdict(set)
            urls = set()
            for record,_ in group:
                if record['price_uah'] or record['price_usd']:
                    dates[record['observed_at']].add((record['price_uah'],record['price_usd']))
                    urls.add(record['source_url'])
            conflict = len(urls)>1 or any(len(values)>1 for values in dates.values())
            rows.extend((article,json_text(record),'Суперечливі дані: ціна або джерело' if conflict else '')
                        for record,_ in group)
    else:
        if not optimized or optimized['input_revision'] != revision(db,job_id):
            raise ValueError('Спочатку оптимізуйте завершений каталог.')
        if require_comparison and profile != 'oem' and not optimized['compared_at']:
            raise ValueError('Спочатку порівняйте каталог із CarPot.')
        ambiguous = {row[0] for row in db.execute('SELECT type_name FROM qt_compare_review WHERE job_id=?',(job_id,))}
        rows = db.execute('SELECT article,payload,issue FROM qt_review WHERE job_id=? ORDER BY article,payload',(job_id,))
    grouped = defaultdict(list)
    withheld = set()
    for article,payload,issue in rows:
        record = json.loads(payload)
        uncertain = issue or rule_key(record['canonical_type']) in ambiguous
        if 'Суперечливі дані:' in issue or (uncertain and profile in ('catalogue','all')):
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
        columns = collector.CSV_COLUMNS
        if profile == 'prices':
            # Distinguish prior uploads that did not include usable price associations.
            columns = sorted(columns)
        writer = csv.DictWriter(output,fieldnames=columns)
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
        encoded = encode(values)
        if uploaded and uploaded.get(article) == sha256(encoded).hexdigest():
            continue
        incoming = len(encoded)-header_size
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


def preview_jobs(db, client, ids, profile, notify, *, snapshot=None, automatic=False):
    if profile not in client.studio_profiles():
        raise ValueError('Warehouse Staging не підтримує цей режим для поточного облікового запису.')
    plan, withheld = [], 0
    actor = client.actor_id
    if automatic:
        with db:
            db.execute('''CREATE TABLE IF NOT EXISTS studio_sync_articles (
                job_id INTEGER NOT NULL, actor TEXT NOT NULL, profile TEXT NOT NULL,
                article TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(job_id,actor,profile,article))''')
    for job_id in ids:
        uploaded = dict(db.execute('SELECT article,digest FROM studio_sync_articles WHERE job_id=? AND actor=? AND profile=?',
                                   (job_id,actor,profile))) if automatic else None
        bundles, review = import_batches(snapshot if snapshot is not None else db,job_id,profile,uploaded=uploaded,require_comparison=not automatic)
        withheld += review
        for index,payload in enumerate(bundles,1):
            if not client.connected or client.actor_id != actor:
                raise ValueError('Сесію Warehouse змінено. Увійдіть і повторіть завантаження.')
            notify(f'Передаємо пакет {index} із {len(bundles)}')
            digest = sha256(f'{profile}:{actor}:'.encode()+payload).hexdigest()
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
            if automatic:
                current = price_sync.apply_verified(client,remote_id,current,notify)
            elif current['status'] != 'applied':
                current = price_sync.wait(client,remote_id,client.preview_catalogue(remote_id),notify)
            price_sync.update(db,record['id'],current['status'],report=current['report'])
            if automatic and current['status']=='applied':
                exclusions = {tuple(pair) for pair in current['report'].get('excluded_offers',[])}
                reader = csv.DictReader(io.StringIO(payload.decode('utf-8-sig'),newline=''))
                articles = defaultdict(list)
                for row in reader:
                    if (row['source'],row['source_article']) not in exclusions:
                        articles[row['source_article']].append(row)
                with db:
                    for article,rows in articles.items():
                        stream = io.StringIO(newline='')
                        writer = csv.DictWriter(stream,fieldnames=reader.fieldnames)
                        writer.writeheader();writer.writerows(rows)
                        fingerprint = sha256(stream.getvalue().encode('utf-8-sig')).hexdigest()
                        db.execute('INSERT OR REPLACE INTO studio_sync_articles VALUES (?,?,?,?,?)',
                                   (job_id,actor,profile,article,fingerprint))
            plan.append((record['id'],remote_id,current['report'],current['status']))
    return plan,withheld
