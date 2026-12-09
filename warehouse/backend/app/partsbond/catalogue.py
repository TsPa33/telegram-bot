"""One saved vehicle -> one read-only catalogue: tree, rows, mapping, practical plan and honest numbers."""
import re
from collections import Counter, defaultdict

from app.partsbond import CONTRACT, PROVIDER, SCHEMA, PartsBondError, conditions, master as mapping, parts, tree, vehicle
from app.partsbond.store import cache_key
from app.services.constructive_engine import master

SALEABLE = {"component", "assembly", "wear_part", "kit"}


def context_of(node):
    return node["subgroup"] + " " + re.sub(r"\s+", " ", node["name"])


def node_contradiction(node, vin, rules):
    """The node describes a variant this car was built without. rules: (pattern, option code, text)."""
    name = re.sub(r"\s+", " ", node["name"]).strip().casefold()
    for pattern, code, text in rules:
        if code in vin["check"]["codes"] and re.search(pattern, name):
            return text
    bounds = re.search(r"(?:^|\s)(?:ch )?(\d{4,6})?-(\d{4,6})?(?:$|\s|,)", name)
    if bounds and (bounds[1] or bounds[2]) and vin["check"]["chassis"]:
        if not int(bounds[1] or 0) <= vin["check"]["chassis"] <= int(bounds[2] or 10 ** 9):
            return "інший діапазон номерів шасі"
    return None


def positions(rows):
    """Physical places of one function. Rows of one place are alternatives, not several pieces.

    Rows belong together when they share the number of one diagram or the same OEM number in two diagrams."""
    parent = list(range(len(rows)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = {}
    for i, row in enumerate(rows):
        for key in ((row["node"], row["pnum"]) if row["pnum"] else None, row["oem"] or None):
            if key is not None:
                parent[root(i)] = root(first.setdefault(key, i))
    groups = defaultdict(list)
    for i, row in enumerate(rows):
        groups[root(i)].append(row)
    return list(groups.values())


def build_plan(rows):
    """Practical dismantling plan: reference positions only, no stock and no confirmed quantity."""
    by_function = defaultdict(list)
    for row in rows:
        m = row["mapping"]
        if row["applicability"] in ("condition_matched", "marked") and m["part_class"] in SALEABLE and (m["type_id"] or m["proposed"]) and row["oem"]:
            by_function[m["type_id"] or "gap:" + m["proposed"], row["side"], row["position"]].append(row)
    plan, types = [], master()["types"]
    for (function, side, position), members in by_function.items():
        for group in positions(members):
            best = [r for r in group if r["applicability"] == "condition_matched"] or group
            kinds = {r["mapping"]["status"] for r in best}
            codes = list(dict.fromkeys(r["oem"] for r in sorted(best, key=lambda r: r["mapping"]["status"] != mapping.CONFIRMED)))
            stated = {r["quantity"] for r in best if r["quantity"]}
            entry = types.get(function)
            plan.append(dict(
                type_id=None if function.startswith("gap:") else function, name=group[0]["mapping"]["name"],
                category=entry["category"] if entry else "Потребує типу в довіднику", subcategory=entry["subcategory"] if entry else "",
                part_class=group[0]["mapping"]["part_class"], side=side, position=position,
                status=mapping.CONFIRMED if kinds == {mapping.CONFIRMED} else mapping.UNRESOLVED if function.startswith("gap:") else mapping.CANDIDATE,
                oem=codes, alternatives=max(0, len(codes) - 1), reference_quantity=stated.pop() if len(stated) == 1 else None,
                fitment="condition_matched" if any(r["applicability"] == "condition_matched" for r in best) else "marked",
                rows=[r["id"] for r in best], nodes=sorted({r["node"] for r in best})))
    inside = defaultdict(set)
    present = {p["type_id"] for p in plan}
    for assembly in master()["assemblies"]:
        owners = [t for t in assembly["assembly_type_ids"] if t in present]
        for component in assembly["components"]:
            if component.get("type_id") and owners:
                inside[component["type_id"]].update(owners)
    for number, item in enumerate(sorted(plan, key=lambda p: (p["category"], p["name"], p["position"], p["side"])), 1):
        item["id"] = f"p{number}"
        item["part_of"] = sorted(types[t]["name"] for t in inside.get(item["type_id"], ()) if t != item["type_id"])
    return sorted(plan, key=lambda p: int(p["id"][1:]))


def build(store, *, vin, rules, evidence, options=(), node_rules=(), names=None, image=None):
    """names: {'terms': {english base: Ukrainian}, 'nodes': {node name: Ukrainian}}; missing names stay in the original."""
    names = names or {}
    answer = store.get("vin", {"vin": vin})
    if answer is None:
        raise PartsBondError("Для цього VIN немає збереженої відповіді")
    car = vehicle.normalize(answer, options=options)
    if car["vin"] != vin:
        raise PartsBondError("Збережена відповідь належить іншому VIN")
    identity = dict(mcid=car["mcid"], brand=car["brand"], vin=vin)
    groups = store.get("group", dict(mcid=car["mcid"], brandCode=car["brand"], vin=vin))
    if groups is None:
        raise PartsBondError("Немає збережених головних груп")
    anomalies = []                                  # rows of the provider left out of the tree or the parts; the raw answers stay saved
    groups_data = [g for g in groups["data"] if isinstance(g, dict) and g.get("num") is not None]
    branches, queue = [], [("group:" + str(g["num"]), dict(brandCode=car["brand"], mcid=car["mcid"], vin=vin, num=str(g["num"]))) for g in groups_data]
    asked = set()
    while queue:
        parent, request = queue.pop(0)
        signature = cache_key("structure", request)
        if signature in asked:
            anomalies.append(dict(reason="Гілка каталогу повторюється", item=parent))
            continue
        asked.add(signature)
        saved = store.get("structure", request)
        if saved is None or not isinstance(saved.get("data"), list):
            continue  # stays unexpanded and the catalogue is reported as incomplete
        rows_of = [row for row in saved["data"] if isinstance(row, dict)]
        branches.append((parent, rows_of))
        queue.extend((tree.node_key(row), tree.child_request(row, **identity)) for row in rows_of if tree.has_children(row))
    nodes = tree.normalize(groups_data, branches, anomalies)
    rows, diagrams, loaded = [], {}, set()
    for key in nodes["order"]:
        node = nodes["nodes"][key]
        if node["has_child"]:
            continue
        saved = store.get("part", dict(brandCode=car["brand"], mcid=car["mcid"], vin=vin, num=node["num"], mid=node["mid"], subgroup=node["subgroup"]))
        if saved is None:
            continue
        try:
            own, diagrams[key] = parts.normalize_node(node, saved)
        except PartsBondError as error:             # this node's answer cannot be read: it stays saved and is counted as not loaded
            anomalies.append(dict(reason=str(error), item=node["name"][:200]))
            continue
        loaded.add(key)
        node["contradiction"] = node_contradiction(node, car, node_rules)
        rows.extend(own)
    facts = {**car["check"], "codes": set(car["check"]["codes"])}
    contexts = {k: context_of(n) for k, n in nodes["nodes"].items()}
    for row in rows:
        node = nodes["nodes"][row["node"]]
        checked = conditions.evaluate(row["remark"], facts)
        row["conditions"] = [dict(text=text, met=met) for text, met in checked]
        # a row of an unmarked node is an alternative of another variant, whatever its own mark says
        marked = None if row["marked"] is None else row["marked"] and node["marked"] is not False
        row["applicability"] = conditions.applicability(marked, checked)
        if node.get("contradiction") and row["applicability"] in ("marked", "condition_matched"):
            row["applicability"] = "conflict"
        row["mapping"] = mapping.map_occurrence(row, contexts[row["node"]], evidence, rules)
        row["name_uk"] = names.get("terms", {}).get(row["base"].casefold()) or ""
    node_names = {re.sub(r"\s+", " ", k).strip(" ,").casefold(): v for k, v in names.get("nodes", {}).items()}
    for node in nodes["nodes"].values():
        key = re.sub(r"\s+", " ", node["name"].split("$")[0]).strip(" ,").casefold()
        node["name_uk"] = next((node_names[k] for k in (key, re.split(r" ?, ", key)[0]) if k in node_names), "")
    plan = build_plan(rows)
    return dict(contract=CONTRACT, provider=PROVIDER, schema=SCHEMA, vehicle=car, image=image, tree=nodes, rows=rows, diagrams=diagrams,
                plan=plan, stats=dict(statistics(nodes, loaded, rows, diagrams, plan), anomalies=len(anomalies)), anomalies=anomalies[:200],
                agreement=mapping.agreement(rows, evidence, rules, contexts))


def statistics(nodes, loaded, rows, diagrams, plan):
    """Rows, names, types, OEM numbers and positions are counted separately and never added together."""
    marked = [r for r in rows if r["marked"]]
    usable = [r for r in rows if r["applicability"] in ("condition_matched", "marked")]
    codes = lambda items: {r["oem"] for r in items if r["oem"]}

    def by(items, read):
        seen = defaultdict(set)
        for row in items:
            if row["oem"]:
                seen[read(row)].add(row["oem"])
        return {str(k): len(v) for k, v in sorted(seen.items(), key=lambda i: str(i[0]))}

    urls = {d["url"] for d in diagrams.values() if d["url"]}
    return dict(
        tree=tree.stats(nodes, loaded), rows=len(rows), rows_marked=len(marked), rows_without_oem=sum(not r["oem"] for r in rows),
        names=len({r["name"] for r in rows}), names_marked=len({r["name"] for r in marked}), functions_marked=len({r["base"].casefold() for r in marked}),
        oem=len(codes(rows)), oem_marked=len(codes(marked)), oem_usable=len(codes(usable)),
        oem_conflict=len(codes(r for r in rows if r["applicability"] == "conflict") - codes(usable)),
        applicability=dict(Counter(r["applicability"] for r in rows)), mapping_oem=by(usable, lambda r: r["mapping"]["status"]),
        excluded_oem=by((r for r in usable if r["mapping"]["status"] == mapping.EXCLUDED), lambda r: r["mapping"]["part_class"]),
        types=len({r["mapping"]["type_id"] for r in usable if r["mapping"]["type_id"] and r["mapping"]["status"] != mapping.EXCLUDED}),
        proposed_types=len({r["mapping"]["proposed"] for r in usable if r["mapping"]["proposed"]}),
        plan=len(plan), plan_status=dict(Counter(p["status"] for p in plan)), plan_fitment=dict(Counter(p["fitment"] for p in plan)),
        plan_functions=len({p["type_id"] or p["name"] for p in plan}), plan_oem=len({c for p in plan for c in p["oem"]}),
        plan_with_alternatives=sum(p["alternatives"] > 0 for p in plan),
        plan_components_of_assemblies=sum(bool(p["part_of"]) for p in plan), variants_dropped=sum(bool(n.get("contradiction")) for n in nodes["nodes"].values()),
        diagrams=len(urls), diagrams_with_hotspots=sum(bool(d["hotspots"]) for d in diagrams.values()),
        hotspots=sum(len(d["hotspots"]) for d in diagrams.values()), hotspots_linked=sum(h["linked"] for d in diagrams.values() for h in d["hotspots"]))
