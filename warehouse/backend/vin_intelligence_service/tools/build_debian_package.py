"""Build the private Debian transfer archive CarPot_VIN_INTELLIGENCE_DEBIAN.zip.

Code and scripts are taken from a git commit (exact blobs, LF line endings), never from
uncommitted files. Data files are added from local paths and checksummed. The archive
is a private artefact: never commit or upload it to the public repository.

    python build_debian_package.py --commit HEAD --wheels DIR --vpic FILE --tas FILE --targa FILE \
        --out D:/CarPot/CarPot_VIN_INTELLIGENCE_DEBIAN.zip [--private-vins vins.txt]
"""
import argparse
import hashlib
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT_NAME = "CarPot_VIN_INTELLIGENCE_DEBIAN"
CODE = [  # (path in repo, path in package)
    ("warehouse/backend/app/__init__.py", "app/app/__init__.py"),
    ("warehouse/backend/app/services/vin_resolution_policy.py", "app/app/services/vin_resolution_policy.py"),
    ("warehouse/backend/app/services/vin_normalize.py", "app/app/services/vin_normalize.py"),
    ("warehouse/backend/vin_intelligence_service/app.py", "app/vin_intelligence_service/app.py"),
]
CODE_DIRS = [("warehouse/backend/app/services/vin_intelligence/", "app/app/services/vin_intelligence/")]
SCRIPTS_DIR = "warehouse/deploy/vin-intelligence/"
DOCS = {"README.uk.md", "ROLLBACK.uk.md", "NETWORK.uk.md"}
SECRET = re.compile(r"(PASSWORD|TOKEN|SECRET|API_KEY)\s*=\s*['\"]?[A-Za-z0-9_\-]{20,}")


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def blobs(repo, commit):
    files = git("ls-tree", "-r", "--name-only", commit, cwd=repo).decode().splitlines()
    out = {}
    for src, dst in CODE:
        out[dst] = git("cat-file", "blob", f"{commit}:{src}", cwd=repo)
    for src_dir, dst_dir in CODE_DIRS:
        for f in files:
            if f.startswith(src_dir) and "__pycache__" not in f:
                out[dst_dir + f[len(src_dir):]] = git("cat-file", "blob", f"{commit}:{f}", cwd=repo)
    for f in files:
        if f.startswith(SCRIPTS_DIR):
            name = f[len(SCRIPTS_DIR):]
            if name == ".gitattributes":
                continue
            dst = name if name in DOCS else "scripts/" + name
            out[dst] = git("cat-file", "blob", f"{commit}:{f}", cwd=repo)
    return out


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(a):
    repo = Path(a.repo).resolve()
    commit = git("rev-parse", a.commit, cwd=repo).decode().strip()
    members = blobs(repo, commit)
    members["VERSION"] = f"{commit[:12]}\n".encode()
    private = set()
    if a.private_vins:
        private = {v.strip() for v in Path(a.private_vins).read_text(encoding="utf-8").split() if len(v.strip()) == 17}
    allowed_controls = {"XLRTE47MS0E774889", "YV4A22PK2G1092943", "YV4L12RK6N1970668", "1FTFW1ET5DFC10312"}
    for name, data in members.items():
        text = data.decode("utf-8", "ignore")
        if data.startswith(b"#!") and b"\r\n" in data:
            sys.exit(f"CRLF in script {name}")
        leaked = {v for v in private - allowed_controls if v in text}
        if leaked:
            sys.exit(f"private VIN in {name}")
        if SECRET.search(text):
            sys.exit(f"possible secret in {name}")
    data_files = {"data/" + Path(p).name: Path(p) for p in (a.vpic, a.tas, a.targa)}
    wheel_files = {"wheels/" + p.name: p for p in sorted(Path(a.wheels).glob("*.whl"))}
    sums = {name: hashlib.sha256(data).hexdigest() for name, data in members.items()}
    for name, path in {**data_files, **wheel_files}.items():
        sums[name] = sha256_file(path)
        print(f"sha256 {name}", flush=True)
    sums_text = "".join(f"{h}  {n}\n" for n, h in sorted(sums.items())).encode()
    out = Path(a.out)
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as z:
        for name, data in sorted(members.items()):
            z.writestr(f"{ROOT_NAME}/{name}", data)
        z.writestr(f"{ROOT_NAME}/SHA256SUMS", sums_text)
        for name, path in sorted({**wheel_files, **data_files}.items()):
            stored = path.suffix in (".whl", ".backup")      # already compressed
            z.write(path, f"{ROOT_NAME}/{name}", compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
            print(f"added {name}", flush=True)
    with zipfile.ZipFile(tmp) as z:
        bad = z.testzip()
        if bad:
            sys.exit(f"corrupt member {bad}")
    tmp.replace(out)
    print(f"archive {out} {out.stat().st_size} bytes sha256 {sha256_file(out)} commit {commit}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--repo", default=str(Path(__file__).resolve().parents[3]))
    p.add_argument("--commit", default="HEAD")
    p.add_argument("--wheels", required=True)
    p.add_argument("--vpic", required=True)
    p.add_argument("--tas", required=True)
    p.add_argument("--targa", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--private-vins")
    main(p.parse_args())
