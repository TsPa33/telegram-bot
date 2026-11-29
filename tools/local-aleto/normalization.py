"""Conservative title normalization with original text retained by the caller."""
import re
import unicodedata

WORDS = {'аккумулятор':'акумулятор','акб':'акумулятор','кронштэйн':'кронштейн',
         'зеркало':'дзеркало','правое':'праве','левое':'ліве','передняя':'передня','задняя':'задня'}
PHRASES = {'дверная карта':'обшивка дверей','блок управления двигателем':'блок керування двигуном',
           'engine control unit':'блок керування двигуном','door trim panel':'обшивка дверей'}


def rule_key(value):
    return ' '.join(unicodedata.normalize('NFKC', value or '').casefold().split())


def normalize(value, rules=None):
    key = rule_key(value)
    if rules and key in rules:
        return rules[key]
    text = ' '.join(unicodedata.normalize('NFKC', value or '').split())
    for source,target in PHRASES.items():
        text = re.sub(r'(?<!\w)' + re.escape(source) + r'(?!\w)',target,text,flags=re.I)
    text = re.sub(r'[^\W\d_]+',lambda match:WORDS.get(match[0].casefold(),match[0]),text)
    return text[:1].upper()+text[1:]
