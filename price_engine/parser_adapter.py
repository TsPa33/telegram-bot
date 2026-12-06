"""Headless adapter to the existing Aleto parser of Catalogue Studio.

The desktop program has no command line and its Collector.start() always walks a whole model catalogue. The layers
below it need no GUI: SourceClient (robots.txt, 3 s between requests, the source's own pages only) and extract_page.
This adapter calls exactly those, unchanged, for the few pages that can hold one requested part. It never uses the
site search, which robots.txt forbids, and never opens the Studio database for writing.
"""
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from app.services.canonical_rules import surface
from app.services.live_market_reference import _name_tokens, _navigation

VENDOR = Path(__file__).resolve().parent / "vendor" / "local_aleto"
if str(VENDOR) not in sys.path:
    sys.path.append(str(VENDOR))
import collector  # noqa: E402  (unchanged Catalogue Studio module)

SOURCE = "aleto"
HOST = "https://aleto.ua"


def slug(url):
    """Catalogue name shared by the RU and UA address of one model page."""
    pieces = [p for p in urlsplit(url).path.split("/") if p and p != "ua"]
    return pieces[1].lower() if len(pieces) > 1 and pieces[0] == "car" else ""


def catalogue_years(name):
    """(first, last) from a catalogue slug such as volvo-xc60-2018-2023 or volvo-xc90-16-."""
    found = collector.PRODUCTION_YEARS.search(name)
    if found:
        first = int(found[1])
        return first, int(found[2]) if found[2] else None if found[3] else first
    found = collector.SHORT_YEARS.search(name)
    if found:
        return 2000 + int(found[1]), 2000 + int(found[2]) if found[2] else None
    return None, None


def from_record(record, origin):
    """Parser row -> offer of the Price Engine."""
    def number(value):
        amount = Decimal(str(value)) if value not in (None, "") else Decimal(0)
        return amount if amount > 0 else None
    return dict(source=SOURCE, article=record["source_article"], title=record["part_name"], oem=(record.get("oem") or "").strip(),
                condition=record.get("condition") or "", uah=number(record.get("price_uah")), usd=number(record.get("price_usd")),
                url=record.get("source_url") or "", observed_at=record["observed_at"], origin=origin)


class ExternalError(Exception):
    def __init__(self, code, kind="unavailable"):
        self.code, self.kind = code, kind
        super().__init__(code)


class LiveParser:
    """One client per worker process, so the pause between requests holds across jobs."""

    def __init__(self, store, data_dir, *, daily_pages=60, page_ttl_hours=24, block_hours=12, client=None):
        # The parser keeps temporary response files in DATA_DIR; point it away from the Studio profile.
        collector.DATA_DIR = Path(data_dir) / "parser-temp"
        self.store, self.daily_pages = store, daily_pages
        self.page_ttl, self.block = timedelta(hours=page_ttl_hours), timedelta(hours=block_hours)
        self.client, self.client_since = client or collector.SourceClient(), datetime.now(timezone.utc)

    def fetch(self, url, stop, *, max_age=None):
        """HTML of one permitted page, "" when the source has no such page, None when it was read recently."""
        now = datetime.now(timezone.utc)
        if self.store.page_is_recent(url, now - (self.page_ttl if max_age is None else max_age)):
            return None
        if self.store.blocked_until() > now:
            raise ExternalError("source_blocked")
        if self.store.pages_since(now - timedelta(days=1)) >= self.daily_pages:
            raise ExternalError("daily_budget", "budget_exhausted")
        if now - self.client_since > timedelta(hours=12):
            self.client.policies.clear()  # read robots.txt again
            self.client_since = now
        self.client.stop = stop
        try:
            html, _ = collector.decode_html_page(self.client.read(url, collector.MAX_BYTES_PAGE, ("text/html",)))
            return html
        except (collector.SourceError, ValueError) as exc:
            text = str(exc)
            missing = text.startswith("SOURCE_HTTP_404")
            self.store.save_page(url, now, "missing" if missing else "failed")
            if missing:
                return ""
            if collector.source_blocked(exc):
                self.store.set_blocked(now + self.block)
                raise ExternalError("source_blocked") from None
            code = re.match(r"[A-Z]+(?:_[A-Z0-9]+)+", text)
            raise ExternalError(code[0].lower() if code else "source_unavailable") from None

    def read(self, url, stop, *, max_age=None):
        """Read one page and keep its offers in the worker's own database. Returns (requests made, html)."""
        html = self.fetch(url, stop, max_age=max_age)
        if html is None:
            return 0, ""
        if html:
            try:
                records = collector.extract_page(html, url)[0]
            except collector.SourceError:
                records = []  # a page without cards or navigation answers "nothing here"
            self.store.save_offers(url, slug(url), [(from_record(r, "live"), r["category"], r["subcategory"]) for r in records])
            self.store.save_page(url, datetime.now(timezone.utc), "done")
        return 1, html

    @staticmethod
    def oem_pages(codes):
        return [f"{HOST}/ua/n/{code.lower()}/" for code in codes if re.fullmatch(r"[A-Za-z0-9-]{4,40}", code)]

    def category_page(self, root, request, stop):
        """Best category link of the model page for a part whose page is not known yet. Returns (requests, url)."""
        made, html = self.read(root, stop, max_age=timedelta(0))
        path = urlsplit(root).path
        context = dict(manufacturer=request.manufacturer, model=request.model)
        wanted, side = _name_tokens(request.name, context), request.placement.side
        scored = []
        for link, label in (_navigation(html, path) if html else {}).items():
            actual = _name_tokens(label, context)
            if slug(HOST + link) != slug(root) or link == path or not wanted & actual or not (wanted <= actual or actual <= wanted):
                continue
            if side != "unknown" and surface(dict(title=label))["side"] not in ("unknown", side):
                continue
            scored.append((len(wanted & actual), -len(actual ^ wanted), link))
        scored.sort(reverse=True)
        if scored and (len(scored) == 1 or scored[0][:2] > scored[1][:2]):
            return made, HOST + scored[0][2]
        return made, None
