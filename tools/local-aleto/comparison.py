"""Read-only, model-scope nomenclature comparison."""
import json
from collections import defaultdict

from normalization import normalize, rule_key


def compare(db, client, job_id, notify):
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
    for article,payload in db.execute('SELECT article,payload FROM catalogue_records WHERE job_id=? AND json_valid(payload)', (job_id,)):
        row = json.loads(payload)
        local[normalize(row['part_name'], rules)].add(article)
    statuses = ('Назва є у CarPot', 'Кілька позицій · до перевірки', 'Назва без точного збігу · до перевірки')
    return {
        'central_types': len({item['canonical_type_id'] for item in canonical}),
        'central_positions': len(canonical), 'local_names': len(local),
        'rows': [(name,len(offers),statuses[0 if len(matches[rule_key(name)]) == 1 else
                                          1 if matches[rule_key(name)] else 2])
                 for name,offers in sorted(local.items())],
    }
