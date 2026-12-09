"""CP-01.9 acceptance files: proposed-types table, 50-part owner control table, 20 cases the engine could not identify."""
import csv, json, random, sys, collections
BACK = 'D:/CarPot_Transfer/CarPot_Final/Users/Admin/CarPot_CRM_DEV/warehouse/backend'
sys.path.insert(0, BACK)
from app.recognition import proposed_types, oem_first
C = 'D:/CarPot_Transfer/CarPot_Final/CarPot'
OUT = 'D:/CarPot_Transfer/CarPot_Final/Users/Admin/CarPot_CRM_DEV/docs/cp01/cp019/'
AUTO = ('VERIFIED', 'HIGH_CONFIDENCE')
fn, ptypes, _ = proposed_types.load()
reg = oem_first.load(f'{C}/exports/cp01-oem-registry-v3/oem_registry.json')
old = {(r['catalogue'], r['source_id']): r for r in csv.DictReader(open(f'{C}/exports/cp01-recognition-v203/CP01_RECOGNITION_RESULTS.csv', encoding='utf-8-sig'))}
new = {(r['catalogue'], r['source_id']): r for r in csv.DictReader(open(f'{C}/exports/cp01-recognition-v212/CP01_RECOGNITION_RESULTS.csv', encoding='utf-8-sig'))}

# ---- 1. proposed types: offers decided automatically with each, distinct OEMs, examples
by_type = collections.defaultdict(list)
for k, r in new.items():
    if r['type_status'] in AUTO and r['new_result']:
        by_type[r['new_result']].append(r)
with open(OUT + 'PROPOSED_TYPES_TABLE.csv', 'w', encoding='utf-8-sig', newline='') as f:
    w = csv.writer(f)
    w.writerow(['canonical_type_id', 'name_uk', 'name_en', 'category', 'subcategory', 'family', 'role', 'lexicon_function',
                'offers_automatic', 'distinct_oems', 'example_oems', 'example_titles', 'master_status'])
    for func, tid in fn.items():
        t = ptypes[tid]
        rows = by_type.get(t['name'], [])
        oems = collections.Counter(f"{r['oem_scope']}:{r['normalized_oem']}" for r in rows if r['normalized_oem'])
        w.writerow([tid, t['name'], t.get('name_en'), t['category'], t['subcategory'], t.get('family'), t.get('role'), func, len(rows), len(oems),
                    '; '.join(o for o, _ in oems.most_common(3)), ' || '.join(sorted({r['source_title'][:70] for r in rows})[:2]),
                    'PROPOSED (approved in principle, final approval pending)'])
print('proposed types', len(fn), 'offers', sum(len(by_type.get(ptypes[t]['name'], [])) for t in fn.values()))


def catalogue_names(key):
    e = reg.get(key)
    if not e:
        return '', '', ''
    names = '; '.join(f"{ev.source}: {ev.name}" for ev in e.evidence if ev.name)[:220]
    return e.catalog_name or '', names, e.status


# ---- 2. 50-part owner control table from Holdout-5 (all independent of the rules)
h5 = list(csv.DictReader(open(OUT + 'HOLDOUT5_RESULTS.csv', encoding='utf-8-sig')))
lab = {r['hid']: r for r in csv.DictReader(open(OUT + 'HOLDOUT5_LABELS.csv', encoding='utf-8-sig'))}
rng = random.Random(20261214)
ok = [r for r in h5 if r['status'] == 'ok']
strata = [
    ('new automatic (2.0.3 abstained)', [r for r in ok if r['v2.1.2_status'] in AUTO and r['v2.0.3_status'] not in AUTO], 18),
    ('confirmed by catalogue (VERIFIED)', [r for r in ok if r['v2.1.2_status'] == 'VERIFIED'], 12),
    ('unchanged automatic', [r for r in ok if r['v2.1.2_status'] == 'HIGH_CONFIDENCE' and r['v2.0.3_status'] in AUTO], 12),
    ('false confirmation of 2.1.2', [r for r in ok if r['v2.1.2_outcome'] == 'false'], 4),
    ('not automatic in 2.1.2', [r for r in ok if r['v2.1.2_status'] not in AUTO], 4),
]
FIELDS = ['no', 'hid', 'sample_reason', 'oem', 'manufacturer', 'seller_title', 'original_catalogue_name', 'catalogue_evidence', 'category',
          'previous_result_2_0_3', 'previous_status', 'new_result_2_1_2', 'new_status', 'constructive_type', 'family_or_basis', 'evidence',
          'confidence_status', 'reference_label (Claude, for checking)', 'outcome_vs_reference']


def detail(r):
    l = lab[r['hid']]
    k = (l['catalogue'], l['aleto_article'])
    n, o = new[k], old[k]
    cat_name, cat_ev, reg_status = catalogue_names(r['oem_key'])
    return dict(hid=r['hid'], oem=r['oem_key'], manufacturer=l['manufacturer'], seller_title=l['seller_title'], original_catalogue_name=cat_name,
                catalogue_evidence=(f"registry {reg_status}; " + cat_ev) if reg_status else 'no catalogue fact for this OEM',
                category=l['aleto_category'], previous_result_2_0_3=o['new_result'], previous_status=o['type_status'],
                new_result_2_1_2=n['new_result'], new_status=n['type_status'], constructive_type=n['new_result'] or '-',
                family_or_basis=(n['evidence'] or '')[:160], evidence=n['decision_reason'][:300],
                confidence_status=f"type {n['type_status']} / OEM {n['oem_status']} / master {n['master_status']} / compatibility {n['compatibility_status']}",
                **{'reference_label (Claude, for checking)': l['reference_types']}, outcome_vs_reference=r['v2.1.2_outcome'])


rows, no = [], 0
for name, pool, n in strata:
    for r in rng.sample(pool, min(n, len(pool))):
        no += 1
        rows.append(dict(no=no, sample_reason=name, **detail(r)))
with open(OUT + 'OWNER_CONTROL_50.csv', 'w', encoding='utf-8-sig', newline='') as f:
    w = csv.DictWriter(f, fieldnames=FIELDS); w.writeheader(); w.writerows(rows)
print('control rows', len(rows))

# ---- 3. 20 cases the engine could not identify reliably (Holdout-5, not automatic, reference names a function)
fail = [r for r in ok if r['v2.1.2_status'] not in AUTO]
rng.shuffle(fail)
fail.sort(key=lambda r: (r['typed_reference'] != 'yes'))       # first those whose part HAS a type (real misses)
rows = []
for i, r in enumerate(fail[:20], 1):
    d = detail(r)
    rows.append(dict(no=i, hid=d['hid'], oem=d['oem'], seller_title=d['seller_title'], status_2_1_2=d['new_status'],
                     why=d['evidence'], catalogue_evidence=d['catalogue_evidence'], reference_label=d['reference_label (Claude, for checking)'],
                     part_has_a_type='yes' if r['typed_reference'] == 'yes' else 'no (function without a Master or proposed type)'))
with open(OUT + 'UNIDENTIFIED_20.csv', 'w', encoding='utf-8-sig', newline='') as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
print('unidentified rows', len(rows), collections.Counter(r['status_2_1_2'] for r in rows), collections.Counter(r['part_has_a_type'][:3] for r in rows))
