"""Conservative full-phrase normalization. OEM never establishes function/fitment."""
import json
import re
import unicodedata
from pathlib import Path
from uuid import uuid5,NAMESPACE_URL
from app.services.catalogue_format import digest
from app.services.aleto_import import CATEGORY_ALIASES
DATA=Path(__file__).resolve().parents[1]/'data'
BASE=json.loads((DATA/'dismantling_catalog.json').read_text(encoding='utf-8'))
RULES=json.loads((DATA/'canonical_rules_v1_5.json').read_text(encoding='utf-8'))
from app.services.canonical_terms import extract_terms,conditions_match,DIRECTION_FORMS,COSMETIC_FORMS

def norm(s):return ' '.join(re.sub(r'[^\w]+',' ',unicodedata.normalize('NFKC',s or '').casefold()).split())
def sid(*values):return str(uuid5(NAMESPACE_URL,'carpot.canonical.v3:'+digest(values)))
def type_record(name,category,subcategory,provenance=None):
    key=digest([norm(category),norm(subcategory),norm(name)])
    return dict(id=sid('type',key),identity_key=key,name=name,category=category,subcategory=subcategory,provenance=provenance or {'rule_version':RULES['version']})

DIRECTIONS={
 'left':{'лівий','ліва','ліве','ліві','лів','левый','левая','левое','левые','лев','left','lh'},
 'right':{'правий','права','праве','праві','правый','правая','правое','правые','прав','right','rh'},
 'front':{'передній','передня','переднє','передні','передний','передняя','переднее','передние','перед','front'},
 'rear':{'задній','задня','заднє','задні','задний','задняя','заднее','задние','зад','rear'},
 'upper':{'верхній','верхня','верхнее','верхний','верхняя','upper'},
 'lower':{'нижній','нижня','нижний','нижняя','нижнее','lower'},
 'inner':{'внутрішній','внутрішня','внутренний','внутренняя','inner'},
 'outer':{'зовнішній','зовнішня','зовнішнє','наружный','наружная','наружное','outer'},
}
COSMETIC=set('чорний чорна чорне черный черная черное білий біла біле белый белая белое червоний червона красный красная сірий сіра серый серая синій синя синий синяя бежевий бежевый срібний серебристый used бу'.split())
for key,forms in DIRECTION_FORMS.items():DIRECTIONS[key].update(forms)
COSMETIC.update(COSMETIC_FORMS)
COSMETIC.update('подряпини подряпина царапины царапина пісок песок сколи сколы відколи вмятины іржавий іржава ржавый ржавая потерта потертий потертый потёртый потертость павутинка павутина'.split())
TECH=set('full адаптив led ксенон xenon галоген halogen адаптивна адаптивний адаптивная adaptive'.split())

def surface(source):
    title=source.get('title','');text=unicodedata.normalize('NFKC',title).casefold()
    for abbreviation,word in [('л.','ліва'),('пр.','права'),('пер.','передня'),('зад.','задня')]:
        text=re.sub(r'(?<!\w)'+re.escape(abbreviation)+r'(?=\W|$)',word,text)
    text=re.sub(r'\bб\s*/\s*[ву]\b',' ',text)
    removed=[];features={};cosmetic_phrases=[]
    model_words={source.get('model','').casefold()}-set([''])
    if norm(source.get('manufacturer',''))=='volvo':model_words.update('xc40 xc60 xc90 s60 s90 v40 v60 v90 c30 c40 ex30 ex90'.split())
    title_models=sorted({m for m in model_words if re.search(r'(?<!\w)'+re.escape(m)+r'(?!\w)',text)})
    year_labels=[]
    for m in title_models:
        pattern=r'(?<!\w)'+re.escape(m)+r'\s+(\d{2}\s*[-–]\s*\d{2})(?!\w)'
        year_labels.extend(re.findall(pattern,text));text=re.sub(pattern,m,text)
    features['title_models']=title_models
    features['title_year_labels']=sorted(set(year_labels+re.findall(r'\b(?:19|20)\d\d(?:\s*[-–]\s*(?:19|20)\d\d)?\b',text)))
    def extract(pattern,key):
        nonlocal text
        found=re.findall(pattern,text)
        if found:features[key]=sorted(set(found));text=re.sub(pattern,' ',text)
    extract(r'\b([tbd][1-9])\b','engine_labels')
    extract(r'\b([1-6][.,]\d(?:\s*(?:d|t|tdi|tfsi))?)\b','displacement_labels')
    extract(r'\b(?:код|code)\s*:\s*([a-z0-9][a-z0-9-]{1,19})\b','modification_codes')
    extract(r'\bтип\s+([0-9]{1,2})\b','construction_type')
    extract(r'\b([0-9]{1,4}\s*(?:kw|квт|w|a|а|v|в))\b','ratings')
    material={'алюміній':'aluminium','алюминий':'aluminium','aluminium':'aluminium','сталь':'steel'}
    materials=sorted({v for k,v in material.items() if re.search(r'\b'+k+r'\b',text)})
    if materials:features['material']=materials
    for token in material:text=re.sub(r'\b'+token+r'\b',' ',text)
    for phrase,value in [('у зборі','complete'),('в зборі','complete'),('в сборе','complete'),('голий','bare'),('голый','bare')]:
        if re.search(r'\b'+phrase+r'\b',text):features.setdefault('assembly',[]).append(value);text=re.sub(r'\b'+phrase+r'\b',' ',text)
    for phrase in ('під полірування','под полировку','під поліроку','під чищення','под чистку','под химчистку','в клею','в клеї','в клее','выгорел лак','поліз лак'):
        if phrase in text:cosmetic_phrases.append(phrase);text=text.replace(phrase,' ')
    for color in COSMETIC:
        text=re.sub(r'\b'+re.escape(color)+r'\s+\d{3}\b',color,text)
    for field in ('oem','article','manufacturer','model'):
        value=source.get(field) or ''
        if not value:continue
        if field in ('oem','article') and len(re.sub(r'\W','',value))<5:continue
        pattern=r'(?<!\w)'+re.escape(unicodedata.normalize('NFKC',value).casefold())+r'(?!\w)'
        if re.search(pattern,text):removed.append({field:value});text=re.sub(pattern,' ',text)
    for model in title_models:text=re.sub(r'(?<!\w)'+re.escape(model)+r'(?!\w)',' ',text)
    text=re.sub(r'\b(?:18[89]\d|19\d\d|20\d\d|2100)\b',' ',text)
    text=extract_terms(text,features)
    text=norm(text)
    tokens=text.split();found={k for k,words in DIRECTIONS.items() if words.intersection(tokens)}
    for field in ('side','position'):
        found.update(k for k,words in DIRECTIONS.items() if words.intersection(norm(source.get(field,'')).split()))
    conflicts=[]
    if len(features.get('ordinal_labels',[]))>1:conflicts.append('multiple installation ordinals')
    for a,b in [('left','right'),('front','rear'),('upper','lower'),('inner','outer')]:
        if a in found and b in found:conflicts.append(a+'/'+b)
    direction_words=set().union(*DIRECTIONS.values())
    explicit=set(norm(source.get('side','')+' '+source.get('position','')).split())-direction_words
    if explicit:conflicts.append('unsupported explicit installation: '+' '.join(sorted(explicit)))
    tech_names={'ксенон':'xenon','галоген':'halogen','адаптивна':'adaptive','адаптивний':'adaptive','адаптивная':'adaptive','адаптив':'adaptive','full':'full'}
    features['technology']=sorted({tech_names.get(t,t) for t in set(tokens)&TECH})
    residue=' '.join(t for t in tokens if t not in direction_words|COSMETIC|TECH|{'oem','артикул','арт'})
    return dict(phrase=residue,side=next((k for k in ('left','right') if k in found),'unknown'),
        position=next((k for k in ('front','rear') if k in found),'unknown'),
        mount=sorted(found&{'upper','lower','inner','outer'}),features=features,conflicts=conflicts,
        removed=removed,cosmetic=sorted(set(tokens)&COSMETIC)+cosmetic_phrases,title_years=re.findall(r'\b(?:19|20)\d\d\b',title))

TYPES={}
LEX={}
for rule in RULES['types']:
    record=type_record(rule['name'],rule['category'],rule['subcategory']);TYPES[record['id']]=record
    for alias in rule['aliases']:
        phrase=surface({'title':alias})['phrase']
        if not any(r['type_id']==record['id'] for r in LEX.get(phrase,[])):
            LEX.setdefault(phrase,[]).append({**rule,'type_id':record['id']})


def classify(source,aliases=()):
    parsed=surface(source)
    evidence={'normalization':parsed,'rule_version':RULES['version'],'source':source}
    # These are internally constructed templates, never uploaded market rows.
    template=UNIVERSAL_TYPES.get(source.get('constructive_type_id'))
    if source.get('kind')=='base' and template and source.get('provider')==UNIVERSAL['version'] and source.get('title')==template['name'] and source.get('category')==template['category']:
        return dict(quality='verified_rule',type_id=source['constructive_type_id'],installation={'side':'unknown','position':'unknown','mount':[]},features={},evidence={**evidence,'constructive_template':template['provenance'],'not_fitment':True})
    candidate=[]
    # New owner aliases are exact full-phrase/context or exact immutable source.
    for alias in aliases:
        c=alias['criteria']
        match=(c.get('source_key')==source['key'] and c.get('source_sha')==source['sha']) if c.get('source_key') else (
            norm(c.get('phrase',''))==parsed['phrase'] and all(not c.get(k) or norm(c[k])==norm(source.get(k,'')) for k in ('category','subcategory','manufacturer','model')))
        if match and conditions_match(c.get('conditions'),source,parsed):candidate.append(alias)
    if any(a['criteria'].get('source_key') for a in candidate):candidate=[a for a in candidate if a['criteria'].get('source_key')]
    if candidate:evidence['alias_ids']=[a['id'] for a in candidate]
    if any(not a.get('enabled',True) for a in candidate):return dict(quality='review',reason='Owner requested review',evidence=evidence)
    targets={digest([a['type_id'],a['criteria'].get('installation')]) for a in candidate}
    if len(targets)>1:return dict(quality='review',reason='Conflicting verified aliases',evidence=evidence)
    if candidate:
        chosen=sorted(candidate,key=lambda a:a['id'])[0];c=chosen['criteria'];override=c.get('installation')
        if parsed['conflicts'] and not override:return dict(quality='review',reason='Conflicting installation facts',evidence=evidence)
        installation=override or installation_for(parsed)
        evidence['alias_ids']=[a['id'] for a in candidate]
        return dict(quality='verified_owner',type_id=chosen['type_id'],installation=installation,features={**parsed['features'],'owner_reviewed_descriptor':parsed['phrase']},evidence=evidence)
    if not parsed['phrase']:return dict(quality='unprocessed',reason='No functional name',evidence=evidence)
    lexical=LEX.get(parsed['phrase'],[])
    match_basis='exact_phrase'
    if not lexical:
        # Same words in another order, plus brand/part-number noise: still the same function.
        lexical=TOKEN_INDEX.get(token_key(parsed['phrase']),[]);match_basis='token_set'
    category=CATEGORY_ALIASES.get(source.get('category',''),source.get('category',''))
    rules=[r for r in lexical if norm(category) in {norm(c) for c in r['categories']} and
        (not r.get('subcategories') or norm(source.get('subcategory','')) in {norm(x) for x in r['subcategories']} or
         (r['name']=='Паливна форсунка' and parsed['features'].get('fuel_labels')))]
    if (not rules and lexical and len({r['type_id'] for r in lexical})==1 and all(r['name']!='Паливна форсунка' for r in lexical)
            and (norm(category) not in CATEGORY_UNIVERSE or norm(category) in {norm(c) for r in lexical for c in r['categories']}
                 or any(norm(r.get('category'))in FAMILY.get(norm(category),()) or norm(r.get('subcategory'))in FAMILY.get(norm(category),()) for r in lexical))):
        # A taxonomy the rules do not know (stock sections, market groups) or a subcategory spelled
        # differently cannot contradict the function. A known category that disagrees still goes to review.
        rules=[lexical[0]];match_basis+='_relaxed_context'
    if rules and match_basis!='exact_phrase':evidence['match_basis']=match_basis
    if len(rules)!=1:return dict(quality='review' if lexical else 'unprocessed',reason='Function/context disagreement' if lexical and not rules else 'No unique exact functional rule',evidence=evidence)
    rule=rules[0]
    position=parsed['position']
    if parsed['conflicts'] or (rule.get('require_assembly') and rule['require_assembly'] not in parsed['features'].get('assembly',[])) or (rule.get('require_mount') and rule['require_mount'] not in parsed['mount']) or (rule.get('require_side') and parsed['side']=='unknown') or (
        rule.get('require_position') and position=='unknown') or (rule.get('require_rear_word') and position!='rear') or (
        rule.get('forbidden_position')==position):
        return dict(quality='review',reason='Installation is missing or contradictory',evidence=evidence)
    position=rule.get('default_position','unknown') if position=='unknown' else position
    return dict(quality='verified_rule',type_id=rule['type_id'],installation=installation_for(parsed,position),features=parsed['features'],evidence=evidence)


def installation_for(parsed,position=None):
    value={k:parsed[k] for k in ('side','position','mount')}
    if position is not None:value['position']=position
    if parsed['features'].get('ordinal_labels'):value['ordinal']=parsed['features']['ordinal_labels']
    return value


def placement(result):
    p=result['installation'];details={'mount':sorted(set(p.get('mount',[])))}
    if p.get('ordinal'):details['ordinal']=sorted(set(p['ordinal']))
    key=digest([result['type_id'],p['side'],p['position'],details])
    return dict(id=sid('placement',key),identity_key=key,type_id=result['type_id'],side=p['side'],position=p['position'],details=details)


def variant(source,result,place):
    # Opaque OEM string retained; no splitting, substring or cross-model union.
    oem=unicodedata.normalize('NFKC',source.get('oem') or '').strip() or None
    attrs={k:source.get(k) or '' for k in ('manufacturer','model','generation','year_from','year_to','engine','fuel_type','transmission')}
    attrs['features']=result['features'];attrs['interchangeability']='unverified'
    if not oem:attrs['unknown_oem_source']=[source.get('provider'),source.get('article') or source['key']]
    return dict(id=sid('variant',result['type_id'],place['id'],oem,attrs),type_id=result['type_id'],placement_id=place['id'],oem=oem,attributes=attrs)

# Pin executable normalization as well as vocabulary; old publications are never
# silently reinterpreted after a parser/Unicode change.
# Universal templates extend constructive functions without changing existing IDs.
UNIVERSAL=json.loads((DATA/'canonical_universal_v2c.json').read_text(encoding='utf-8'))
UNIVERSAL_TYPES={}
for rule in UNIVERSAL['types']:
    record=type_record(rule['name'],rule['category'],rule['subcategory'],rule['provenance'])
    UNIVERSAL_TYPES[record['id']]=rule
    if record['id'] not in TYPES:
        TYPES[record['id']]=record
        # Only a complete Ukrainian technical name in its explicit category context.
        LEX.setdefault(surface({'title':rule['name']})['phrase'],[]).append({**rule,'aliases':[rule['name']],'categories':[rule['category']],'subcategories':[rule['subcategory']],'type_id':record['id']})

# Extra UA/RU function names for common parts. Types stay functions only; no new catalogue.
SYNONYMS=json.loads((DATA/'canonical_synonyms_v1.json').read_text(encoding='utf-8'))

def _register(record,rule,aliases):
    for alias in aliases:
        phrase=surface({'title':alias})['phrase']
        if phrase and not any(r['type_id']==record['id'] for r in LEX.get(phrase,[])):
            LEX.setdefault(phrase,[]).append({**rule,'aliases':list(aliases),'type_id':record['id']})

for rule in SYNONYMS['types']:
    record=type_record(rule['name'],rule['category'],rule['subcategory'],{'source':SYNONYMS['version'],'evidence':SYNONYMS['provenance']})
    TYPES.setdefault(record['id'],record)
    _register(record,{k:v for k,v in rule.items() if k!='aliases'},[rule['name'],*rule['aliases']])

for item in SYNONYMS['synonyms']:
    targets=[tid for tid,t in TYPES.items() if t['name']==item['type'] and (item.get('category') is None or t['category']==item['category'])]
    if len(targets)!=1:continue
    base=next((r for rules in LEX.values() for r in rules if r['type_id']==targets[0]),None)
    if base:_register(TYPES[targets[0]],{k:v for k,v in base.items() if k not in ('aliases','type_id')},item['aliases'])

# Master constructive types are the project's own reference list (166 functions with Oracle PRD ids).
# They join the same vocabulary: one canonical type per function, with the Master key and every PRD id
# resolving to it. A function that already exists keeps its identifier; nothing is renamed.
SEED_FILE=DATA/'master_parts_seed_v02.tsv'
SEED_ROOTS={'Двигун':'Силовий агрегат','Паливна система':'Силовий агрегат','Випуск':'Силовий агрегат','Трансмісія':'Силовий агрегат',
 'Охолодження':'Охолодження','Ходова':'Ходова частина','Кермове':'Ходова частина','Гальма':'Гальмівна система','Кузов':'Кузов','Кріплення':'Кузов',
 'Вантажне авто':'Кузов','Салон':'Салон','Клімат':'Салон','Електрика':'Електрика','Електропривід':'Електрика','Освітлення':'Освітлення','Безпека':'Безпека'}
MASTER_TYPES={}
PRD_TYPES={}

def _unique_type(name):
    found=[tid for tid,t in TYPES.items() if norm(t['name'])==norm(name)]
    return found[0] if len(found)==1 else None

for _line in SEED_FILE.read_text(encoding='utf-8').splitlines():
    if not _line.strip() or _line.startswith('#'):continue
    _key,_name,_path,_prds=_line.split('|')[:4]
    _root,_,_sub=_path.partition('/')
    _category=SEED_ROOTS.get(_root)
    if not _category:continue
    _known={r['type_id'] for r in LEX.get(surface({'title':_name})['phrase'],[])}
    if len(_known)>1:continue
    _tid=next(iter(_known)) if _known else _unique_type(_name)
    if _tid is None:
        _record=type_record(_name,_category,_sub,{'source':'master_parts_seed_v02','evidence':'Master constructive type; function only, no fitment'})
        TYPES.setdefault(_record['id'],_record);_tid=_record['id']
        _register(_record,{'name':_name,'category':_category,'subcategory':_sub,'categories':[_category,_root],'applicability':{'groups':['E'],'required_fields':[]}},[_name])
    else:
        _base=next((r for rules in LEX.values() for r in rules if r['type_id']==_tid),None)
        if _base:_register(TYPES[_tid],{k:v for k,v in _base.items() if k not in ('aliases','type_id')},[_name])
    MASTER_TYPES[_key]=_tid
    for _p in _prds.split(','):
        if _p.strip().isdigit():PRD_TYPES.setdefault(int(_p),_tid)

CATEGORY_UNIVERSE={norm(c) for rules in LEX.values() for r in rules for c in r['categories']}
ALIAS_VOCAB={token for phrase in LEX for token in phrase.split()}

FAMILY={norm(section):{norm(x) for x in groups} for section,groups in SYNONYMS['category_families'].items()}
# A Master/market section root that names its own group (Клімат, Ходова, Гальма...) may hold the
# canonical groups it maps to, in addition to the explicit families above.
for _root,_group in SEED_ROOTS.items():
    FAMILY.setdefault(norm(_root),set()).add(norm(_group))
FAMILY.setdefault(norm('Клімат'),set()).update({norm('Охолодження'),norm('Електрика'),norm('Салон')})

def _noise(token):
    # Latin brands/models, letter+digit codes and long part numbers carry no function. Short plain
    # numbers are kept, so an unexplained figure still blocks an automatic type.
    return bool(re.fullmatch(r'[a-z]+',token) or re.fullmatch(r'\d{5,}',token) or (re.search(r'\d',token) and re.search(r'[^\W\d_]',token)))

# Function words and execution attributes never name the function. Russian spellings fold to the
# Ukrainian letters so one alias serves both languages. Used for the token-set comparison only.
STOP_WORDS=frozenset('з із у в на для під та і и с со по'.split())
ATTRIBUTE_WORDS=frozenset('узкий узкая узкое вузький вузька широкий широкая широка hev phev підсвічуванням підсвічування подсветкой подсветка'.split())
_FOLD=str.maketrans({'ы':'и','э':'е','ё':'е','ъ':None,'ї':'і','є':'е'})

def token_key(phrase):
    return frozenset(t.translate(_FOLD) for t in phrase.split()
                     if t not in STOP_WORDS and t not in ATTRIBUTE_WORDS and (t in ALIAS_VOCAB or not _noise(t)))

TOKEN_INDEX={}
for _phrase,_rules in LEX.items():
    _key=token_key(_phrase)
    if not _key:continue
    for _rule in _rules:
        if not any(r['type_id']==_rule['type_id'] for r in TOKEN_INDEX.setdefault(_key,[])):TOKEN_INDEX[_key].append(_rule)

# Plan.parts / Oracle generic part types (curated Ukrainian catalogue, shared with the Data Engine).
# Same rule as the Master seed: a function that already exists keeps its identifier; a new type is
# created only when neither the exact phrase nor the token set is known. Ambiguity is skipped, never forced.
from app.services.plan_parts_catalogue import CURATED as _CURATED, SECTION_GROUPS as _GROUPS, FILE as _CATALOGUE_FILE
CATALOGUE_TYPES={}

def _complete(phrase,key):
    # The token set may stand in for the phrase only when it dropped nothing but stop/attribute words.
    return len(key)>=2 and key=={t.translate(_FOLD) for t in phrase.split() if t not in STOP_WORDS and t not in ATTRIBUTE_WORDS}

for _sid,_row in sorted(_CURATED.items()):
    if _row['kind'] not in ('part','kit') or not _row['uk']:continue
    _phrase=surface({'title':_row['uk']})['phrase']
    if not _phrase:continue
    _key=token_key(_phrase)
    _known={r['type_id'] for r in LEX.get(_phrase,[])}|{r['type_id'] for r in TOKEN_INDEX.get(_key,[])}
    if len(_known)>1:continue
    if _known:
        CATALOGUE_TYPES[_sid]=next(iter(_known));continue
    _tid=_unique_type(_row['uk'])
    if _tid is None:
        _record=type_record(_row['uk'],_row['section'],_row['subcategory'],{'source':'plan_parts_catalogue_uk_v1','evidence':'Plan.parts/Oracle generic type; function only, no fitment'})
        TYPES.setdefault(_record['id'],_record);_tid=_record['id']
        _group,_cats=_GROUPS[_row['section']]
        _rule={'name':_row['uk'],'category':_group,'subcategory':_row['subcategory'],'categories':_cats,'applicability':{'groups':['E'],'required_fields':[]},'aliases':[_row['uk']],'type_id':_tid}
        LEX.setdefault(_phrase,[]).append(_rule)
        if _complete(_phrase,_key):
            TOKEN_INDEX.setdefault(_key,[]).append(_rule)
    CATALOGUE_TYPES[_sid]=_tid

from hashlib import sha256
RULE_FINGERPRINT=digest([RULES,UNIVERSAL,SYNONYMS,'token-index.v2',sha256(SEED_FILE.read_bytes()).hexdigest(),sha256(_CATALOGUE_FILE.read_bytes()).hexdigest(),sha256((Path(__file__).parent/'plan_parts_catalogue.py').read_bytes()).hexdigest(),sha256((DATA/'xc90_107555_navigation.json').read_bytes()).hexdigest(),sha256(Path(__file__).read_bytes()).hexdigest(),sha256((Path(__file__).parent/'canonical_terms.py').read_bytes()).hexdigest(),unicodedata.unidata_version])
