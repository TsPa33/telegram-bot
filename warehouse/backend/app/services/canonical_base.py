"""Pure primitives of the canonical core: no ORM, database, web framework or network.

The catalogue core imports them from here; the import services re-export the same objects.
"""
import hashlib
import json

CATEGORY_ALIASES = {
    'Інтер': 'Інтер’єр / салон', 'Интерьер / салон': 'Інтер’єр / салон', 'Салон': 'Інтер’єр / салон',
    'Двигатель': 'Двигун', 'Двери': 'Двері', 'Электрика': 'Електрика',
    'Тормозная система': 'Гальмівна система', 'Подвеска и рулевое': 'Підвіска та кермове управління',
    'Підвіска і рульове': 'Підвіска та кермове управління', 'Трансмиссия': 'Трансмісія',
    'Колёса': 'Колеса', 'Олія та рідини': 'Оливи та рідини', 'Масло и жидкости': 'Оливи та рідини',
}


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
