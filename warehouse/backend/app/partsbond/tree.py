"""Catalogue tree of any depth. The provider's hierarchy, flags and order are kept as they are."""
from app.partsbond import PartsBondError

MAX_DEPTH = 12


def child_request(parent, *, mcid, brand, vin):
    """Parameters of the next structure request: p_name and full_condition_path come from the parent itself."""
    if not has_children(parent):
        raise PartsBondError("Вузол не має дочірніх груп")
    return dict(brandCode=brand, mcid=mcid, vin=vin, num=parent["num"], level=parent.get("level"), subgroup=parent.get("subgroup"),
                p_name=parent.get("name"), full_condition_path=parent.get("full_path"))


def has_children(row):
    return _int(row.get("has_child")) == 1


def node_key(row):
    return "|".join(str(row.get(k, "")) for k in ("num", "subgroup", "mid", "level"))


def _int(value):
    """The provider writes numbers as numbers or as digit strings."""
    return int(value) if isinstance(value, str) and value.strip().isdigit() else value


def normalize(groups, branches, anomalies=None):
    """groups: main groups. branches: [(parent key, rows of that structure answer)], parents first.

    The parent is the node whose request returned the row, so any nesting works. Without ``anomalies`` it fails on anything that
    could make an incomplete tree look complete. With a list, such a row is left out and named in the list instead: the saved
    answers stay as they are and the rest of the catalogue is still formed, never reported as more complete than it is."""
    def refuse(text, item=None):
        if anomalies is None:
            raise PartsBondError(text)
        anomalies.append(dict(reason=text, item=str(item)[:200]))

    nodes = {}
    for group in groups:
        key = "group:" + str(group.get("num"))
        if key in nodes:
            refuse("Головна група повторюється", group.get("num"))
            continue
        nodes[key] = dict(key=key, parent=None, num=str(group.get("num")), name=str(group.get("label") or group.get("name") or ""), level=0, has_child=True,
                          marked=None, path="", mid="", subgroup="")
    for parent, rows in branches:
        if parent not in nodes or not nodes[parent]["has_child"]:
            refuse("Гілка без батьківської групи", parent)
            continue
        for row in rows:
            level, has_child, flag = _int(row.get("level")), _int(row.get("has_child")), _int(row.get("colorvalue"))
            if type(level) is not int or not 1 <= level <= MAX_DEPTH or level <= nodes[parent]["level"]:
                refuse("Рівень вузла каталогу невідомий або не зростає", row.get("name"))
                continue
            if has_child not in (0, 1) or flag not in (0, 1, None):
                refuse("Невідома ознака вузла каталогу", row.get("name"))
                continue
            if str(row.get("num")) != nodes[parent]["num"]:
                refuse("Вузол належить іншій головній групі", row.get("name"))
                continue
            key = node_key(row)
            if key in nodes:
                refuse("Вузол каталогу повторюється", row.get("name"))
                continue
            nodes[key] = dict(key=key, parent=parent, num=str(row["num"]), subgroup=str(row.get("subgroup") or ""), mid=str(row.get("mid") or ""), name=str(row.get("name") or ""),
                              level=level, has_child=has_child == 1, marked=None if flag is None else flag == 1, path=str(row.get("full_path") or ""))
    with_children = {n["parent"] for n in nodes.values()}
    order = []

    def visit(parent):  # the provider's own order inside every group
        for key in children.get(parent, ()):
            order.append(key)
            visit(key)

    children = {}
    for key, node in nodes.items():
        children.setdefault(node["parent"], []).append(key)
    visit(None)
    return dict(nodes=nodes, order=order, unexpanded=[k for k, n in nodes.items() if n["has_child"] and k not in with_children])


def stats(tree, loaded):
    leaves = [k for k, n in tree["nodes"].items() if not n["has_child"]]
    return dict(groups=sum(n["level"] == 0 for n in tree["nodes"].values()),
                branches=sum(n["has_child"] and n["level"] > 0 for n in tree["nodes"].values()), leaves=len(leaves),
                loaded=sum(k in loaded for k in leaves), not_loaded=sum(k not in loaded for k in leaves),
                depth=max(n["level"] for n in tree["nodes"].values()) + 1, unexpanded=len(tree["unexpanded"]),
                complete=not tree["unexpanded"] and all(k in loaded for k in leaves))
