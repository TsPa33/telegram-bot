"""Curated Ukrainian catalogue of Plan.parts generic part types (pt_id == Oracle PRD id space).

Pure data loader shared by the canonical vocabulary and the Data Engine. It carries function,
section, subcategory and kind only: never fitment, side, position, OEM or price.
"""
import json
from pathlib import Path

from app.services.catalogue_carpot_sections import SECTIONS, SUBCATEGORIES

DATA = Path(__file__).resolve().parents[1] / "data"
FILE = DATA / "plan_parts_catalogue_uk_v1.tsv"
SUBS = tuple(tuple(label for label, _ in row) for row in SUBCATEGORIES)
KIND_CODES = {"p": "part", "k": "kit", "c": "consumable", "t": "tool", "a": "accessory", "v": "service"}
# Rule categories the market/stock taxonomies use for each CarPot section (relaxed context stays valid).
SECTION_GROUPS = {
    "Двигун та його системи": ("Силовий агрегат", ["Силовий агрегат", "Двигун", "Охолодження", "Електрика"]),
    "Трансмісія та привід": ("Силовий агрегат", ["Силовий агрегат", "Трансмісія", "Ходова частина"]),
    "Підвіска та ходова частина": ("Ходова частина", ["Ходова частина", "Підвіска", "Колеса"]),
    "Кермове управління": ("Ходова частина", ["Ходова частина", "Підвіска та кермове управління"]),
    "Гальмівна система": ("Гальмівна система", ["Гальмівна система"]),
    "Кузов та зовнішні деталі": ("Кузов", ["Кузов", "Двері"]),
    "Салон та інтер’єр": ("Салон", ["Салон", "Інтер’єр / салон"]),
    "Електрика та електроніка": ("Електрика", ["Електрика"]),
    "Освітлення": ("Освітлення", ["Освітлення", "Електрика", "Кузов"]),
    "Кліматична система": ("Салон", ["Салон", "Клімат", "Електрика", "Охолодження"]),
    "Системи безпеки": ("Безпека", ["Безпека", "Салон"]),
    "Обладнання та витратні матеріали": ("Обладнання та витратні матеріали", ["Обладнання та витратні матеріали"]),
}


def load_curated():
    glossary = {k.casefold(): v for k, v in json.loads((DATA / "plan_parts_uk_glossary.json").read_text(encoding="utf-8")).items()}
    out = {}
    for line in FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        pt, en, uk, where, kind = line.split("|")
        section, sub = where.split(".")
        out[int(pt)] = dict(en=en, uk=uk or glossary.get(en.casefold(), ""), section=SECTIONS[int(section)],
                            subcategory=SUBS[int(section)][int(sub)], kind=KIND_CODES[kind])
    # Reviewed Oracle names of the control vehicle fill the ids the Plan.parts catalogue does not carry.
    for prd, (en, uk, section, sub) in json.loads((DATA / "xc90_107555_navigation.json").read_text(encoding="utf-8")).items():
        if int(prd) not in out and section in SECTIONS and uk and sub:
            out[int(prd)] = dict(en=en, uk=uk, section=section, subcategory=sub, kind="part")
    return out


CURATED = load_curated()
