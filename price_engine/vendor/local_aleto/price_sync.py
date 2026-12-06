"""Durable per-catalogue price-only preview and apply coordination."""
import csv
import hashlib
import io
import json
import time

from studio_store import now


def batch_rows(db, job_id, build_row, columns, *, rows_per_batch=1500, ceilings=None):
    job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not job:
        raise ValueError('Спочатку виберіть збережений каталог')
    # Keep one latest observation per source article and withhold conflicting
    # attributes/amounts at that same latest timestamp.
    records = db.execute("""SELECT article,payload FROM catalogue_records WHERE job_id=? AND json_valid(payload)
                            ORDER BY article,json_extract(payload,'$.observed_at') DESC,rowid""", (job_id,))
    previous = None
    bundles = []
    selected = None
    key = ('observed_at', 'source_url', 'price_uah', 'price_usd', 'condition', 'oem')
    skipped = 0
    batch = []

    def flush():
        stream = io.StringIO(newline='')
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(batch)
        raw = stream.getvalue().encode('utf-8-sig')
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError('Розмір пакета цін перевищує 8 MiB')
        bundles.append(raw)
        batch.clear()

    def add(record, conflicting):
        nonlocal skipped
        if conflicting or not (record['price_uah'] or record['price_usd']):
            skipped += 1
            return
        if ceilings:
            from decimal import Decimal, InvalidOperation
            try:
                for currency,cap in ceilings.items():
                    amount=record.get('price_'+currency)
                    if amount and not 0 < Decimal(str(amount)) <= Decimal(cap):
                        raise ValueError('Ціна перевищує погоджений ліміт')
            except (InvalidOperation,TypeError):
                raise ValueError('Перевірте погоджені ліміти валют') from None
        row = build_row(record, job)
        # Required CSV fields are transport-only in price mode.
        row['category'] = row['category'] or 'Ринкові ціни'
        row['subcategory'] = row['subcategory'] or 'Цінове спостереження'
        batch.append(row)
        if len(batch) == rows_per_batch:
            flush()

    conflict = False
    for article, payload in records:
        value = json.loads(payload)
        if article != previous:
            if selected is not None:
                add(selected, conflict)
            previous, selected, conflict = article, value, False
        elif value['observed_at'] == selected['observed_at'] and any(value.get(k) != selected.get(k) for k in key):
            conflict = True
    if selected is not None:
        add(selected, conflict)
    if batch:
        flush()
    return bundles, skipped


def wait(client, job_id, result, notify, *, stopped=lambda:False):
    for _ in range(180):
        if stopped():
            raise InterruptedError('Синхронізацію призупинено')
        operation = result.get('operation') or {}
        status = operation.get('status')
        if status not in ('queued', 'running'):
            if status in ('error', 'cancelled', 'failed'):
                error = ValueError(operation.get('error') or 'Серверна операція не завершена')
                error.code = (operation.get('progress') or {}).get('http_status')
                raise error
            return result
        progress = operation.get('progress') or {}
        total = progress.get('total') or 0
        done = progress.get('done') or 0
        action = 'Зберігаємо перевірені записи' if progress.get('phase') == 'writing' else 'Перевіряємо дані'
        notify(f'{action} · {done} із {total} · {100*done//total}%' if total else action)
        time.sleep(1)
        result = client.catalogue_job(job_id)
    raise ValueError('Очікування сервера завершилося. Повторіть операцію для відновлення.')


def update(db, batch_id, status, *, server_id=None, report=None):
    with db:
        db.execute("""UPDATE studio_sync SET status=?,server_id=COALESCE(?,server_id),
                      report=COALESCE(?,report),updated_at=? WHERE id=?""",
                   (status, server_id, json.dumps(report, ensure_ascii=False) if report is not None else None,
                    now(), batch_id))


def preview(db, client, job_id, batches, notify, *, stopped=lambda:False):
    if not batches:
        raise ValueError('Немає придатних цін для передачі')
    approved = []
    for index, payload in enumerate(batches, 1):
        if stopped():
            raise InterruptedError('Синхронізацію призупинено')
        digest = hashlib.sha256(payload).hexdigest()
        with db:
            db.execute('INSERT OR IGNORE INTO studio_sync(job_id,batch_hash,payload,updated_at) VALUES (?,?,?,?)',
                       (job_id, digest, payload, now()))
        batch = db.execute('SELECT id,server_id FROM studio_sync WHERE job_id=? AND batch_hash=?',
                           (job_id, digest)).fetchone()
        notify(f'Перевірка пакета {index} із {len(batches)}')
        server_id = batch['server_id']
        if not server_id:
            server_id = client.upload_catalogue(payload, f'aleto-prices-{digest[:16]}.csv', price_only=True)['id']
            update(db, batch['id'], 'uploaded', server_id=server_id)
        remote = wait(client, server_id, client.catalogue_job(server_id), notify, stopped=stopped)
        if remote['status'] == 'applied':
            update(db, batch['id'], 'applied', report=remote['report'])
            continue
        remote = wait(client, server_id, client.preview_catalogue(server_id), notify, stopped=stopped)
        if remote['status'] != 'ready':
            raise ValueError('Серверний Preview потребує перевірки')
        update(db, batch['id'], 'ready', report=remote['report'])
        approved.append((batch['id'], server_id, remote['report']))
    return approved


def apply(db, client, reviewed, notify, *, stopped=lambda:False):
    for index, (batch_id, remote_id, report) in enumerate(reviewed, 1):
        if stopped():
            raise InterruptedError('Синхронізацію призупинено')
        notify(f'Застосування пакета {index} із {len(reviewed)}')
        remote = wait(client, remote_id, client.catalogue_job(remote_id), notify, stopped=stopped)
        if remote['status'] != 'applied':
            # Earlier batches may advance Warehouse's global revision. Only
            # continue when the fresh preview is identical to the approved one.
            fresh = (client.preview_catalogue(remote_id,verified_only=True) if report.get('verified_only')
                     else client.preview_catalogue(remote_id))
            remote = wait(client, remote_id, fresh, notify, stopped=stopped)
            if remote['status'] != 'ready' or remote['report'] != report:
                raise ValueError('Результат Preview змінився. Повторіть підтвердження.')
            if stopped():
                raise InterruptedError('Синхронізацію призупинено')
            remote = wait(client, remote_id, client.apply_catalogue(remote_id, remote['preview_token'], confirm=True), notify, stopped=stopped)
        if remote['status'] != 'applied' or remote['report'].get('committed') is not True:
            raise ValueError('Сервер не підтвердив застосування')
        update(db, batch_id, 'applied', report=remote['report'])

def apply_verified(client, job_id, current, notify):
    """Start a durable server operation and resume it after a stale request."""
    for attempt in range(3):
        if current['status'] == 'applied':
            if current['report'].get('committed') is not True:
                raise ValueError('Сервер не підтвердив завантаження')
            return current
        try:
            result = wait(client,job_id,client.preview_catalogue(
                job_id,verified_only=True,auto_apply=True),notify)
            if result['status'] not in ('applied','review'):
                raise ValueError('Сервер не підтвердив завершення завантаження')
            return result
        except ValueError as error:
            if getattr(error,'code',None) != 409 or attempt == 2:
                raise
            current = client.catalogue_job(job_id)
