"""Current CarPot catalogue (A), saved factory catalogue (B) and both together (C). Different units are never summed."""
from collections import defaultdict

from app.partsbond import master as mapping


def compare(contract, catalogue):
    a_types = {t["canonical_type_id"]: t for t in contract["types"]}
    a_oem = defaultdict(set)
    for tid, entry in a_types.items():
        for item in entry["oem"]:
            a_oem[item["code"]].add(tid)
    a_positions = sum(max(1, len(t["positions"])) for t in a_types.values())
    a_with_oem = {tid for tid, t in a_types.items() if t["oem"]}

    plan = catalogue["plan"]
    b_types = defaultdict(list)
    for p in plan:
        if p["type_id"]:
            b_types[p["type_id"]].append(p)
    rows = [r for r in catalogue["rows"] if r["oem"]]
    usable = [r for r in rows if r["applicability"] in ("condition_matched", "marked")]
    b_usable, b_all = {r["oem"] for r in usable}, {r["oem"] for r in rows}
    plan_oem = {c for p in plan for c in p["oem"]}

    types_of = defaultdict(set)
    for r in usable:
        if r["mapping"]["type_id"]:
            types_of[r["oem"]].add(r["mapping"]["type_id"])
    same_number = set(a_oem) & b_all
    conflicts = sorted(c for c in set(a_oem) & b_usable if types_of[c] and not types_of[c] & a_oem[c])
    agreed = {c for c in set(a_oem) & b_usable if types_of[c] & a_oem[c]}
    new_types = set(b_types) - set(a_types)
    extra_places = sum(max(0, len(b_types[t]) - max(1, len(a_types[t]["positions"]))) for t in set(b_types) & set(a_types))
    count = lambda status: sum(p["status"] == status for p in plan)
    nodes = catalogue["stats"]["tree"]
    return dict(
        a=dict(title="Чинний каталог CarPot", categories=len({t["category"] for t in a_types.values()}), types=len(a_types), positions=a_positions,
               oem=len(a_oem), types_with_oem=len(a_with_oem)),
        b=dict(title="Заводський каталог", categories=nodes["groups"], groups=nodes["branches"], nodes=nodes["loaded"], types=len(b_types), positions=len(plan),
               oem=len(plan_oem), oem_catalogue=len(b_usable), oem_all=len(b_all), types_with_oem=len(b_types), confirmed_positions=count(mapping.CONFIRMED),
               candidate_positions=count(mapping.CANDIDATE), untyped_positions=count(mapping.UNRESOLVED), with_alternatives=sum(p["alternatives"] > 0 for p in plan)),
        c=dict(title="Разом", types=len(set(a_types) | set(b_types)), positions=a_positions + extra_places + sum(len(b_types[t]) for t in new_types) + count(mapping.UNRESOLVED),
               oem=len(set(a_oem) | plan_oem), types_with_oem=len(a_with_oem | set(b_types)), types_gained_oem=len((set(b_types) & set(a_types)) - a_with_oem),
               new_types=len(new_types)),
        overlap=dict(oem_in_both=len(same_number), oem_in_both_usable=len(set(a_oem) & b_usable), same_function=len(agreed), other_function=conflicts,
                     only_current=len(set(a_oem) - b_all), only_factory_usable=len(b_usable - set(a_oem)),
                     only_factory_in_plan=len(plan_oem - set(a_oem)), types_in_both=len(set(a_types) & set(b_types)),
                     only_current_types=len(set(a_types) - set(b_types))),
        note="Стовпець «Разом» рахує місця чинного каталогу й додає лише нові місця заводського. Нові номери заводського каталогу не є підтвердженими складськими деталями: частина з них альтернативи, кріплення або варіанти кольору.")
