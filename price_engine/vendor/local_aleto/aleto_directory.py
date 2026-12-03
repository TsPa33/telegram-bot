"""Read Aleto catalogue identities from approved public sitemap and make pages."""
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree import ElementTree
from io import BytesIO
import re

NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
PERIOD = re.compile(r'\b((?:19|20)\d{2})\s*[-–—]\s*((?:19|20)\d{2})?\s*$')
MAKE_PATH = re.compile(r'/(?:ua/)?mark/([a-z0-9-]+)/?')
MODEL_PATH = re.compile(r'/(?:ua/)?mark/([a-z0-9-]+)/([a-z0-9-]+)/?')
CATALOGUE = re.compile(r'/(?:ua/)?car/([a-z0-9-]+)/?')


def sitemap_links(raw):
    if re.search(rb'<!\s*(?:DOCTYPE|ENTITY)\b', raw, flags=re.I):
        raise ValueError('Некоректний XML sitemap')
    nodes=ElementTree.iterparse(BytesIO(raw),events=('start','end'))
    _,root=next(nodes)
    if root.tag!=NS+'urlset':
        raise ValueError('Непідтримуваний sitemap')
    for event,node in nodes:
        if event=='end' and node.tag==NS+'url':
            url=node.findtext(NS+'loc')
            root.clear()
            if url:
                yield url.strip()


class MakeLinks(HTMLParser):
    def __init__(self, base, validate):
        super().__init__()
        self.base=base
        self.validate=validate
        self.stack=[]
        self.anchor=None
        self.results=[]
        self.heading=None
        self.headings=[]

    def handle_starttag(self, tag, attrs):
        if tag=='h1':
            self.heading=[]
        if tag=='li':
            self.stack.append(None)
        elif tag=='a':
            self.anchor=None
            try:
                link=self.validate(dict(attrs).get('href',''),self.base)
            except ValueError:
                return
            path=urlsplit(link).path
            if MODEL_PATH.fullmatch(path) or CATALOGUE.fullmatch(path):
                self.anchor=(link,[])

    def handle_data(self,data):
        if self.anchor:
            self.anchor[1].append(data)
        if self.heading is not None:
            self.heading.append(data)

    def handle_endtag(self,tag):
        if tag=='h1' and self.heading is not None:
            self.headings.append(' '.join(''.join(self.heading).split()))
            self.heading=None
        if tag=='li' and self.stack:
            self.stack.pop()
        if tag!='a' or not self.anchor:
            return
        url,chunks=self.anchor
        self.anchor=None
        label=' '.join(''.join(chunks).split())
        if not label:
            return
        path=urlsplit(url).path
        if match:=MODEL_PATH.fullmatch(path):
            base=MAKE_PATH.fullmatch(urlsplit(self.base).path)
            if self.stack and base and base[1]==match[1]:
                self.stack[-1]=label
        else:
            parent=next((v for v in reversed(self.stack) if v),None)
            self.results.append((url,label,parent))


def entries_for(make_slug, page, html, validate):
    parser=MakeLinks(page,validate)
    parser.feed(html)
    parser.close()
    make=make_slug.replace('-',' ').title()
    for heading in parser.headings:
        label=re.sub(r'^(?:Розбирання|Розбірка|Разборка)\s+', '',heading,flags=re.I)
        key=re.sub(r'[^a-z0-9]+','-',label.casefold()).strip('-')
        if key==make_slug:
            make=label
            break
    for url,label,parent in parser.results:
        slug=CATALOGUE.fullmatch(urlsplit(url).path)[1]
        if not slug.startswith(make_slug+'-'):
            continue
        period=PERIOD.search(label)
        title=label[:period.start()].strip() if period else label
        model=parent or title
        generation=title[len(model):].strip(' -') if title.casefold().startswith(model.casefold()) else title
        yield dict(url=url.rstrip('/')+'/',manufacturer=make,
                   model=model,generation=generation,
                   first_year=int(period[1]) if period else None,
                   last_year=int(period[2]) if period and period[2] else None)


def discover(source, maps, max_bytes, validate, decode, notify):
    makes={}
    roots={}
    from batch_store import catalogue_key
    for sitemap in maps:
        for raw in sitemap_links(source.read(sitemap,max_bytes,('application/xml','text/xml'))):
            try:
                url=validate(raw)
            except ValueError:
                continue
            parsed=urlsplit(url)
            if parsed.query:
                continue
            if match:=MAKE_PATH.fullmatch(parsed.path):
                makes[match[1]]=url
            elif CATALOGUE.fullmatch(parsed.path):
                roots[catalogue_key(url)]=url.rstrip('/')+'/'
    if not makes:
        raise ValueError('У sitemap немає посилань на марки')
    found={}
    for index,(slug,url) in enumerate(sorted(makes.items()),1):
        notify(f'Довідник Aleto · {slug} · {index}/{len(makes)}')
        # A denial aborts the refresh. Preserve the last complete directory.
        text,_=decode(source.read(url,2*1024*1024,('text/html',)))
        for row in entries_for(slug,url,text,validate):
            key=catalogue_key(row['url'])
            previous=found.get(key)
            if previous is None or (row['generation'] and not previous['generation']):
                found[key]=row
    # Include catalogue roots absent from make-page menus. Retain a source
    # label if there is no reliable decomposition into model and generation.
    for key,url in roots.items():
        if key in found:
            continue
        slug=key.split('/')[-1]
        make=next((name for name in sorted(makes,key=len,reverse=True) if slug.startswith(name+'-')),None)
        if make:
            known=next((item['manufacturer'] for item in found.values()
                        if re.sub(r'[^a-z0-9]+','-',item['manufacturer'].casefold()).strip('-')==make),None)
            year_suffix=re.search(r'-((?:19|20)\d{2})(?:-((?:19|20)\d{2}))?(-?)$',slug)
            model_slug=slug[len(make)+1:year_suffix.start()] if year_suffix else slug[len(make)+1:]
            found[key]=dict(url=url,manufacturer=known or make.replace('-',' ').title(),
                            model=model_slug.replace('-',' ').upper(),generation='',
                            first_year=int(year_suffix[1]) if year_suffix else None,
                            last_year=int(year_suffix[2] or year_suffix[1]) if year_suffix and not year_suffix[3] else None)
    return list(found.values())
