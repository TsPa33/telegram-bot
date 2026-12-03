"""One request -> one result: local data first, a few permitted pages of the source only when local data is short."""
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta

from price_engine import VERSION, contract, matching, pricing
from price_engine.parser_adapter import ExternalError

ENGINE = "carpot.price-engine." + VERSION


@dataclass(frozen=True)
class Policy:
    min_sample: int = 3           # fewer accepted offers = limited sample
    fresh_days: int = 14          # an observation counts as current
    max_age_days: int = 90        # older ones are never used
    result_ttl_hours: int = 72    # an answer is reused without a new search
    max_pages: int = 3            # external pages per job
    external_enabled: bool = False


def without_locale(url):
    return url.replace("/ua/", "/").rstrip("/")


class PriceEngine:
    def __init__(self, data, store, parser=None, policy=Policy(), clock=pricing.utcnow):
        self.data, self.store, self.parser, self.policy, self.clock = data, store, parser, policy, clock
        self._parsed = {}

    def run(self, request: contract.PriceRequest, *, refresh=False, stop=None):
        stop, now, policy = stop or threading.Event(), self.clock(), self.policy
        key = contract.fingerprint(request)
        version = f"{ENGINE}|{policy}"  # settings change the answer, so they belong to the cache identity
        if not refresh:
            cached = self.store.result(key, version, now - timedelta(hours=policy.result_ttl_hours))
            if cached:
                cached["search"]["cached"] = True
                return contract.PriceResult.model_validate(cached).model_dump(mode="json")
        catalogues = self.data.catalogues(request.manufacturer, request.model, request.year)
        offers = self.data.offers(request.manufacturer)
        view = self._view(request, offers, catalogues, now)
        search = dict(local_offers=len(view["offers"]), external="not_needed", external_pages=0, external_error="", cached=False)
        if refresh or self._current(view, now) < policy.min_sample:
            view = self._external(request, offers, catalogues, view, search, refresh, stop, now)
        if stop.is_set():
            raise InterruptedError("cancelled")
        result = self._result(request, key, view, search, self.clock())
        if search["external"] in ("not_needed", "used", "disabled"):  # a failed search must not freeze a poor answer for days
            self.store.save_result(key, version, request.model_dump(mode="json"), result, now)
        return result

    def _view(self, request, offers, catalogues, now):
        """Offers worth classifying: the requested model's catalogues, the same OEM anywhere, pages this worker read."""
        self.store.add_offers(offers, now - timedelta(days=self.policy.max_age_days))
        codes = {c for c in map(matching.oem_code, request.oem) if c}
        chosen, parsed, linked = [], {}, set()
        for article, offer in sorted(offers.by_article.items()):
            link = not offers.catalogues[article].isdisjoint(catalogues)
            if not (link or offer["origin"] == "live" or codes and matching.oem_code(offer["oem"]) in codes):
                continue
            paths = tuple(sorted(offers.paths[article]))
            memory = (offer["title"], offer["oem"], paths, request.manufacturer, request.model)
            if memory not in self._parsed:
                if len(self._parsed) > 60000:
                    self._parsed.clear()
                self._parsed[memory] = matching.parse(dict(offer, paths=paths), request.manufacturer, request.model)
            parsed[article] = self._parsed[memory]
            chosen.append(offer)
            if link:
                linked.add(article)
        accepted, rejected, found = matching.match(request, chosen, parsed, matching.exchange_rates(offers.by_article.values()), linked)
        return dict(offers=chosen, parsed=parsed, linked=linked, accepted=accepted, rejected=rejected, found=found, pages=offers.pages)

    def _current(self, view, now):
        return sum(pricing.age(a, now) <= timedelta(days=self.policy.fresh_days) for a in view["accepted"])

    def _known_pages(self, request, view, catalogues):
        """Category pages where this very function was seen before, the most specific first."""
        wanted, total, hits, variants = str(request.canonical_type_id), Counter(), Counter(), defaultdict(set)
        for article in view["linked"]:
            p = view["parsed"][article]
            for page in view["pages"][article]:
                total[page] += 1
                hits[page] += wanted in p["types"] or p["head"] == wanted
                variants[without_locale(page)].add(page)
        roots = {without_locale(u) for u in catalogues.values()}
        ranked = []
        for path, urls in variants.items():
            best = max(sorted(urls), key=lambda u: hits[u])
            if hits[best] and path not in roots and "/car/" in path and "page-" not in path and hits[best] / total[best] >= 0.3:
                ranked.append((-hits[best] / total[best], -hits[best], best))
        return [url for _, _, url in sorted(ranked)]

    def _external(self, request, offers, catalogues, view, search, refresh, stop, now):
        if not self.policy.external_enabled or self.parser is None:
            search["external"] = "disabled"
            return view
        plan = self.parser.oem_pages([c for c in dict.fromkeys(map(matching.oem_code, request.oem)) if c][:2])
        plan += self._known_pages(request, view, catalogues)[:2]
        discover = not any("/car/" in url for url in plan) and len(catalogues) == 1
        pages = 0
        try:
            while pages < self.policy.max_pages and (plan or discover):
                if plan:
                    made, _ = self.parser.read(plan.pop(0), stop, max_age=timedelta(hours=1) if refresh else None)
                else:
                    discover = False
                    made, url = self.parser.category_page(next(iter(catalogues.values())), request, stop)
                    plan += [url] if url else []
                pages += made
                if made:
                    view = self._view(request, offers, catalogues, now)
                    if not refresh and self._current(view, now) >= self.policy.min_sample:
                        break
            search["external"] = "used"
        except ExternalError as exc:
            search.update(external=exc.kind, external_error=exc.code)
        search["external_pages"] = pages
        return view

    def _result(self, request, key, view, search, now):
        policy = self.policy
        items, skipped, stale = pricing.choose(view["accepted"], now, min_sample=policy.min_sample, fresh_days=policy.fresh_days,
                                               max_age_days=policy.max_age_days)
        rejected = view["rejected"] + skipped
        return contract.PriceResult.model_validate(dict(
            engine=ENGINE, fingerprint=key, status="completed" if items else "no_results",
            market_reference=pricing.reference(items, view["found"], request.currency, now, min_sample=policy.min_sample, stale=stale),
            tiers={t: sum(a["tier"] == t for a in items) for t in matching.TIERS},
            variants=pricing.variants(items),
            rejections=[dict(reason=r, reason_uk=matching.REASONS[r], count=n) for r, n in sorted(rejected.items(), key=lambda x: (-x[1], x[0])) if n],
            search=search,
            evidence=[dict(source=a["offer"]["source"], article=a["offer"]["article"], url=a["offer"]["url"], title=a["offer"]["title"],
                           oem=a["offer"]["oem"], condition=a["offer"]["condition"], amount=pricing.money(a["amount"]),
                           observed_at=a["offer"]["observed_at"], tier=a["tier"], origin=a["offer"]["origin"], flags=a["flags"])
                      for a in items][:200])).model_dump(mode="json")
