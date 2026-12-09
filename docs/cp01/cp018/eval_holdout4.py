"""Holdout-4 scoring (labels committed 8c955e5a before this script ran). Configurations, same 400 representative listings:
  old      production path before CP-01 (aleto_evidence.offer_types)
  v2.0.3   stored decision of the 2.0.3 mass run
  ablations of the frozen 2.1.1 code (collective index of 2.0.3 for all, so they are comparable with each other):
    T      text only (no registry, no proposed types)                         ~ 2.0.3 behaviour with 2.1.x code
    T+P    + proposed Master types
    R1+P   + registry from stored sources and cards only (CP-01.7 sources)    ~ 2.1.0 + proposed types
    R2+P   + full Oracle registry (CP-01.8)                                   = 2.1.1
    R2     full Oracle registry, proposed types off
  v2.1.1   decision of the 2.1.1 mass run (its own collective index)
Correct = automatic (VERIFIED/HIGH_CONFIDENCE) and the type is one of the reference types (equivalence groups applied;
'∅<function>' equals the proposed type made for that function). False confirmation = automatic and not correct.
"""
import csv, json, math, sys, collections
BACK = 'D:/CarPot_Transfer/CarPot_Final/Users/Admin/CarPot_CRM_DEV/warehouse/backend'
sys.path.insert(0, BACK)
import os; os.chdir(BACK)
from app.recognition import adapters, equivalents, oem_first, proposed_types
from app.recognition.benchmark import old_result
from app.recognition.collective import CollectiveIndex
from app.recognition.engine import RecognitionEngine, Sources
from app.recognition.registry import OemRegistry

C = 'D:/CarPot_Transfer/CarPot_Final/CarPot'
SP = 'C:/Users/Lenovo/AppData/Local/Temp/claude/7fc0250fa098b8eb/23ccf709-07a6-4b00-941b-b1bc500a6134/scratchpad'
LAB = 'D:/CarPot_Transfer/CarPot_Final/Users/Admin/CarPot_CRM_DEV/docs/cp01/cp018/HOLDOUT4_LABELS.csv'
AUTO = ('VERIFIED', 'HIGH_CONFIDENCE')
canon = equivalents.canonical
fn, ptypes, _ = proposed_types.load()
proposed_name = {f: ptypes[t]['name'] for f, t in fn.items()}
PROPOSED_NAMES = set(proposed_name.values())


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(100 * (c - h), 1), round(100 * (c + h), 1)]


labels = list(csv.DictReader(open(LAB, encoding='utf-8-sig')))
want = {(l['catalogue'], l['aleto_article']) for l in labels}
offers = {}
for o in adapters.aleto_sqlite_offers(f'{C}/data-studio/snapshot/local_aleto.sqlite3'):
    k = (o['catalogue'], str(o['article']))
    if k in want:
        offers[k] = o


def load_results(path):
    out = {}
    for line in open(path, encoding='utf-8'):
        d = json.loads(line)
        if (d['catalogue'], d['article']) in want:
            out[(d['catalogue'], d['article'])] = d
    return out


r203 = load_results(f'{C}/exports/cp01-recognition-v203/results.jsonl')
r211 = load_results(f'{C}/exports/cp01-recognition-v211/results.jsonl')
coll = CollectiveIndex.load(f'{SP}/collective_v203.json')
reg1 = oem_first.load(f'{C}/exports/cp01-oem-registry-v1/oem_registry.json')
reg2 = oem_first.load(f'{C}/exports/cp01-oem-registry-v2/oem_registry.json')
configs = {
    'T': RecognitionEngine(Sources(collective=coll), use_proposed_types=False),
    'T+P': RecognitionEngine(Sources(collective=coll)),
    'R1+P': RecognitionEngine(Sources(collective=coll, registry=reg1)),
    'R2': RecognitionEngine(Sources(collective=coll, registry=reg2), use_proposed_types=False),
    'R2+P': RecognitionEngine(Sources(collective=coll, registry=reg2)),
}


def verdict(status, name, refs):
    if status not in AUTO or not name:
        return 'abstain'
    acc = {canon(x) for x in refs if not x.startswith('∅')} | {canon(proposed_name[x[1:]]) for x in refs if x.startswith('∅') and x[1:] in proposed_name}
    return 'correct' if canon(name) in acc else 'false'


rows = []
for l in labels:
    k = (l['catalogue'], l['aleto_article'])
    refs = [x for x in l['reference_types'].split(';') if x]
    o = offers[k]
    row = dict(hid=l['hid'], group=l['group'], status=l['status'], oem_key=l['oem_key'], title=l['seller_title'], reference=l['reference_types'],
               typed_reference='yes' if any(not x.startswith('∅') or x[1:] in proposed_name for x in refs) else 'no',
               master_reference='yes' if any(not x.startswith('∅') and x not in PROPOSED_NAMES for x in refs) else 'no',
               proposed_reference='yes' if any((x.startswith('∅') and x[1:] in proposed_name) or x in PROPOSED_NAMES for x in refs)
               and not any(not x.startswith('∅') and x not in PROPOSED_NAMES for x in refs) else 'no')
    item = dict(title=o['title'], manufacturer=o['manufacturer'], model=o['model'], oem=o['oem'], article=str(o['article']), paths=o.get('paths') or [])
    old = old_result(item)
    res = {'old': ('HIGH_CONFIDENCE' if old['accepted'] else 'UNRESOLVED', old['type_name'])}
    d = r203.get(k)
    res['v2.0.3'] = (d['type']['status'], d['type'].get('name')) if d else ('MISSING', None)
    for name, eng in configs.items():
        t = eng.recognise_offer(o)['type']
        res[name] = (t['status'], t.get('name'))
    d = r211.get(k)
    res['v2.1.1'] = (d['type']['status'], d['type'].get('name')) if d else ('MISSING', None)
    for name, (st, nm) in res.items():
        row[f'{name}_status'], row[f'{name}_type'], row[f'{name}_outcome'] = st, nm or '', verdict(st, nm, refs)
    rows.append(row)
names = list(res)
with open('D:/CarPot_Transfer/CarPot_Final/Users/Admin/CarPot_CRM_DEV/docs/cp01/cp018/HOLDOUT4_RESULTS.csv', 'w', encoding='utf-8-sig', newline='') as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
summary = {}
for grp in ('all', 'random', 'unresolved'):
    sel = [r for r in rows if r['status'] == 'ok' and (grp == 'all' or r['group'] == grp)]
    typed = [r for r in sel if r['typed_reference'] == 'yes']
    master = [r for r in sel if r['master_reference'] == 'yes']
    prop = [r for r in sel if r['proposed_reference'] == 'yes']
    for n in names:
        acc = [r for r in sel if r[f'{n}_outcome'] != 'abstain']
        ok = [r for r in acc if r[f'{n}_outcome'] == 'correct']
        summary[f'{grp}|{n}'] = dict(items=len(sel), automatic=len(acc), correct=len(ok), false_confirmations=len(acc) - len(ok),
                                     precision=round(100 * len(ok) / len(acc), 1) if acc else None, wilson95=wilson(len(ok), len(acc)),
                                     coverage=round(100 * len(acc) / len(sel), 1), correct_share=round(100 * len(ok) / len(sel), 1),
                                     recall_typed=round(100 * sum(r[f'{n}_outcome'] == 'correct' for r in typed) / len(typed), 1) if typed else None,
                                     recall_master=round(100 * sum(r[f'{n}_outcome'] == 'correct' for r in master) / len(master), 1) if master else None,
                                     recall_proposed=round(100 * sum(r[f'{n}_outcome'] == 'correct' for r in prop) / len(prop), 1) if prop else None,
                                     conflicts=sum(r[f'{n}_status'] == 'CONFLICT' for r in sel))
    summary[f'{grp}|n_typed'] = len(typed); summary[f'{grp}|n_master'] = len(master); summary[f'{grp}|n_proposed'] = len(prop)
json.dump(summary, open('D:/CarPot_Transfer/CarPot_Final/Users/Admin/CarPot_CRM_DEV/docs/cp01/cp018/HOLDOUT4_SUMMARY.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
for k, v in summary.items():
    print(k, v)
