"""Technical profile from records that are already known: no network, no database, no guessing.

  from_oracle    attributes of one modification (a saved Oracle answer) -> facts with ``vehicle_record`` evidence;
  derive         declarative inference rules -> facts that follow from others, never stronger than their weakest premise;
  build          record + documented facts + inference -> validated profile;
  question_plan  the shortest list of question groups that makes the remaining types determinable;
  answer         adds one answered group with its own evidence level.
"""
import copy
from functools import lru_cache
import json
import re

from app.services.constructive_engine import DATA, ProfileError, _paths, fact_evidence, master, validate
from app.services.master_parts_oracle_profile import oracle_profile
from app.services.master_parts_preview import evaluate


@lru_cache(maxsize=None)
def _data(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def get_fact(profile, path):
    value = profile
    for part in path.split("."):
        if isinstance(value, list):
            value = value[int(part) - 1] if int(part) <= len(value) else None
        else:
            value = value.get(part) if isinstance(value, dict) else None
    return value


def _set(profile, path, value):
    *parents, last = path.split(".")
    node = profile
    for part in parents:
        node = node[int(part) - 1] if isinstance(node, list) else node.setdefault(part, {})
    node[last] = value


def _spread(path, profile):
    """'axles.*.x' -> one path per axle; a path of an axle the vehicle does not have is dropped."""
    n = len(profile.get("axles") or [])
    paths = [path.replace("*", str(i)) for i in range(1, n + 1)] if "*" in path else [path]
    return [p for p in paths if not p.startswith("axles.") or int(p.split(".")[1]) <= n]


def from_oracle(answer, *, kind, car_id):
    """(profile, evidence, unresolved). Several different values of one attribute state nothing."""
    known = oracle_profile(answer, expected_kind=kind, expected_car_id=car_id)
    base = known["profile"]; profile, evidence = {}, {}
    unresolved = [dict(attribute=a, reason="several_values") for a in known["conflicts"]]

    def state(path, value, attribute):
        _set(profile, path, value)
        evidence[path] = dict(level="vehicle_record", source="Oracle: " + attribute, record=f"oracle:{kind}:{car_id}:{attribute}")
    if base.get("kind") == "passenger":
        profile["axles"] = [{}, {}]
    elif base.get("axles"):
        profile["axles"] = [{} for _ in base["axles"]]
    for path, attribute in (("kind", "PlatformType" if kind == "commercial" else "kind"), ("body", "PlatformType" if kind == "commercial" else "BodyType"), ("rear_closure", "PlatformType"), ("fuel", "FuelType"), ("counts.cylinders", "NumberOfCylinders")):
        if get_fact(base, path) is not None:
            state(path, get_fact(base, path), attribute)
    for i, axle in enumerate(base.get("axles") or [], 1):
        for k, v in axle.items():
            state(f"axles.{i}.{k}", v, "Suspension")
    for flag, medium in (("hydraulic_brakes", "hydraulic"), ("air_brakes", "air")):
        if base["flags"].get(flag):
            state("brake_medium", medium, "BrakeSystem")
    seen = {}
    for item in answer["items"]:
        seen.setdefault(item["attribute_type"], set()).add(str(item["display_value"]).strip().casefold())
    for name, rule in _data("profile_sources")["oracle"].items():
        values = sorted(seen.get(name, ()))
        if not values or rule.get("only_fuel", profile.get("fuel")) != profile.get("fuel") or rule.get("only_kind", profile.get("kind")) != profile.get("kind"):
            continue
        facts = {}
        if rule["type"] == "present":
            facts = rule["set"]
        elif len(values) == 1 and rule["type"] == "map":
            facts = rule["values"].get(values[0], {})
        elif len(values) == 1 and rule["type"] == "integer" and re.fullmatch(r"[1-9]\d?", values[0]):
            facts = {rule["fact"]: int(values[0])}
        elif len(values) == 1 and rule["type"] == "year_from" and re.match(r"\d\d\.\d{4}\b", values[0]):
            facts = {"year_from": int(values[0][3:7])}
        if not facts:
            unresolved.append(dict(attribute=name, reason="several_values" if len(values) > 1 else "value_proves_nothing", values=values))
        for path, value in facts.items():
            state(path, value, name)
    return profile, evidence, unresolved


def derive(profile, evidence):
    """Inference to a fixed point. The value of a stated fact is never changed; contradiction with a strict rule is an error."""
    m = master(); levels = m["facts"]["evidence_levels"]; ranked = sorted(levels, key=lambda k: levels[k]["rank"])
    profile, evidence, log, changed = copy.deepcopy(profile), dict(evidence), [], True
    while changed:
        changed = False
        for rule in _data("inference")["rules"]:
            value, atoms = evaluate(rule["when"], profile, m["conditions"])
            if value is not True:
                continue
            premises = sorted({a["fact"] for a in atoms} | {v["times"][0] for v in rule["set"].values() if isinstance(v, dict)})
            used = [fact_evidence(q, evidence) for p in premises for q in _spread(p, profile)]
            used = [e["level"] for e in used if e] + ([rule["level"]] if rule.get("level") else [])
            level = max(used, key=ranked.index) if used else "given"
            for target, spec in rule["set"].items():
                if isinstance(spec, dict):
                    count = get_fact(profile, spec["times"][0])
                    if count is None:
                        continue
                    spec = count * spec["times"][1]
                for path in _spread(target, profile):
                    old = get_fact(profile, path)
                    current = fact_evidence(path, evidence) if old is not None else None
                    if old is None or old == spec and current and ranked.index(level) < ranked.index(current["level"]):
                        _set(profile, path, spec); changed = True       # a new fact, or the same fact on a better premise
                        evidence[path] = dict(level=level, source=rule["reason"], record="inference:" + rule["id"], derived_from=premises, **({"url": rule["url"]} if rule.get("url") else {}))
                        log.append(dict(fact=path, value=spec, rule=rule["id"], derived_from=premises, level=level))
                    elif old != spec and rule.get("strict"):
                        raise ProfileError(f"{path}={old!r} contradicts {rule['id']}: {rule['reason']}")
    return profile, evidence, log


def build(answer_, *, kind, car_id, documented=None, documented_evidence=None):
    """Record + documented facts + inference. A document that disagrees with the record is an error, not an override."""
    profile, evidence, unresolved = from_oracle(answer_, kind=kind, car_id=car_id)
    for path, value in (documented or {}).items():
        old = get_fact(profile, path)
        if old is not None and old != value:
            raise ProfileError(f"{path}: the record says {old!r}, the document says {value!r}")
        if old is None:
            _set(profile, path, value); evidence[path] = fact_evidence(path, documented_evidence or {})
    profile, evidence, log = derive(profile, evidence)
    validate(profile, evidence)
    return dict(profile=profile, evidence=evidence, unresolved=unresolved, derived=log)


def fact_classes(profile, evidence):
    """Where every stated fact comes from."""
    levels = master()["facts"]["evidence_levels"]; out = dict(automatic=[], derived=[], documented=[], generation_only=[], unverified=[])
    for path, _ in _paths(profile):
        e = fact_evidence(path, evidence); record = str(e.get("record", ""))
        out["generation_only" if e["level"] == "generation_record" else "unverified" if not levels[e["level"]]["documented"]
            else "derived" if record.startswith("inference:") else "automatic" if record.startswith("oracle:") else "documented"].append(path)
    return out


def missing_facts(rule, profile):
    """Facts that still decide the type: a set; an empty set if no fact can prove presence; None if already determined."""
    c = master()["conditions"]
    need, why = evaluate(c[rule["requires"]], profile, c)
    if need is False or rule["role"] == "supply_form":
        return None
    there, why2 = evaluate(c[rule["present"]], profile, c) if rule["present"] else (False, [])
    if need and there:
        return None
    if there is False:
        return frozenset()
    return frozenset(a["fact"] for a in (why if need is None else []) + (why2 if there is None else []))


def question_plan(profile):
    """Greedy cover of undetermined types by question groups.

    A type is determinable when the asked groups contain every fact its conditions still miss. The answer may prove the part or
    rule it out; the plan does not promise inclusion. Types that no fact can prove are counted apart as design dependent.
    """
    m = master(); groups = _data("questions")["questions"]; open_, design = {}, 0
    for tid, rule in m["rules"].items():
        miss = missing_facts(rule, profile)
        if miss:
            open_[tid] = miss
        elif miss is not None:
            design += 1
    left, asked, plan, total = dict(open_), set(), [], 0
    sold = lambda ids: sum(m["types"][i]["commercially_significant"] for i in ids)
    while left:
        # First by what the question settles alone, then by how many open types it brings closer.
        options = [([i for i, f in left.items() if f <= asked | set(q["facts"])], sum(bool(f & set(q["facts"])) for f in left.values()), q) for q in groups if q["id"] not in [p["id"] for p in plan]]
        done, _, q = max((o for o in options if o[1]), key=lambda o: (len(o[0]) + sold(o[0]), o[1], o[2]["id"]))
        asked |= set(q["facts"]); total += len(done)
        plan.append(dict(id=q["id"], who=q["who"], text=q["text"], facts=sorted(f for f in q["facts"] if any(f in v for v in open_.values())), types_determinable=len(done), commercial=sold(done), cumulative=total))
        for i in done:
            del left[i]
    return dict(questions=plan, determinable=len(open_), design_dependent=design)


def answer(profile, evidence, question_id, values, *, level="owner_statement", source="відповідь приймальника", record=None):
    """Adds the answer to one group. Facts outside the group and changes of equally or better proven facts are refused."""
    group = next((q for q in _data("questions")["questions"] if q["id"] == question_id), None)
    profile, evidence = copy.deepcopy(profile), dict(evidence); levels = master()["facts"]["evidence_levels"]
    allowed = {p for f in (group or {"facts": []})["facts"] for p in _spread(f, profile)}
    if group is None or set(values) - allowed:
        raise ProfileError("the answer contains facts outside the question")
    for path, value in values.items():
        old = get_fact(profile, path)
        if old is not None:
            if old != value and levels[fact_evidence(path, evidence)["level"]]["rank"] <= levels[level]["rank"]:
                raise ProfileError(f"{path}: the answer contradicts stronger evidence")
            if old == value and levels[fact_evidence(path, evidence)["level"]]["rank"] <= levels[level]["rank"]:
                continue
        _set(profile, path, value); evidence[path] = dict(level=level, source=source, record=record or "answer:" + question_id)
    profile, evidence, _ = derive(profile, evidence)
    validate(profile, evidence)
    return profile, evidence
