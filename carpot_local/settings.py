import json
import sys
from pathlib import Path
from uuid import uuid4

from .capture import HOOKS
from .worker import atomic_text


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate settings key; edit hooks manually")
        result[key] = value
    return result


def handler(state, python=None):
    return {"type": "command", "command": str(python or Path(sys.executable).resolve()),
            "args": ["-I", "-m", "carpot_local", "--state", str(state), "hook"],
            "timeout": 3, "onFailure": "continue"}


def change_settings(path, observer, add, backup_dir):
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError("Refusing to edit redirected settings")
    original = path.read_bytes() if path.exists() else None
    if original is None and not add:
        return None
    config = {} if original is None else json.loads(original.decode("utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(config, dict) or not isinstance(config.get("hooks", {}), dict):
        raise ValueError("Unsupported Claude settings shape")
    hooks = config.get("hooks", {})
    changed = False
    for event in HOOKS:
        groups = hooks.get(event, [])
        if not isinstance(groups, list) or not all(
            isinstance(group, dict) and isinstance(group.get("hooks"), list) for group in groups
        ):
            raise ValueError("Unsupported Claude hook group")
        group = {"hooks": [observer]}
        if add and group not in groups:
            hooks[event] = [*groups, group]
            changed = True
        if not add and event in hooks:
            remainder = []
            for entry in groups:
                kept = [hook for hook in entry["hooks"] if not (
                    isinstance(hook, dict) and hook.get("command") == observer["command"]
                    and hook.get("args") == observer["args"]
                )]
                if kept or kept == entry["hooks"]:
                    remainder.append({**entry, "hooks": kept})
            if remainder != groups:
                if remainder:
                    hooks[event] = remainder
                else:
                    del hooks[event]
                changed = True
    if not changed:
        return None
    if hooks:
        config["hooks"] = hooks
    else:
        config.pop("hooks", None)
    path.parent.mkdir(exist_ok=True)
    backup = None
    if original is not None:
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / f"{path.name}.carpot-{uuid4().hex}.bak"
        with backup.open("xb") as stream:
            stream.write(original)
    if (path.read_bytes() if path.exists() else None) != original:
        raise ValueError("Claude settings changed concurrently; retry")
    atomic_text(path, json.dumps(config, ensure_ascii=False, indent=2) + "\n")
    return backup


def configure(state, config, root=None):
    manifest = state / "hook-roots.json"
    roots = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    if root is not None:
        root = root.resolve(strict=True)
        if root not in config.roots or not root.is_dir():
            raise ValueError("Project root must be explicitly listed in config.json")
        observer = handler(state)
        previous = roots.get(str(root))
        if previous and previous != observer:
            raise ValueError("Remove the previous bridge hooks before moving the Python install")
        roots[str(root)] = observer
        atomic_text(manifest, json.dumps(roots, indent=2) + "\n")
        backup = change_settings(root / ".claude" / "settings.local.json", observer, True, state / "backups")
        return [backup] if backup else []
    backups = []
    for saved, observer in list(roots.items()):
        root = Path(saved)
        backup = change_settings(root / ".claude" / "settings.local.json", observer, False, state / "backups")
        if backup:
            backups.append(backup)
        del roots[saved]
        atomic_text(manifest, json.dumps(roots, indent=2) + "\n")
    return backups
