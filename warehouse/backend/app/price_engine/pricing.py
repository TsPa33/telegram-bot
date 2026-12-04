"""Statistics of accepted offers. A reference for a person, never a selling price."""
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

from app.price_engine.matching import TIERS

CENT = Decimal("0.01")


def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def mean(values):
    return money(sum(values) / len(values))


def utcnow():
    return datetime.now(timezone.utc)


def age(item, now):
    return now - datetime.fromisoformat(item["offer"]["observed_at"])


def choose(accepted, now, *, min_sample, fresh_days, max_age_days):
    """Most precise current offers first; a wider circle or older observations join only while the sample is small."""
    skipped = Counter()
    current = [a for a in accepted if age(a, now) <= timedelta(days=fresh_days)]
    older = [a for a in accepted if timedelta(days=fresh_days) < age(a, now) <= timedelta(days=max_age_days)]
    skipped["too_old"] = len(accepted) - len(current) - len(older)
    chosen, stale = [], False
    for group, reason in ((current, "lower_priority"), (older, "too_old")):
        for tier in TIERS:
            items = [a for a in group if a["tier"] == tier]
            if len(chosen) >= min_sample:
                skipped[reason] += len(items)
            elif items:
                chosen += items
                stale = stale or group is older
    return chosen, skipped, stale


def outliers(amounts):
    """Indexes of lone prices far from the rest. Two similar unusual prices are another variant, not a mistake."""
    if len(amounts) < 3:
        return set()
    middle = float(median(amounts))
    logs = [math.log(float(a) / middle) for a in amounts]
    spread = max(median(abs(v) for v in logs) * 1.4826, 0.05)
    limit = math.log(2.5) if len(amounts) < 5 else max(math.log(1.8), 3.5 * spread)
    alone = lambda i: all(abs(logs[i] - v) > math.log(1.25) for j, v in enumerate(logs) if j != i)
    return {i for i, v in enumerate(logs) if abs(v) > limit and alone(i)}


def variants(items):
    """Offers grouped by what makes them different goods: number, assembly, technology."""
    groups = defaultdict(list)
    for a in items:
        p = a["parsed"]
        groups[p["code"], p["assembly"], tuple(p["features"].get("technology", ()))].append(a["amount"])
    return [dict(oem=oem, assembly=assembly, technology=list(tech), count=len(v), average=mean(v), minimum=money(min(v)), maximum=money(max(v)))
            for (oem, assembly, tech), v in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))][:30]


def reference(items, found, currency, now, *, min_sample, stale):
    out = dict(currency=currency, found=found, accepted=len(items), limited_sample=len(items) < min_sample,
               searched_at=now.isoformat(timespec="seconds"), confidence="none", confidence_reasons=["no_offers"])
    if not items:
        return out
    amounts = [a["amount"] for a in items]
    strange = outliers(amounts)
    normal = [v for i, v in enumerate(amounts) if i not in strange]
    middle = median(amounts)
    days = sorted(a["offer"]["observed_at"] for a in items)
    averages = [g["average"] for g in variants(items)]
    reasons, score = [], 0
    if len(normal) >= 5:
        score += 2
    elif len(normal) >= min_sample:
        score += 1
    else:
        reasons.append("limited_sample")
    if sum(a["tier"] == "exact_oem" for a in items) * 2 >= len(items):
        score += 1
        reasons.append("exact_oem")
    if max(normal) <= min(normal) * Decimal("1.5"):
        score += 1
    else:
        reasons.append("wide_price_range")
    if max(averages) > min(averages) * Decimal("1.25"):
        score -= 1
        reasons.append("mixed_variants")
    if strange:
        reasons.append("outliers_present")
    if stale:
        score -= 1
        reasons.append("older_observations")
    if any("name_only" in a["flags"] for a in items):
        score -= 1
        reasons.append("type_by_name_only")
    if any(f in a["flags"] for a in items for f in ("year_not_given", "engine_code_unproven")):
        score -= 1
        reasons.append("compatibility_not_fully_checked")
    sources = len({a["offer"]["source"] for a in items})
    if sources < 2:
        reasons.append("single_source")
    level = "low" if len(items) < min_sample or score < 3 else "high" if sources > 1 and score >= 4 else "medium"
    out.update(
        minimum=money(min(amounts)), maximum=money(max(amounts)), average=mean(amounts), median=money(middle), recommended=mean(normal),
        recommended_basis="average_without_outliers" if strange else "average",
        outliers=[dict(amount=money(amounts[i]), direction="high" if amounts[i] > middle else "low") for i in sorted(strange, key=lambda i: amounts[i])],
        observed_from=days[0], observed_to=days[-1], confidence=level, confidence_reasons=reasons)
    return out
