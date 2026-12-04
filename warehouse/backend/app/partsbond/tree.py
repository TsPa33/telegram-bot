"""Catalogue tree of any depth. The provider's hierarchy, flags and order are kept as they are."""
from app.partsbond import PartsBondError

MAX_DEPTH = 12


def child_request(parent, *, mcid, brand, vin):
    """Parameters of the next structure request: p_name and full_condition_path come from the parent itself."""
    if parent.get("has_child") != 1:
        raise PartsBondError("Вузол не має дочірніх груп")
    return dict(brandCode=brand, mcid=mcid, vin=vin, num=parent["num"], level=parent["level"], subgroup=parent["subgroup"],
                p_name=parent["name"], full_condition_path=parent["full_path"])


def node_key(row):
    return "|".join(str(row.get(k, "")) for k in ("num", "subgroup", "mid", "level"))


def normalize(groups, branches):
    """groups: main groups. branches: [(parent key, rows of that structure answer)], parents first.

    The parent is the node whose request returned the row, so any nesting works. Fails on anything that could make an
    incomplete tree look complete."""
    nodes = {}
    for group in groups:
        key = "group:" + str(group["num"])
        if key in nodes:
            raise PartsBondError("Головна група повторюється")
        nodes[key] = dict(key=key, parent=None, num=str(group["num"]), name=str(group["label"]), level=0, has_child=True,
                          marked=None, path="", mid="", subgroup="")
    for parent, rows in branches:
        if parent not in nodes or not nodes[parent]["has_child"]:
            raise PartsBondError("Гілка без батьківської групи")
        for row in rows:
            level, has_child, flag = row.get("level"), row.get("has_child"), row.get("colorvalue")
            if type(level) is not int or not 1 <= level <= MAX_DEPTH or level <= nodes[parent]["level"]:
                raise PartsBondError("Рівень вузла каталогу невідомий або не зростає")
            if has_child not in (0, 1) or flag not in (0, 1, None):
                raise PartsBondError("Невідома ознака вузла каталогу")
            if str(row["num"]) != nodes[parent]["num"]:
                raise PartsBondError("Вузол належить іншій головній групі")
            key = node_key(row)
            if key in nodes:
                raise PartsBondError("Вузол каталогу повторюється")
            nodes[key] = dict(key=key, parent=parent, num=str(row["num"]), subgroup=str(row["subgroup"]), mid=str(row["mid"]), name=str(row["name"]),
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
