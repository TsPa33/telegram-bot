"""Aleto product card (already saved HTML) -> catalogue facts about the OEM. Parsing only: this module never fetches.

Fields used (all present on /ua/detail/ pages, checked 2026-12-09):
  «Назва в каталозі: Fuel Rail - Volvo (31478556)»  -> catalogue name (EN), catalogue make, the number the catalogue shows
                                                       (when it differs from the listing's OEM it is a replacement candidate)
  «Опис в каталозі …»                                -> catalogue description (applicability text)
  JSON-LD PropertyValue «Оригінальний номер», «Група» -> the listing's numbers, the shop group
  table «Сумісність» (Рік | Марка | Модель | Комплектація | Двигун) -> applications AS THE SHOP STATES THEM (never VIN fitment)
Fetching cards is a separate, explicit, rate-limited operation that needs the owner's approval (no mass re-parsing).
"""
from __future__ import annotations

import html as htmllib
import re

TAG = re.compile(r"<[^>]+>")


def _text(s):
    return re.sub(r"\s+", " ", htmllib.unescape(TAG.sub(" ", s))).strip()


def parse(page: str) -> dict:
    from app.recognition.catalogue_names import split_name

    out = dict(catalog_name_raw=None, catalog_name=None, catalog_make=None, catalog_number=None, catalog_description=None,
               original_numbers=[], group=None, applications=[])
    if not page:
        return out
    m = re.search(r"Назва в каталозі:\s*(.*?)<br", page, re.S)
    if m:
        out["catalog_name_raw"] = _text(m.group(1))
        out["catalog_name"], out["catalog_make"], out["catalog_number"] = split_name(out["catalog_name_raw"])
    m = re.search(r"Опис в каталозі[^:]*:\s*(.*?)<br", page, re.S)
    out["catalog_description"] = _text(m.group(1)) if m else None
    m = re.search(r'"name":\s*"Оригінальний номер",\s*"value":\s*"([^"]*)"', page)
    if m:
        out["original_numbers"] = [x.strip() for x in m.group(1).split(",") if x.strip()]
    m = re.search(r'"name":\s*"Група",\s*"value":\s*"([^"]*)"', page)
    out["group"] = m.group(1) if m else None
    i = page.find("Сумісність")
    if i >= 0:
        j = page.find("<table", i)
        k = page.find("</table>", j)
        if 0 <= j < k:
            for tr in re.findall(r"<tr>(.*?)</tr>", page[j:k], re.S):
                tds = [_text(x) for x in re.findall(r"<td>(.*?)</td>", tr, re.S)]
                if len(tds) >= 5:
                    out["applications"].append(dict(year=tds[0], make=tds[1], model=tds[2], trim=tds[3], engine=tds[4]))
    return out


def evidence(article: str, card: dict, oem_code: str, *, names=None, retrieved_at=None):
    """Registry evidence + replacement + applications of one card for one listing OEM (code as oem.code_of)."""
    from app.recognition import oem as oemlib
    from app.recognition.registry import Evidence

    if not card.get("catalog_name"):
        return None, [], []
    mapped = names.map(card["catalog_name_raw"]) if names else dict(target=None, status="unknown", rule=None)
    num = card.get("catalog_number")
    repl = num if num and oemlib.code_of(num) != oem_code else None
    ev = Evidence(source="aleto_card", ref=str(article), name=card["catalog_name"], lang="en",
                  type_name=mapped["target"] if mapped["status"] == "type" else None, mapping=mapped.get("rule"),
                  replacement=repl, retrieved_at=retrieved_at,
                  function=mapped["target"] if mapped["status"] in ("type", "no_master_type") else None)
    replacements = [dict(code=oemlib.code_of(repl), raw=repl, relation="catalogue_shows_number", source="aleto_card", ref=str(article),
                         note="the shop catalogue shows this number for the part; supersession direction not stated")] if repl else []
    apps = []
    if card.get("applications"):
        models = sorted({a["model"] for a in card["applications"]})
        years = sorted({a["year"] for a in card["applications"]})
        apps.append(dict(source="aleto_card", ref=str(article), level="model_year_as_listed", models=models,
                         years=[years[0], years[-1]] if years else [], rows=len(card["applications"]),
                         note="applications as the shop lists them; not a verified fitment for a VIN or modification"))
    return ev, replacements, apps
