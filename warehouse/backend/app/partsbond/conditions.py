"""Second opinion on applicability: conditions written in the row against the factory data of the same VIN.

The provider's availability mark alone is not fitment: it also marks nodes for equipment the car was built without.
True = the factory data satisfy the condition, False = they contradict it, None = the condition cannot be evaluated.
"""
import re

TOKEN = re.compile(r"\(|\)|\bAND\b|\bOR\b|\bNOT\b|,|/|\b[A-Z0-9]{2,6}\b")


def _parse(expression, known):
    """Boolean expression over option codes, without eval. None on anything unexpected."""
    text = expression.upper()
    tokens = TOKEN.findall(text)
    if re.sub(r"\s+", "", TOKEN.sub("", text)):
        return None
    position = 0

    def peek():
        return tokens[position] if position < len(tokens) else None

    def take():
        nonlocal position
        position += 1
        return tokens[position - 1]

    def atom():
        token = peek()
        if token == "(":
            take()
            value = either()
            if peek() != ")":
                raise ValueError
            take()
            return value
        if token == "NOT":
            take()
            return not atom()
        if token is None or token in (")", "AND", "OR", ",", "/"):
            raise ValueError
        return take() in known

    def both():
        value = atom()
        while peek() == "AND":
            take()
            value = atom() and value
        return value

    def either():
        value = both()
        while peek() in ("OR", ",", "/"):
            take()
            value = both() or value
        return value

    try:
        value = either()
        return value if position == len(tokens) else None
    except ValueError:
        return None


def chassis_range(text):
    """(from, to) of 'CH 12-34', 'CH -34', 'CH 12-'."""
    found = re.fullmatch(r"(?:CH|Chassis)\s*(\d*)\s*-\s*(\d*)(?:,\s*FC\s*(\d+))?", text.strip(), re.I)
    if not found or not (found[1] or found[2]):
        return None
    return int(found[1] or 0), int(found[2]) if found[2] else 10 ** 12, found[3]


def evaluate(remark, facts):
    """facts: codes (set), chassis (int|None), factory, interior, colour. [(condition text, result), ...]"""
    out = []
    for part in (p.strip(" .") for p in str(remark or "").split(";")):
        if not part:
            continue
        bounds = chassis_range(part)
        if bounds:
            low, high, factory = bounds
            if facts.get("chassis") is None or factory and not facts.get("factory"):
                out.append((part, None))
            else:
                out.append((part, low <= facts["chassis"] <= high and (not factory or factory == facts["factory"])))
            continue
        named = re.match(r"(Variant|Interior|Colou?r)\s+codes?\s*:\s*(.+)", part, re.I)
        if not named:
            continue
        kind, expression = named[1].casefold(), named[2]
        if kind == "variant":
            out.append((part, _parse(expression, facts["codes"]) if facts.get("codes") else None))
        elif kind == "interior" and facts.get("interior"):
            masks = re.findall(r"[A-Z0-9]{4}", expression.upper())
            out.append((part, any(re.fullmatch(m.replace("X", "."), facts["interior"]) for m in masks) if masks else None))
        elif kind.startswith("colo") and facts.get("colour"):
            codes = re.findall(r"\b\d{3}\b", expression)
            out.append((part, facts["colour"] in codes if codes else None))
        else:
            out.append((part, None))
    return out


def applicability(marked, results):
    """condition_matched | marked | conflict | not_marked"""
    if not marked:
        return "not_marked" if marked is False else "unknown"
    values = [v for _, v in results]
    if False in values:
        return "conflict"
    return "condition_matched" if True in values else "marked"
