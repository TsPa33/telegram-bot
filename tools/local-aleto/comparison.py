"""Read-only, model-scope nomenclature comparison."""
import json
from collections import defaultdict

from normalization import normalize, rule_key


def compare(db, client, job_id, notify, *, optimized=False):
    job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not job:
        raise ValueError('Спочатку виберіть каталог')
    params = {key: job[key] for key in ('manufacturer', 'model', 'generation', 'year') if job[key]}
    canonical = client.canonical_catalogue(params, notify)
    matches = defaultdict(list)
    for item in canonical:
        matches[rule_key(item['name'])].append(item)
    rules = dict(db.execute('SELECT original,canonical FROM name_rules'))
    local = defaultdict(set)
    if optimized:
        rows = db.execute('SELECT article,payload FROM qt_review WHERE job_id=?',(job_id,))
    else:
        rows = db.execute('SELECT article,payload FROM catalogue_records WHERE job_id=? AND json_valid(payload)',(job_id,))
    for article,payload in rows:
        row = json.loads(payload)
        name = row.get('canonical_type') or normalize(row['part_name'],rules)
        local[name].add(article)
    statuses = ('Назва є у CarPot', 'Кілька позицій · до перевірки', 'Назва без точного збігу · до перевірки')
    return {
        'central_types': len({item['canonical_type_id'] for item in canonical}),
        'central_positions': len(canonical), 'local_names': len(local),
        'ambiguous_types': [rule_key(name) for name in local if len(matches[rule_key(name)])>1],
        'rows': [(name,len(offers),statuses[0 if len(matches[rule_key(name)]) == 1 else
                                          1 if matches[rule_key(name)] else 2])
                 for name,offers in sorted(local.items())],
    }
