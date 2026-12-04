"""Import of a finished download package: every file is matched to the request that produced it, nothing is requested."""
import hashlib
import json
import zipfile
from pathlib import Path

from app.partsbond import PartsBondError
from app.partsbond.tree import child_request

MAX_FILES, MAX_TOTAL = 5000, 400 * 1024 * 1024


def read_package(path, sha256=None):
    """{name: bytes} of a ZIP or an unpacked folder."""
    path = Path(path)
    if path.is_dir():
        return {p.relative_to(path).as_posix(): p.read_bytes() for p in sorted(path.rglob("*.json"))}
    if sha256 and hashlib.sha256(path.read_bytes()).hexdigest() != sha256.lower():
        raise PartsBondError("Контрольна сума пакета не збігається")
    with zipfile.ZipFile(path) as package:
        items = [i for i in package.infolist() if not i.is_dir()]
        if len(items) > MAX_FILES or sum(i.file_size for i in items) > MAX_TOTAL:
            raise PartsBondError("Пакет завеликий")
        if any(i.filename.startswith(("/", "\\")) or ".." in Path(i.filename).parts for i in items):
            raise PartsBondError("Некоректна назва файла в пакеті")
        return {i.filename: package.read(i) for i in items if i.filename.endswith(".json")}


def import_package(store, files):
    """Saves VIN, groups, structures and parts. A second import of the same package changes nothing."""
    load = lambda name: json.loads(files[name].decode("utf-8-sig"))
    missing = [n for n in ("VIN.json", "MAIN_GROUPS.json") if n not in files]
    if missing:
        raise PartsBondError("У пакеті немає " + ", ".join(missing))
    data = load("VIN.json")["data"]
    identity = dict(vin=data["vin"], brandCode=data["brandCode"], mcid=data["mcid"])
    used, report = set(), dict(saved=0, already_saved=0, structures=0, parts=0, not_loaded=0)

    def save(method, params, raw):
        report["saved" if store.put(method, params, raw, origin="package") else "already_saved"] += 1

    def response(key):
        name = "responses/" + hashlib.sha256(key.encode()).hexdigest() + ".json"
        if name not in files:
            return None, None
        used.add(name)
        return files[name], load(name)

    save("vin", {"vin": identity["vin"]}, files["VIN.json"])
    groups = load("MAIN_GROUPS.json")
    # the package keeps only the list; the envelope of the original answer is restored and marked by its origin
    save("group", identity, json.dumps(dict(code=1, data=groups), ensure_ascii=False).encode())
    queue = [(str(g["num"]), None) for g in groups]
    while queue:
        num, parent = queue.pop(0)
        key = f"structure:{num}:root" if parent is None else f"structure:{num}:{parent['subgroup']}:{parent['level']}:{parent['full_path']}"
        raw, body = response(key)
        if raw is None:
            raise PartsBondError("У пакеті немає відповіді для гілки каталогу")
        params = {**identity, "num": num} if parent is None else child_request(parent, mcid=identity["mcid"], brand=identity["brandCode"], vin=identity["vin"])
        save("structure", params, raw)
        report["structures"] += 1
        for row in body["data"]:
            if row["has_child"] == 1:
                if parent is not None and row["level"] <= parent["level"]:
                    raise PartsBondError("Рівень дочірньої групи не зростає")
                queue.append((num, row))
                continue
            raw, part = response(f"part:{row['num']}:{row['subgroup']}:{row['mid']}")
            if raw is None:
                report["not_loaded"] += 1
                continue
            if str(part["data"].get("mid")) != str(row["mid"]):
                raise PartsBondError("Відповідь належить іншому вузлу")
            save("part", {**identity, "num": row["num"], "mid": row["mid"], "subgroup": row["subgroup"]}, raw)
            report["parts"] += 1
    unknown = [n for n in files if n.startswith("responses/") and n not in used]
    if unknown:
        raise PartsBondError(f"У пакеті {len(unknown)} відповідей без відомого запиту")
    store.journal(event="package_imported", **report)
    return {**identity, **report}
