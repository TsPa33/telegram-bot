"""Aleto directory, persistent single-worker queue and derived review data."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import os

from studio_store import now

SCHEMA = """
CREATE TABLE IF NOT EXISTS aleto_directory (
    url TEXT PRIMARY KEY, manufacturer TEXT NOT NULL, model TEXT NOT NULL, generation TEXT NOT NULL,
    first_year INTEGER, last_year INTEGER, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batch_preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS batch_queue (
    id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, manufacturer TEXT NOT NULL, model TEXT NOT NULL,
    generation TEXT NOT NULL, year INTEGER, priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued', created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 0, offers INTEGER NOT NULL DEFAULT 0,
    oem INTEGER NOT NULL DEFAULT 0, prices INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
    job_id INTEGER REFERENCES jobs(id), refresh INTEGER NOT NULL DEFAULT 0, initialized INTEGER NOT NULL DEFAULT 0,
    collected_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS batch_one_running ON batch_queue(status) WHERE status='running';
CREATE TABLE IF NOT EXISTS batch_normalized (
    job_id INTEGER NOT NULL REFERENCES jobs(id), article TEXT NOT NULL,
    original TEXT NOT NULL, canonical TEXT NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY(job_id,article)
);
"""
ORDERS = {
    'alphabet': 'lower(manufacturer),lower(model),lower(generation),id',
    'selected': 'id',
    'priority': 'priority DESC,id',
    'new': 'collected_at IS NOT NULL,id',
    'stale': 'collected_at IS NULL,collected_at,id',
}
TERMINAL = ('completed', 'partial', 'failed', 'cancelled', 'limited')


def prepare(db):
    db.executescript(SCHEMA)


def pref(db, key, fallback=''):
    row = db.execute('SELECT value FROM batch_preferences WHERE key=?',(key,)).fetchone()
    return row[0] if row else fallback


def set_pref(db, key, value):
    db.execute('INSERT OR REPLACE INTO batch_preferences VALUES (?,?)',(key,value))


def catalogue_key(url):
    from urllib.parse import urlsplit
    return urlsplit(url).path.removeprefix('/ua').strip('/').casefold()


def replace_directory(db, entries):
    if not entries:
        raise ValueError('Публічний довідник не містить каталогів')
    stamp = now()
    with db:
        db.execute('DELETE FROM aleto_directory')
        db.executemany('INSERT INTO aleto_directory VALUES (?,?,?,?,?,?,?)', (
            (r['url'],r['manufacturer'],r['model'],r['generation'],r['first_year'],r['last_year'],stamp)
            for r in entries
        ))
        set_pref(db,'directory_updated_at',stamp)


def directory(db):
    rows=db.execute('''SELECT * FROM aleto_directory
                       ORDER BY lower(manufacturer),lower(model),lower(generation),url''').fetchall()
    queue={catalogue_key(row['url']):row['status'] for row in db.execute('SELECT url,status FROM batch_queue')}
    jobs=collected_jobs(db)
    result=[]
    for row in rows:
        key=catalogue_key(row['url'])
        saved=jobs.get(key)
        result.append({**dict(row),'queue_state':queue.get(key),'local_state':saved['status'] if saved else None})
    return result


def collected_jobs(db, *, include_incomplete=False):
    saved = {}
    for row in db.execute('''SELECT j.*,
            EXISTS(SELECT 1 FROM pages p WHERE p.job_id=j.id AND p.status='done') AS has_done,
            COALESCE((SELECT max(finished_at) FROM collection_runs r WHERE r.job_id=j.id AND
                        r.status IN ('completed','partial','limited')),
                     CASE WHEN EXISTS(SELECT 1 FROM pages p WHERE p.job_id=j.id AND p.status='done') THEN j.created_at END) AS collected
            FROM jobs j ORDER BY j.vehicle_id IS NOT NULL,j.status='cancelled',j.id DESC'''):
        if include_incomplete or row['has_done']:
            saved.setdefault(catalogue_key(row['catalogue']), row)
    return saved


def enqueue(db, entries, *, refresh=False, skip_completed=True):
    saved = collected_jobs(db, include_incomplete=not refresh)
    added = 0
    with db:
        db.execute('BEGIN IMMEDIATE')
        present = {catalogue_key(row['url']): row for row in db.execute('SELECT * FROM batch_queue')}
        for supplied in entries:
            row = dict(supplied)
            key = catalogue_key(row['url'])
            existing = present.get(key)
            job = saved.get(key)
            if existing is not None and existing['status'] not in TERMINAL:
                continue
            if refresh and not job:
                continue
            if skip_completed and not refresh and (existing is not None and existing['status']=='completed'
                    or job and job['status']=='completed'):
                continue
            if existing:
                db.execute("""UPDATE batch_queue SET status='queued',refresh=?,initialized=0,
                              started_at=NULL,finished_at=NULL,error='',collected_at=COALESCE(?,collected_at),
                              job_id=COALESCE(?,job_id)
                              WHERE id=?""", (int(refresh),job['collected'] if job else None,job['id'] if job else None,existing['id']))
            else:
                year = row.get('year')
                cursor = db.execute("""INSERT OR IGNORE INTO batch_queue
                    (url,manufacturer,model,generation,year,created_at,job_id,refresh,collected_at)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (row['url'],row['manufacturer'],row['model'],row['generation'],year,
                     now(),job['id'] if job else None,int(refresh),job['collected'] if job else None))
                if not cursor.rowcount:
                    continue
            present[key]={'status':'queued'}
            added += 1
    return added


def claim(db, order):
    with db:
        db.execute('BEGIN IMMEDIATE')
        if pref(db,'blocked') or db.execute("SELECT 1 FROM batch_queue WHERE status='running'").fetchone():
            return None
        row=db.execute("SELECT * FROM batch_queue WHERE status='queued' ORDER BY "+ORDERS[order]+" LIMIT 1").fetchone()
        if row:
            db.execute("UPDATE batch_queue SET status='running',attempts=attempts+1,started_at=?,finished_at=NULL WHERE id=?",
                       (now(),row['id']))
        return row


def progress(db, entry, stats):
    db.execute('UPDATE batch_queue SET pages=?,offers=?,oem=?,prices=? WHERE id=?',
               (stats['pages'].get('done',0),stats['offers'],stats['oem'],stats['prices'],entry))


def finish(db, entry, status, error='', *, blocked=False):
    db.execute("""UPDATE batch_queue SET status=?,error=?,finished_at=?,
        collected_at=CASE WHEN ? IN ('completed','partial','limited') THEN ? ELSE collected_at END WHERE id=?""",
               (status,error[:500],now(),status,now(),entry))
    if blocked:
        set_pref(db,'blocked',error[:500])


def recover(db):
    with db:
        db.execute("""UPDATE batch_queue SET status='paused',error='Відновлено після закриття програми'
                      WHERE status='running'""")


@contextmanager
def worker_lock(path):
    """Prevent recovering another live Studio instance's queue."""
    lock_path = Path(path).with_name('batch-worker.lock')
    lock_path.parent.mkdir(parents=True,exist_ok=True)
    with lock_path.open('a+b') as lock:
        if lock.seek(0,2)==0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            raise ValueError('Черга вже працює в іншому вікні') from None
        yield


def optimize(db, job_id):
    import json
    from normalization import normalize, rule_key
    rules=dict(db.execute('SELECT original,canonical FROM name_rules'))
    seen={}
    for article,payload in db.execute('SELECT article,payload FROM catalogue_records WHERE job_id=? AND json_valid(payload)',(job_id,)):
        row=json.loads(payload)
        original=row['part_name']
        normalized=normalize(original,rules)
        signals=(normalized.casefold(),(row.get('oem') or '').strip().casefold())
        if article not in seen:
            seen[article]=[original,normalized,signals,False]
        elif seen[article][2]!=signals:
            seen[article][3]=True
    with db:
        db.execute('DELETE FROM batch_normalized WHERE job_id=?',(job_id,))
        db.executemany('INSERT INTO batch_normalized VALUES (?,?,?,?,?)',(
            (job_id,article,original,canonical,'review' if conflict or rule_key(original) not in rules else 'named')
            for article,(original,canonical,_,conflict) in seen.items()
        ))
    return len(seen)


def selected_entries(rows, mode, makers, chosen):
    pairs={(row['manufacturer'],row['model']) for row in chosen}
    if mode=='all':
        return rows
    if mode=='refresh':
        return [row for row in rows if not makers or row['manufacturer'] in makers]
    if mode=='many':
        return [row for maker in makers for row in rows if row['manufacturer']==maker]
    if mode=='make':
        if len(makers)!=1:
            raise ValueError('Виберіть одного виробника')
        return [row for row in rows if row['manufacturer'] in makers]
    if mode=='model':
        return [row for row in rows if (row['manufacturer'],row['model']) in pairs]
    if mode=='one' and len(chosen)!=1:
        raise ValueError('Виберіть один рядок каталогу')
    return chosen
