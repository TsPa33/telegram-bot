"""Read-only vehicle catalogue client for the existing Warehouse staging API."""
from contextlib import closing
from datetime import datetime, timezone
from http.cookiejar import Cookie, CookieJar
import json
import re
import sqlite3
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

ORIGIN = 'https://confident-sparkle-warehouse-staging.up.railway.app'
BASE = ORIGIN + '/api/v1'
MAX_RESPONSE = 2 * 1024 * 1024
SESSION_SERVICE = 'CarPot Catalogue Studio / Warehouse Staging'
SESSION_ACCOUNT = 'staging-session'
SESSION_NAMES = {'warehouse_session','warehouse_csrf'}


class UnpublishedCatalogue(ValueError):
    pass


def http_error(error, operation):
    raw = error.read(MAX_RESPONSE + 1)
    try:
        body = json.loads(raw)
        detail = body.get('detail') if isinstance(body,dict) else body
    except (ValueError, UnicodeError):
        detail = raw.decode('utf-8','replace')
    if not isinstance(detail,str):
        detail = json.dumps(detail,ensure_ascii=False) if detail else ''
    failure = ValueError(f'{operation} · HTTP {error.code}' + (f' · {detail.strip()}' if detail.strip() else ''))
    failure.code = error.code
    return failure


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CatalogueClient:
    def __init__(self, cache_path=None):
        self.cache_path = cache_path
        self.cookies = CookieJar()
        self.actor_id = None
        self.opener = build_opener(NoRedirect(), HTTPCookieProcessor(self.cookies))

    @staticmethod
    def secure_store():
        if sys.platform != 'win32':
            return None
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring()

    def clear_session(self):
        self.cookies.clear()
        self.actor_id = None
        store = self.secure_store()
        if store and store.get_password(SESSION_SERVICE,SESSION_ACCOUNT):
            store.delete_password(SESSION_SERVICE,SESSION_ACCOUNT)

    def restore_session(self):
        store = self.secure_store()
        value = store.get_password(SESSION_SERVICE,SESSION_ACCOUNT) if store else None
        if not value:
            return False
        try:
            cookies = json.loads(value)
            for item in cookies:
                if item['name'] in SESSION_NAMES and item['domain'].lstrip('.') == 'confident-sparkle-warehouse-staging.up.railway.app':
                    self.cookies.set_cookie(Cookie(**item))
            if self.connected:
                user = self._request('/auth/me')
                self.actor_id = user.get('id')
                if self.actor_id and not user.get('must_change_password'):
                    return True
        except (ValueError,TypeError,KeyError):
            pass
        self.clear_session()
        return False

    def logout(self):
        try:
            if self.connected:
                self._catalogue_write('/auth/logout',data={})
        finally:
            self.clear_session()

    @property
    def connected(self):
        return any(cookie.name == 'warehouse_session' and not cookie.is_expired() for cookie in self.cookies)

    def _request(self, endpoint, *, params=None, data=None):
        url = BASE + endpoint
        if params:
            url += '?' + urlencode(params)
        body = json.dumps(data).encode() if data is not None else None
        headers = {'Accept': 'application/json', 'X-Warehouse-Client': '5'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
            headers['Origin'] = ORIGIN
        try:
            with self.opener.open(Request(url, data=body, headers=headers), timeout=12) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            if error.code == 401:
                self.clear_session()
                raise http_error(error,'Сесія Warehouse недійсна. Увійдіть знову') from None
            raise http_error(error,'Warehouse Staging') from None
        if len(raw) > MAX_RESPONSE:
            raise ValueError('Відповідь Warehouse перевищує ліміт')
        return json.loads(raw)

    def _catalogue_write(self, endpoint, *, raw=None, data=None, filename=None):
        """Authenticated staging-only catalogue import. Never writes stock."""
        if not self.connected:
            raise ValueError('Увійдіть до Warehouse Staging')
        csrf = next((c.value for c in self.cookies
                     if c.name == 'warehouse_csrf' and not c.is_expired()), None)
        if not csrf:
            raise ValueError('Відсутній CSRF-токен. Увійдіть повторно.')
        from urllib.parse import quote, unquote
        headers = {'Accept': 'application/json', 'X-Warehouse-Client': '5',
                   'X-CSRF-Token': unquote(csrf), 'Origin': ORIGIN}
        if raw is not None:
            if not filename or len(raw) > 8 * 1024 * 1024:
                raise ValueError('Некоректний розмір або назва пакета')
            headers['Content-Type'] = 'application/octet-stream'
            headers['X-Catalogue-Filename'] = quote(filename, safe='')
            body = raw
        else:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(data).encode('utf-8')
        try:
            with self.opener.open(Request(BASE + endpoint, data=body, headers=headers,
                                          method='POST'), timeout=30) as response:
                result = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            if error.code == 401:
                self.clear_session()
            raise http_error(error,'Імпорт Warehouse Staging') from None
        if len(result) > MAX_RESPONSE:
            raise ValueError('Відповідь імпорту перевищує ліміт')
        return json.loads(result) if result else {}

    @staticmethod
    def _job_endpoint(job_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,36}', str(job_id)):
            raise ValueError('Некоректний ID імпорту')
        return '/catalogue/admin/jobs/' + str(job_id)

    def studio_profiles(self):
        return self._request('/catalogue/admin/studio-profiles').get('studio_profiles', [])

    def upload_catalogue(self, raw, filename, *, price_only=False, profile=None):
        if price_only and profile:
            raise ValueError('Оберіть один режим імпорту')
        query = {'profile': profile} if profile else {'price_only': 'true'} if price_only else {}
        endpoint = '/catalogue/admin/jobs' + ('?' + urlencode(query) if query else '')
        result = self._catalogue_write(endpoint, raw=raw, filename=filename)
        if profile and result.get('format') != 'studio-' + profile:
            raise ValueError('Warehouse не підтвердив обраний режим. Застосування заблоковано.')
        return result

    def preview_catalogue(self, job_id, *, verified_only=False, auto_apply=False):
        return self._catalogue_write(self._job_endpoint(job_id) + '/preview',
                                     data={'resolutions': {}, **({'verified_only':True} if verified_only else {}),
                                           **({'auto_apply':True} if auto_apply else {})})

    def retry_catalogue_review(self, job_id):
        return self._catalogue_write(self._job_endpoint(job_id)+'/retry-review',data={})

    def catalogue_job(self, job_id):
        return self._request(self._job_endpoint(job_id))

    def apply_catalogue(self, job_id, preview_token, *, confirm=False):
        if confirm is not True or not re.fullmatch(r'[a-f0-9]{64}', str(preview_token)):
            raise ValueError('Потрібне явне підтвердження перевіреного імпорту')
        return self._catalogue_write(self._job_endpoint(job_id) + '/apply',
                                     data={'preview_token': preview_token, 'confirm': True})

    def canonical_catalogue(self, params, notify):
        items, snapshot, total = [], None, None
        while True:
            page = self._request('/catalogue/canonical/candidates',
                                 params={**params, 'offset':len(items), 'limit':50, 'published_only':'true'})
            if not page.get('published') or not page.get('snapshot_sha'):
                raise UnpublishedCatalogue('Опублікований каталог для порівняння недоступний')
            if snapshot is None:
                snapshot, total = page['snapshot_sha'], page['total']
            if page['snapshot_sha'] != snapshot or page['total'] != total:
                raise ValueError('Знімок CarPot змінився. Повторіть порівняння.')
            batch = page['items']
            if not batch and len(items) < total or len(items) + len(batch) > total:
                raise ValueError('Неповна сторінка каталогу CarPot')
            items.extend(batch)
            notify(f'Каталог CarPot · {len(items)} із {total}')
            if len(items) == total:
                return items

    def oracle_types(self, manufacturer, model, modification_id):
        items, snapshot, total = [], None, None
        while True:
            page = self._request('/catalogue/canonical/oracle-types',params={
                'manufacturer':manufacturer, 'model':model, 'modification_id':modification_id,
                'offset':len(items), 'limit':100})
            if snapshot is None:
                snapshot,total = page['snapshot_sha'],page['total']
            if snapshot!=page['snapshot_sha'] or total!=page['total']:
                raise ValueError('Довідник Oracle оновився. Повторіть порівняння.')
            batch = page['items']
            if len(items)+len(batch)>total or not batch and len(items)<total:
                raise ValueError('Неповна сторінка каталогу Oracle')
            items.extend(batch)
            if len(items)==total:
                return items

    def login(self, email, password, *, remember=False):
        self.clear_session()
        result = self._request('/auth/login', data={'email': email, 'password': password})
        user = result.get('user') or {}
        if not self.connected or user.get('must_change_password'):
            self.cookies.clear()
            self.actor_id = None
            raise ValueError('Завершіть вхід до Warehouse Staging у браузері')
        self.actor_id = user.get('id')
        store = self.secure_store() if remember else None
        if store:
            cookies = [{**{k:v for k,v in vars(cookie).items() if k!='_rest'},'rest':cookie._rest}
                       for cookie in self.cookies if cookie.name in SESSION_NAMES]
            store.set_password(SESSION_SERVICE,SESSION_ACCOUNT,json.dumps(cookies))

    def decode(self, vin):
        data = self._request('/vehicles/vin/decode', params={'vin': vin})
        vehicle = data.get('vehicle') or {}
        if not vehicle.get('manufacturer') or not vehicle.get('model'):
            raise ValueError('CarPot не визначив марку або модель')
        return vehicle

    def _cache(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        database = sqlite3.connect(self.cache_path, timeout=5)
        database.execute("""CREATE TABLE IF NOT EXISTS directory_v1 (
                            cache_key TEXT PRIMARY KEY, updated_at TEXT, payload TEXT)""")
        return database

    def page(self, level, *, kind, parent=None, name='', after=0, offline=False):
        endpoints = {
            'make': ('source-manufacturer-directory', {'name': name}),
            'model': ('source-models', {'manufacturer_id': parent}),
            'modification': ('source-modifications', {'model_id': parent}),
        }
        endpoint, params = endpoints[level]
        params = {**params, 'kind': kind, 'after': after}
        key = endpoint + '?' + urlencode(params)
        updated_at = None
        if offline:
            if self.cache_path is None:
                raise ValueError('Кеш довідника недоступний')
            with closing(self._cache()) as db:
                saved = db.execute('SELECT updated_at,payload FROM directory_v1 WHERE cache_key=?', (key,)).fetchone()
            if not saved:
                raise ValueError('Ця сторінка ще не збережена в кеші')
            updated_at, raw = saved
            result = json.loads(raw)
        else:
            result = self._request('/vehicles/vin/' + endpoint, params=params)
        rows, cursor = result['items'], result.get('next_after')
        if not isinstance(rows, list) or len(rows) > 50:
            raise ValueError('Некоректна сторінка каталогу')
        if any(type(item.get('id')) is not int or item['id'] <= after or not isinstance(item.get('name'), str)
               for item in rows):
            raise ValueError('Некоректний запис каталогу')
        ids = [item['id'] for item in rows]
        if ids != sorted(set(ids)) or cursor is not None and (type(cursor) is not int or not ids or cursor != ids[-1]):
            raise ValueError('Некоректний курсор каталогу')
        if not offline and self.cache_path is not None:
            with closing(self._cache()) as db, db:
                db.execute('INSERT OR REPLACE INTO directory_v1 VALUES (?,?,?)',
                           (key, datetime.now(timezone.utc).isoformat(), json.dumps(result, ensure_ascii=False)))
        return rows, cursor, updated_at


def includes_year(interval, year):
    if year is None:
        return True
    edge = r'(?:(?:0?[1-9]|1[0-2])[./-])?((?:18|19|20)\d{2}|2100)(?:[./]?(?:0[1-9]|1[0-2]))?'
    match = re.fullmatch(fr'\s*(?:{edge})?\s*[-–—]\s*(?:{edge})?\s*', str(interval or ''))
    if not match or not any(match.groups()):
        return False
    start, end = (int(v) if v else None for v in match.groups())
    return (start is None or start <= year) and (end is None or year <= end)
