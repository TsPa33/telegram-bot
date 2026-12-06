#!/bin/bash
# CarPot Data Studio: move working data from /opt/carpot to the data disk /srv/carpot. Runs as carpot-deploy, after
# the admin block created /srv/carpot. Idempotent; stops if anything does not match.
#  - Aleto databases (the parser's and the release supplement): SQLite online backup -> integrity_check, foreign_key_check, row counts and the same data checksum
#    of every table as the original. The original stays as /opt/carpot/data.pre-srv-DATE (never deleted).
#  - Price caches -> /srv/carpot/cache/{price-worker,point-search}; the archive of originals -> /srv/carpot/archive
#    (copied, SHA-256 checked, originals kept until the owner removes them).
#  - /opt/carpot/data becomes a link to /srv/carpot/data; configs point at /srv directly.
set -euo pipefail
test "$(id -un)" = carpot-deploy
findmnt -no TARGET /srv | grep -qx /srv
test -w /srv/carpot/data -a -w /srv/carpot/cache -a -w /srv/carpot/archive
for unit in carpot-aleto-queue carpot-price-worker carpot-data-studio-agent; do
  if systemctl is-active --quiet "$unit"; then echo "$unit is running, stop it first"; exit 1; fi
done
PY=/opt/carpot/venv/bin/python
SRC=/opt/carpot/data
if [ -L "$SRC" ]; then echo "already moved: $SRC -> $(readlink "$SRC")"; exit 0; fi
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p /srv/carpot/data/aleto /srv/carpot/cache/price-worker /srv/carpot/cache/point-search /srv/carpot/logs/migration
for DB in "$SRC"/aleto/*.sqlite3; do
NAME=$(basename "$DB" .sqlite3)
$PY - "$DB" "/srv/carpot/data/aleto/$NAME.sqlite3" > "/srv/carpot/logs/migration/$NAME-$STAMP.json" <<'PYEOF'
import hashlib, json, os, sqlite3, sys
src, dst = sys.argv[1:3]
if os.path.exists(dst):
    sys.exit(f"{dst} exists: not overwritten")
a = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
b = sqlite3.connect(dst + ".part")
a.backup(b, pages=4096)
b.close()
def digest(con):
    out = {}
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        h, n = hashlib.sha256(), 0
        for row in con.execute(f'SELECT * FROM "{t}" ORDER BY rowid'):
            h.update(repr(row).encode()); n += 1
        out[t] = [n, h.hexdigest()]
    return out
c = sqlite3.connect(f"file:{dst}.part?mode=ro", uri=True)
check = dict(integrity=c.execute("PRAGMA integrity_check").fetchone()[0], foreign_keys=len(c.execute("PRAGMA foreign_key_check").fetchall()))
before, after = digest(a), digest(c)
c.close(); a.close()
if check != dict(integrity="ok", foreign_keys=0) or before != after:
    os.remove(dst + ".part")
    sys.exit(f"verification failed: {check}")
os.rename(dst + ".part", dst)
print(json.dumps(dict(source=src, target=dst, **check, tables={t: v[0] for t, v in after.items()}, same_data=True)))
PYEOF
done
cp -a "$SRC/price-worker/." /srv/carpot/cache/price-worker/
for kind in local external; do
  if [ -d "$SRC/point-search-$kind" ]; then mkdir -p /srv/carpot/cache/point-search/$kind; cp -a "$SRC/point-search-$kind/." /srv/carpot/cache/point-search/$kind/; fi
done
( cd /opt/carpot/archive && find . -type f -print0 | sort -z | xargs -0 sha256sum ) > /srv/carpot/logs/migration/archive-$STAMP.sha256
cp -a /opt/carpot/archive/. /srv/carpot/archive/
( cd /srv/carpot/archive && sha256sum -c --quiet /srv/carpot/logs/migration/archive-$STAMP.sha256 )
mv "$SRC" "/opt/carpot/data.pre-srv-$STAMP"
ln -s /srv/carpot/data "$SRC"
$PY - <<'PYEOF'
import json, pathlib
p = pathlib.Path("/opt/carpot/etc/price-worker.json")
c = json.loads(p.read_text())
c["data_dir"] = "/srv/carpot/cache/price-worker"
c["databases"] = sorted(str(x) for x in pathlib.Path("/srv/carpot/data/aleto").glob("*.sqlite3"))
p.write_text(json.dumps(c, ensure_ascii=False, indent=1))
PYEOF
echo "MIGRATED $STAMP"; cat /srv/carpot/logs/migration/*-$STAMP.json
