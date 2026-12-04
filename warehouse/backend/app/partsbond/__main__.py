"""Private pilot tools. python -m app.partsbond <command>. Only `fetch` can contact the provider and it is off by default."""
import argparse
import json
import sys
from pathlib import Path

from app.partsbond import PartsBondError, archive, catalogue, media, service
from app.partsbond.compare import compare
from app.partsbond.master import Evidence, Rules, read_rows
from app.partsbond.store import Store, estimate, run_batch, write_atomic


def text(path):
    return path.read_text("utf-8-sig") if path.is_file() else ""


def load_rules(root):
    folder = Path(root) / "mapping"
    rules = Rules(text(folder / "names.tsv"), text(folder / "offer_rules.tsv"))
    options = [dict(code=c, group=g, present=p == "+", name=n) for c, g, p, n in read_rows(text(folder / "equipment.tsv"), "|", 4)]
    facts = {c: (k, label, value) for c, k, label, value in read_rows(text(folder / "option_facts.tsv"), "|", 4)}
    known = {o["code"] for o in options}
    options = [{**o, "fact": facts.get(o["code"])} for o in options]
    if set(facts) - known:
        raise PartsBondError("option_facts.tsv: код без опису в equipment.tsv")
    node_rules = [tuple(line.rsplit("|", 2)) for line in text(folder / "node_conflicts.tsv").splitlines() if line.strip() and not line.startswith("#")]
    pairs = lambda name: dict(line.replace(" (уточнити)", "").split("|", 1) for line in text(folder / name).splitlines() if "|" in line)
    return rules, options, node_rules, dict(terms=pairs("terms.tsv"), nodes=pairs("nodes.tsv"))


def load_evidence(path, rules, codes):
    evidence = Evidence()
    if path:
        data = json.loads(Path(path).read_text("utf-8"))
        for item in data.get("types", ()):
            if item["oem"] in codes:
                evidence.add_type(item["oem"], item["type_id"], item["source"])
        evidence.add_offers(data.get("offers", ()), rules, manufacturer=data["manufacturer"], model=data["model"], codes=codes)
    return evidence


def build(args):
    store = Store(args.root)
    rules, options, node_rules, names = load_rules(args.root)
    codes = set()
    for path in (Path(args.root) / "raw" / "node").glob("*.json"):
        body = json.loads(json.loads(path.read_bytes())["body"])
        codes.update(str(r.get("pid") or "").strip() for g in body["data"]["part_detail"] for r in g)
    image_file = Path(args.root) / "media" / "vehicle.json"
    image = json.loads(text(image_file)).get(args.vin) if image_file.is_file() else None
    data = catalogue.build(store, vin=args.vin, rules=rules, evidence=load_evidence(args.evidence, rules, codes - {""}), options=options,
                           node_rules=node_rules, names=names, image=image)
    if args.compare:
        data["comparison"] = compare(json.loads(Path(args.compare).read_text("utf-8")), data)
    if args.market and args.compare:
        for name, positions in json.loads(Path(args.market).read_text("utf-8")).items():  # counted by the Price Engine
            if name in ("a", "b", "c"):
                data["comparison"][name]["market"] = positions
    if args.references:  # answers of the stored price base for this plan, one snapshot with its own dates
        references = json.loads(Path(args.references).read_text("utf-8"))
        if set(references) - {p["id"] for p in data["plan"]}:
            raise PartsBondError("Ринкові орієнтири не відповідають цьому плану")
        for position in data["plan"]:
            position["reference"] = references.get(position["id"])
    service.save(args.root, data)
    return dict(stats=data["stats"], agreement=data["agreement"], comparison=data.get("comparison"))


def add_image(args):
    raw = Path(args.file).read_bytes()
    original = media.inspect(raw)
    shown = media.trimmed(raw)
    info = media.inspect(shown)
    folder = Path(args.root) / "media"
    write_atomic(folder / (original["sha256"] + ".original"), raw)
    write_atomic(folder / (info["sha256"] + ".webp"), shown)
    index = json.loads(text(folder / "vehicle.json") or "{}")
    index[args.vin] = dict(kind="provider_render", source="partsbond", url=args.url, original=original, shown=info, licence="not_confirmed", received=args.received)
    write_atomic(folder / "vehicle.json", json.dumps(index, ensure_ascii=False, indent=1).encode())
    return index[args.vin]


def fetch(args):
    """requests file: [["part", {...}], ...]"""
    from app.partsbond.transport import Client

    store = Store(args.root)
    requests = [(m, p) for m, p in json.loads(Path(args.requests).read_text("utf-8"))]
    plan = estimate(store, requests)
    if not args.confirm_spend:
        return plan
    return run_batch(store, Client(), requests, max_calls=args.max_calls, max_credits=args.max_credits,
                     progress=lambda done, total, spent: print(f"{done}/{total}, кредитів за тарифом: {spent}", file=sys.stderr))


def reconcile(args):
    """The provider's balance against the ledger since the previous reconciliation."""
    store, expected = Store(args.root), 0
    for event in store.ledger():
        expected = 0 if event["event"] == "reconciled" else expected + (event["credits_by_tariff"] if event["event"] == "saved" else 0)
    charged = args.before - args.after
    result = dict(expected_by_tariff=expected, charged=charged, matches=expected == charged)
    store.journal(event="reconciled", **result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="app.partsbond")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, run):
        sub = commands.add_parser(name)
        sub.add_argument("root", help="приватний каталог поза репозиторієм")
        sub.set_defaults(run=run)
        return sub

    sub = command("import", lambda a: archive.import_package(Store(a.root), archive.read_package(a.package, a.sha256)))
    sub.add_argument("package")
    sub.add_argument("--sha256")
    sub = command("image", add_image)
    sub.add_argument("vin")
    sub.add_argument("file")
    sub.add_argument("--url", default="")
    sub.add_argument("--received", default="")
    sub = command("build", build)
    sub.add_argument("vin")
    for option in ("--evidence", "--compare", "--market", "--references"):
        sub.add_argument(option)
    sub = command("fetch", fetch)
    sub.add_argument("requests")
    sub.add_argument("--max-calls", type=int, default=0)
    sub.add_argument("--max-credits", type=int, default=0)
    sub.add_argument("--confirm-spend", action="store_true")
    sub = command("reconcile", reconcile)
    sub.add_argument("before", type=int)
    sub.add_argument("after", type=int)
    args = parser.parse_args(argv)
    if any((p / ".git").exists() for p in (Path(args.root).resolve(), *Path(args.root).resolve().parents)):
        raise PartsBondError("Приватний каталог не може бути всередині репозиторію")
    print(json.dumps(args.run(args), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    try:
        main()
    except PartsBondError as error:
        sys.exit(str(error))
