"""Use CarPot's versioned nomenclature for exact, context-aware title matches."""
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
import re
import sys

from normalization import rule_key


def lexical_key(value):
    return ' '.join(re.sub(r"[^\w]+", " ", rule_key(value)).split())


@lru_cache(maxsize=1)
def vocabulary():
    directory = (Path(sys._MEIPASS)/'canonical-data' if hasattr(sys,'_MEIPASS')
                 else Path(__file__).resolve().parents[2]/'warehouse/backend/app/data')
    names = defaultdict(list)
    for filename in ('canonical_rules_v1_5.json','canonical_universal_v2c.json'):
        for record in json.loads((directory/filename).read_text(encoding='utf-8'))['types']:
            for alias in {record['name'],*record.get('aliases',[])}:
                names[lexical_key(alias)].append(record)
    return names


FEATURES = {
    'technology': r'\b(?:led|ксенон|xenon|галоген|halogen|adaptive|адаптивн\w*)\b',
    'engine': r'\b(?:[tbd][1-9]|[bd]\d{4}[a-z]\d{0,3})\b',
    'power': r'\b\d+(?:[.,]\d+)?\s*(?:kw|квт)\b',
    'dimensions': r'\b\d{2,3}[/xх×]\d{1,2}\s*(?:мм|mm)\b',
    'documented_options': r'\b(?:bowers\s*&?\s*wilkins|harman\s+kardon|keyless|bsm|із захистом дітей|з підсвічуванням)\b',
    'equipment': r'\b(?:awd|fwd|rwd|hybrid|phev|hev|безпневм\w*|пневм\w*|r-design|inscription|momentum)\b',
}
DIRECTIONS = r'\b(?:лів\w*|лев\w*|left|lh|прав\w*|right|rh|передн\w*|front|задн\w*|rear)\b'


def review_phrase(title, vehicle, record):
    phrase = rule_key(title)
    for value in (vehicle.get('manufacturer'),vehicle.get('model'),record.get('oem'),record.get('source_article')):
        token = rule_key(value)
        if len(token)>=3:
            phrase = re.sub(r'(?<!\w)'+re.escape(token)+r'(?!\w)',' ',phrase)
    phrase = re.sub(r'\b(?:19|20)\d{2}\b|\b\d{2}\s*[-–]\s*\d{2}\b',' ',phrase)
    phrase = re.sub(DIRECTIONS,' ',phrase)
    # Keep equipment and functional descriptors in review groups.
    return lexical_key(phrase)


def match(title, record, vehicle):
    phrase = rule_key(title)
    features = {}
    for field,pattern in FEATURES.items():
        values = sorted(set(re.findall(pattern,phrase)))
        if values:
            features[field] = values
    for field in ('manufacturer','model'):
        token = rule_key(vehicle.get(field))
        if token:
            phrase = re.sub(r'(?<!\w)'+re.escape(token)+r'(?!\w)', ' ',phrase)
    for field in ('oem','source_article'):
        token = rule_key(record.get(field))
        if len(token)>=5:
            phrase = re.sub(r'(?<!\w)'+re.escape(token)+r'(?!\w)', ' ',phrase)
    phrase = re.sub(r'\b(?:19|20)\d{2}\b|\b\d{2}\s*[-–]\s*\d{2}\b',' ',phrase)
    phrase = re.sub(DIRECTIONS,' ',phrase)
    for pattern in FEATURES.values():
        phrase = re.sub(pattern,' ',phrase)
    options = vocabulary().get(lexical_key(phrase), [])
    matches = {}
    for option in options:
        categories = [rule_key(c) for c in option.get('categories',[option['category']])]
        if rule_key(record['category']) not in categories and rule_key(record['subcategory'])!=rule_key(option['subcategory']):
            continue
        required = option.get('subcategories')
        if required and rule_key(record['subcategory']) not in {rule_key(x) for x in required}:
            continue
        if any(key.startswith(('require_','forbidden_')) for key in option):
            continue
        value = option['name'],option['category'],option['subcategory']
        matches[tuple(map(rule_key,value))] = value
    return (next(iter(matches.values())) if len(matches)==1 else None), features, len(matches)>1
