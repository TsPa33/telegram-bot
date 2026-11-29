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
    oracle, oracle_status = defaultdict(set), 'Виберіть модифікацію Oracle для автомобіля'
    vehicle_id = job['vehicle_id']
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='qt_oracle_reference'").fetchone():
        chosen = db.execute('SELECT vehicle_id FROM qt_oracle_reference WHERE job_id=?',(job_id,)).fetchone()
        if chosen:
            vehicle_id = chosen[0]
    modification = db.execute('SELECT manufacturer,model,source_modification_id FROM vehicles WHERE id=?',
                              (vehicle_id,)).fetchone()
    if modification and modification['source_modification_id']:
        try:
            for item in client.oracle_types(modification['manufacturer'],modification['model'],
                                            modification['source_modification_id']):
                oracle[rule_key(item['name'])].add(item['id'])
            oracle_status = 'Перевірено назви у вибраній модифікації Oracle'
        except (OSError, ValueError) as error:
            oracle_status = str(error)
    statuses = ('Назва є у CarPot', 'Кілька позицій · до перевірки', 'Назва без точного збігу · до перевірки')
    return {
        'central_types': len({item['canonical_type_id'] for item in canonical}),
        'central_positions': len(canonical), 'local_names': len(local),
        'oracle_status':oracle_status,'oracle_matches':{name:len(oracle[rule_key(name)]) for name in local},
        'ambiguous_types': [rule_key(name) for name in local if len(matches[rule_key(name)])>1],
        'rows': [(name,len(offers),statuses[0 if len(matches[rule_key(name)]) == 1 else
                                          1 if matches[rule_key(name)] else 2])
                 for name,offers in sorted(local.items())],
    }
