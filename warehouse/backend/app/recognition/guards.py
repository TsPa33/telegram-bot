"""Conflict Detector: constructive negative evidence that blocks an automatic type.

Three independent guards, each returning a reason (never a score):
  context   the title is about the tailgate / hood, the candidate type is a side-door function;
  head      the title starts with a component word (bracket, cover, sensor ...) and the candidate type is another function;
  function  pairs that must never be confused (pulley / differential damper / drive unit vs suspension shock absorber;
            housing vs filter element; engine assembly vs block / head / short block ...).
The lexicon's own targets are curated and pass the context guard only (they already encode their heads).
"""
from __future__ import annotations

from app.recognition.normalize import fold

VERSION = "carpot.recognition.guards.v3"


def _f(words):
    return tuple(fold(w) for w in words.split())


def _has(toks, stems):
    return any(t.startswith(s) for t in toks for s in stems)


TAILGATE = _f("багажн")
DOOR_TYPE = fold("двер")
TAILGATE_TYPE = fold("багажн")

# Title head (first function word) -> type-name heads it may become. A head not listed here is not guarded.
HEADS = {
    "кронштейн": "кронштейн кріплення опора тримач рамка",
    "кріплення": "кріплення кронштейн опора тримач",
    "крепление": "кріплення кронштейн опора тримач",
    "болт": "болт комплект",
    "гайка": "гайка",
    "кришка": "кришка",
    "крышка": "кришка",
    "накладка": "накладка обшивка облицювання молдинг декоративна",
    "обшивка": "обшивка накладка облицювання",
    "заглушка": "заглушка",
    "скоба": "скоба кронштейн",
    "датчик": "датчик витратомір лямбда сенсор радар",
    "сенсор": "датчик сенсор",
    "проводка": "джгут кабель проводка комплект ремонтний",
    "трубка": "трубка патрубок шланг труба паливний маслопровід",
    "трубки": "трубка патрубок шланг труба маслопровід",
    "шланг": "шланг патрубок трубка гальмівний паливний маслопровід",
    "клапан": "клапан форсунка",
    "кнопка": "кнопка перемикач вимикач",
    "кнопки": "кнопка перемикач вимикач",
    "мотор": "мотор електродвигун двигун привід насос",
    "моторчик": "мотор електродвигун привід насос",
    "актуатор": "привід мотор електродвигун",
    "ручка": "ручка рукоятка",
    "ущільнювач": "ущільнювач ущільнення сальник",
    "молдинг": "молдинг накладка",
    "корпус": "корпус",
    "втулка": "втулка напрямна",
    "пружина": "пружина",
    "ролик": "ролик обвідний натяжний",
    "шків": "шків",
    "шкив": "шків",
    "відбійник": "відбійник буфер",
    "емблема": "емблема",
    "щиток": "щиток панель",
    "дефлектор": "дефлектор",
    "решітка": "решітка",
    "петля": "петля",
    "замок": "замок",
    "трос": "трос",
    "подушка": "подушка опора кріплення шторка",
    "опора": "опора кріплення кронштейн шарнір",
    "насос": "насос",
    "помпа": "насос",
    "блок": "блок гідроблок гідравлічний",
    "привід": "привід",
    "привод": "привід",
    "редуктор": "диференціал роздавальна",
    "фільтр": "фільтр",
    "фильтр": "фільтр",
    # CP-01.9 (2.1.2): heads that named another object than the type a rule fired for (corpus-checked)
    "патрубок": "патрубок шланг трубка труба маслопровід повітропровід впускний",
    "дифузор": "дифузор кожух",
    "кожух": "кожух захисний дифузор",
    "лючок": "лючок корпус привід петля замок",
    "лючек": "лючок корпус привід петля замок",
    "керування": "блок перемикач кнопка панель підкермовий багатофункціональний",
    "консоль": "консоль накладка бокс",
    "траса": "труба вихлопна глушник середній",
    "підсилювач": "підсилювач",
}
HEADS = {fold(k): _f(v) for k, v in HEADS.items()}

# (stems in the title, type names never acceptable for such a title)
FUNCTION_PAIRS = [
    (_f("шків шкив балансир гасител демпфер редуктор диференц дифференц привід привод drive тягов"), {"Амортизатор", "Стійка підвіски"}),
    (_f("корпус"), {"Повітряний фільтр", "Масляний фільтр", "Паливний фільтр", "Термостат", "Салонний фільтр"}),
    (_f("елемент"), {"Корпус повітряного фільтра", "Корпус масляного фільтра", "Корпус паливного фільтра"}),
    (_f("гбц головк блок short шорт"), {"Двигун у зборі"}),
    (_f("кришк накладк кронштейн подушк опор датчик проводк кожух"), {"Двигун у зборі", "Блок циліндрів", "Головка блока циліндрів"}),
    (_f("стійк стойк"), {"Амортизатор"} ),
    (_f("кабін"), {"Двері", "Двері кузова"}),
    (_f("акпп кпп коробк трансміс редуктор диференц"), {"Масляний насос", "Масляний фільтр", "Масляний піддон", "Масляний радіатор двигуна",
                                                        "Масляний радіатор"}),
]
# A pillar title is never the shock absorber unless the word "амортиз" is there; handled by the lexicon's strut rule.


def first_word(toks, skip=frozenset()):
    return next((t for t in toks if t not in skip and not t.isdigit()), "")


def check(type_name: str, toks: list[str], *, source: str, skip=frozenset(), head_check=None) -> list[str]:
    """Reasons why `type_name` must not be accepted for these title tokens (empty = no objection)."""
    reasons = []
    name = fold(type_name)
    if _has(toks, TAILGATE) and DOOR_TYPE in name and TAILGATE_TYPE not in name:
        reasons.append("context:tailgate_title_vs_side_door_type")
    if type_name == "Двері" and _has(toks, TAILGATE):
        reasons.append("context:tailgate_is_not_a_side_door")
    if head_check is None:
        head_check = source != "lexicon"
    if head_check:
        # Also for lexicon rules without a first-word condition: such a rule can fire on the dependent word
        # ("Кришка пневмоамортизатора", "Трубка клапана EGR"); the title's head must still agree with the type.
        head = first_word(toks, skip)
        allowed = next((v for k, v in HEADS.items() if head.startswith(k)), None)
        words = name.split()
        if allowed is not None and not any(w.startswith(a[:5]) for w in words for a in allowed):
            reasons.append(f"head:{head}->{words[0] if words else ''}")
    if source != "lexicon":
        for stems, banned in FUNCTION_PAIRS:
            if type_name in banned and _has(toks, stems) and not (type_name == "Амортизатор" and _has(toks, _f("амортиз"))
                                                                     and not _has(toks, _f("шків шкив балансир гасител редуктор"))):
                reasons.append("function:" + type_name)
    else:
        for stems, banned in FUNCTION_PAIRS[:1]:
            if type_name in banned and _has(toks, stems):
                reasons.append("function:" + type_name)
    return reasons
