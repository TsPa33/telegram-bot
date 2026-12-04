"""Raw responses on disk: one paid answer is stored once and never bought again."""
import hashlib
import json
import os
import time
from pathlib import Path

from app.partsbond import PROVIDER, PartsBondError
from app.partsbond.transport import METHODS, Refused, request_params, validate

KINDS = {"vin": "vehicle", "group": "tree", "structure": "tree", "part": "node", "oem_search": "oem", "oem_info": "oem",
         "oem_replace": "oem", "oem_vehicles": "oem"}
KEY_SCHEMA = 1


def cache_key(method, params, *, integration="api"):
    """Everything that can change the answer and nothing that cannot (credentials are not part of it)."""
    clean = request_params(method, params)
    identity = dict(provider=PROVIDER, integration=integration, endpoint=METHODS[method][0], brand=clean.get("brandCode", ""),
                    vehicle=clean.get("mcid") or clean.get("vin") or "", params=clean, schema=KEY_SCHEMA)
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


class Store:
    def __init__(self, root):
        self.root = Path(root)

    def _path(self, method, key):
        return self.root / "raw" / KINDS[method] / (key + ".json")

    def get(self, method, params):
        path = self._path(method, cache_key(method, params))
        if not path.is_file():
            return None
        envelope = json.loads(path.read_bytes())
        if hashlib.sha256(envelope["body"].encode()).hexdigest() != envelope["sha256"]:
            raise PartsBondError("Збережену відповідь PartsBond пошкоджено")
        return json.loads(envelope["body"])

    def put(self, method, params, raw, *, origin):
        """Save a validated answer. Saving the same answer again changes nothing."""
        validate(raw)
        key, text = cache_key(method, params), raw.decode("utf-8-sig")
        path = self._path(method, key)
        if path.is_file():
            return False
        write_atomic(path, json.dumps(dict(method=method, params=request_params(method, params), origin=origin,
                                           saved_at=int(time.time()), sha256=hashlib.sha256(text.encode()).hexdigest(), body=text),
                                      ensure_ascii=False).encode())
        return True

    def journal(self, **event):
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / "ledger.jsonl", "a", encoding="utf-8") as out:
            out.write(json.dumps({"at": int(time.time()), **event}, ensure_ascii=False) + "\n")

    def ledger(self):
        path = self.root / "ledger.jsonl"
        return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.is_file() else []

    def reserve(self, key):
        """Only one process may send a request. The mark outlives a crash: an unanswered request may have been charged."""
        path = self.root / "pending" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            raise PartsBondError("Цей запит уже надіслано, результат не підтверджено. Повторно не надсилаємо") from None
        return path

    def fetch(self, client, method, params, *, max_credits):
        """(answer, credits by tariff). A saved answer costs nothing and does not need a client."""
        saved = self.get(method, params)
        if saved is not None:
            return saved, 0
        price = METHODS[method][3]
        if price is None:
            raise PartsBondError(f"Тариф методу {method} не підтверджено, потрібен окремий дозвіл")
        if client is None or price > max_credits:
            raise PartsBondError("Запит перевищує погоджений бюджет")
        key = cache_key(method, params)
        mark = self.reserve(key)
        saved = self.get(method, params)  # another process may have finished while this one was waiting for the mark
        if saved is not None:
            mark.unlink()
            return saved, 0
        self.journal(event="sent", method=method, key=key, credits_by_tariff=price)
        raw = client.get(method, params)
        try:
            body = validate(raw)
        except Refused as refused:
            self.journal(event="refused", method=method, key=key, code=refused.code)
            if refused.code is not None:
                mark.unlink()  # an answered refusal is known; an unreadable answer stays uncertain
            raise
        self.put(method, params, raw, origin="api")
        self.journal(event="saved", method=method, key=key, credits_by_tariff=price)
        mark.unlink()
        return body, price


def estimate(store, requests):
    """What a batch would cost before anything is sent."""
    missing = [(m, p) for m, p in requests if store.get(m, p) is None]
    unknown = sorted({m for m, _ in missing if METHODS[m][3] is None})
    return dict(requests=len(requests), cached=len(requests) - len(missing), to_send=len(missing), unknown_tariff=unknown,
                credits=None if unknown else sum(METHODS[m][3] for m, _ in missing))


def run_batch(store, client, requests, *, max_calls, max_credits, progress=None):
    """Resumable by construction: every answer is saved at once, the next run starts from the first missing one."""
    plan = estimate(store, requests)
    if plan["unknown_tariff"]:
        raise PartsBondError("Є методи без підтвердженого тарифу: " + ", ".join(plan["unknown_tariff"]))
    if plan["to_send"] > max_calls or plan["credits"] > max_credits:
        raise PartsBondError(f"Потрібно {plan['to_send']} запитів і {plan['credits']} кредитів, це більше за погоджений ліміт")
    spent = calls = 0
    refused = []
    for index, (method, params) in enumerate(requests, 1):
        try:
            _, price = store.fetch(client, method, params, max_credits=max_credits - spent)
        except Refused as error:
            if error.stops_batch:
                store.journal(event="batch_stopped", code=error.code, calls=calls, credits_by_tariff=spent)
                raise
            refused.append(dict(method=method, code=error.code))
            continue
        spent += price
        calls += bool(price)
        if progress:
            progress(index, len(requests), spent)
    result = dict(calls=calls, credits_by_tariff=spent, refused=refused)
    store.journal(event="batch_finished", **{k: v for k, v in result.items() if k != "refused"}, refused=len(refused))
    return result
