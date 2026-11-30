"""Review-only taxonomy crosswalk. No DB writes, publication or fitment inference."""
import collections
import hashlib
import json
import re
import unicodedata
from uuid import UUID, NAMESPACE_URL, uuid5

# Only explicit, conservative category translations. Broader regrouping stays review-only.
CATEGORY_LABELS = {'BODY':'Кузов','LIGHT':'Освітлення','CABIN':'Салон','COOL':'Охолодження','ELEC':'Електрика','SAFE':'Безпека','BRAKE':'Гальмівна система'}

def norm(value):
    return ' '.join(re.sub(r'[^\w]+',' ',unicodedata.normalize('NFKC',value or '').casefold()).split())

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def warehouse_record(category,subcategory,name):
    key=digest([norm(category),norm(subcategory),norm(name)])
    return dict(id=str(uuid5(NAMESPACE_URL,'carpot.canonical.v3:'+digest(('type',key)))),category=category,subcategory=subcategory,name=name)

def crosswalk(master, warehouse):
    """Exact hierarchy match is an identity candidate only; never authorizes apply."""
    master=list(master); warehouse=list(warehouse)
    ids=[str(UUID(r['id'])) for r in master]
    if len(set(ids))!=len(ids) or len({r['code'] for r in master})!=len(master):
        raise ValueError('duplicate Master identity')
    exact=collections.defaultdict(list); names=collections.defaultdict(list)
    known={}
    for w in warehouse:
        if w['id']!=warehouse_record(w['category'],w['subcategory'],w['name'])['id']:
            raise ValueError('Warehouse identity mismatch')
        if w['id'] in known:
            if known[w['id']]!=w: raise ValueError('conflicting Warehouse identity')
            continue
        known[w['id']]=w
        k=tuple(norm(w[f]) for f in ('category','subcategory','name'))
        if not all(k): raise ValueError('empty Warehouse label')
        exact[k].append(w['id']);names[k[-1]].append(w['id'])
    rows=[]
    for r in master:
        if not all(norm(r[f]) for f in ('category','subcategory','name')): raise ValueError('empty Master label')
        k=(norm(CATEGORY_LABELS.get(r['category'],r['category'])),norm(r['subcategory']),norm(r['name']))
        matches=sorted(set(exact.get(k,[])));same=sorted(set(names.get(k[-1],[])))
        status='exact_identity_candidate' if len(matches)==1 and len(same)==1 else 'hierarchy_or_name_conflict' if same else 'unmatched_name_review'
        rows.append(dict(master_id=r['id'],master_code=r['code'],category=r['category'],subcategory=r['subcategory'],name=r['name'],status=status,warehouse_id=matches[0] if status=='exact_identity_candidate' else None,warehouse_candidates=same,apply_allowed=False,fitment_verified=False))
    counts=collections.Counter(r['warehouse_id'] for r in rows if r['warehouse_id'])
    for r in rows:
        if r['warehouse_id'] and counts[r['warehouse_id']]>1:
            r.update(status='many_to_one_conflict',warehouse_id=None)
    return sorted(rows,key=lambda r:r['master_id'])
