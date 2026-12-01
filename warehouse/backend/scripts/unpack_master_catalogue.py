"""Extract the two original CarPot handoff ZIPs into a new private directory."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

PARTS = (
    "CarPot_Codex_046_048_Part_01.zip",
    "CarPot_Codex_046_048_Part_02.zip",
)
MANIFEST = "SHA256_MANIFEST.json"
EXPECTED_SHA = "408e57444f8f97b11b1c91d739b87532b7ac938ca61fbad205c2b79dd9addf25"
MAX_BYTES = 256 * 1024 * 1024


def unpack(source, output):
    output.mkdir(exist_ok=False)
    seen = {}
    total = 0
    for part in PARTS:
        with ZipFile(source / part) as archive:
            raw_manifest = archive.read(MANIFEST)
            if hashlib.sha256(raw_manifest).hexdigest() != EXPECTED_SHA:
                raise ValueError("Unexpected CarPot release manifest")
            entries = {row["path"]: row for row in json.loads(raw_manifest)["files"]}
            allowed = set(entries) | {MANIFEST, "README_CODEX.md"}
            for member in archive.infolist():
                name = member.filename
                path = PurePosixPath(name)
                if (name not in allowed or path.is_absolute() or ".." in path.parts
                        or "\\" in name or ":" in name or member.is_dir()):
                    raise ValueError(f"Unexpected archive entry: {name}")
                total += member.file_size
                expected = entries.get(name)
                if total > MAX_BYTES or (expected and member.file_size != expected["bytes"]):
                    raise ValueError(f"Unexpected archive size: {name}")
                data = archive.read(member)
                checksum = hashlib.sha256(data).hexdigest()
                if expected and expected["sha256"] != checksum:
                    raise ValueError(f"SHA-256 mismatch: {name}")
                if name in seen:
                    if seen[name] != checksum:
                        raise ValueError(f"Conflicting duplicate entry: {name}")
                    continue
                seen[name] = checksum
                target = output.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(data)
    if not allowed <= seen.keys():
        raise ValueError("The pair of archives is incomplete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    unpack(args.archives, args.output)


if __name__ == "__main__":
    main()
