#!/usr/bin/env python3
"""CP-01.9: one-time, owner-approved fetch of Aleto product cards for the unresolved OEMs (one card per OEM).

Rules: only /ua/detail/ pages (allowed by robots.txt); one request every DELAY seconds (default 3.0) plus jitter; sequential;
permanent cache (cards/<article>.html.gz) - a cached card is never fetched again; dedup by URL; progress.json after every
request; errors.jsonl; resumable (restart = continue); STOP on any sign of blocking: HTTP 403/429, 3 consecutive 5xx/network
errors, or a challenge page (captcha / cloudflare / "access denied"). Nothing else is touched. Python 3.9 stdlib only.
usage: aleto_cards_fetch.py targets.tsv OUTDIR [--limit N]
"""
import gzip, json, os, random, sys, time, urllib.error, urllib.request

DELAY = float(os.environ.get("DELAY", "3.0"))
UA = "Mozilla/5.0 (compatible; CarPotCatalogueCheck/1.0)"
CHALLENGE = (b"captcha", b"cf-chl", b"challenge-platform", b"access denied", b"just a moment")


def main():
    targets, out = sys.argv[1], sys.argv[2]
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    cards = os.path.join(out, "cards")
    os.makedirs(cards, exist_ok=True)
    rows = [l.rstrip("\n").split("\t") for l in open(targets, encoding="utf-8") if l.strip()]
    seen_url, todo = set(), []
    for key, art, url in rows:
        if url in seen_url or not url.startswith("https://aleto.ua/") or "/detail/" not in url:
            continue
        seen_url.add(url)
        todo.append((key, art, url))
    if limit:
        todo = todo[:limit]
    errlog = open(os.path.join(out, "errors.jsonl"), "a", encoding="utf-8")
    log = open(os.path.join(out, "fetch_log.jsonl"), "a", encoding="utf-8")
    done = sum(1 for _, a, _ in todo if os.path.exists(os.path.join(cards, f"{a}.html.gz")))
    fails, fetched, t0, stop = 0, 0, time.time(), None
    for key, art, url in todo:
        path = os.path.join(cards, f"{art}.html.gz")
        if os.path.exists(path):
            continue
        rec = dict(key=key, article=art, url=url, at=time.strftime("%Y-%m-%dT%H:%M:%S"))
        t = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "uk"})
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
                rec.update(status=r.status, bytes=len(body))
            if any(m in body[:20000].lower() for m in CHALLENGE) and b"detail" not in body[:5000].lower():
                stop = "challenge page"
                rec["status"] = "challenge"
            else:
                tmp = path + ".part"
                with gzip.open(tmp, "wb") as f:
                    f.write(body)
                os.replace(tmp, path)
                fetched += 1
                done += 1
                fails = 0
        except urllib.error.HTTPError as e:
            rec.update(status=e.code, error=str(e))
            if e.code in (403, 429):
                stop = f"HTTP {e.code}"
            elif e.code == 404:
                with gzip.open(path, "wb") as f:      # cached as "no card": never asked again
                    f.write(b"")
                done += 1
            else:
                fails += 1
        except Exception as e:                      # network
            rec.update(status=None, error=repr(e))
            fails += 1
        rec["seconds"] = round(time.time() - t, 3)
        log.write(json.dumps(rec, ensure_ascii=False) + "\n"); log.flush()
        if rec.get("error") or rec.get("status") not in (200,):
            errlog.write(json.dumps(rec, ensure_ascii=False) + "\n"); errlog.flush()
        if fails >= 3:
            stop = "3 consecutive errors"
        prog = dict(total=len(todo), done=done, fetched_this_run=fetched, last=rec, elapsed_s=round(time.time() - t0),
                    stopped=stop, delay=DELAY)
        with open(os.path.join(out, "progress.json.tmp"), "w") as f:
            json.dump(prog, f)
        os.replace(os.path.join(out, "progress.json.tmp"), os.path.join(out, "progress.json"))
        if stop:
            print("STOP:", stop, flush=True)
            return 2
        time.sleep(DELAY + random.uniform(0, 0.5))
    print("done", done, "of", len(todo), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
