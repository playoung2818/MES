"""Product-model suggestions for the Tracker push form.

The WorkOrder Tracker has no JSON API for its product list, so MES logs in to the tracker web
UI with ``TRACKER_EMAIL`` / ``TRACKER_PASSWORD`` and reads:

* ``/register/workorder``: the PN ``<datalist>`` (every model the tracker accepts), and
* ``/customized``: the customized models with BIOS version, MB prefix, SOP file and flags.

The result is cached in memory for ``CACHE_SECONDS``. When the tracker cannot be reached, the
last good list is kept, so the push form still works (just without fresh suggestions).
"""
import html
import http.cookiejar
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from flask import jsonify, request

CACHE_SECONDS = 600
_cache = {'models': None, 'fetched_at': 0.0}
_lock = threading.Lock()


class TrackerLoginError(Exception):
    pass


def base_url():
    return os.getenv('TRACKER_URL', 'http://192.168.61.252:5000').rstrip('/')


def _text(fragment):
    return html.unescape(re.sub(r'<[^>]+>', ' ', fragment)).split()


def parse_datalist(page):
    """Model names from the tracker's PN <datalist>, in page order, no duplicates."""
    block = re.search(r'<datalist[^>]*>(.*?)</datalist>', page, re.S | re.I)
    names = re.findall(r'<option[^>]*value="([^"]*)"', block.group(1) if block else '', re.I)
    return list(dict.fromkeys(html.unescape(n).strip() for n in names if n.strip()))


def parse_customized(page):
    """Rows of the /customized table: {pn, bios, mb_prefix, sop, flags}."""
    body = re.search(r'<tbody[^>]*>(.*?)</tbody>', page, re.S | re.I)
    rows = []
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', body.group(1) if body else '', re.S | re.I):
        cells = [' '.join(_text(c)) for c in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S | re.I)]
        if not cells or not cells[0]:
            continue
        cells += [''] * (5 - len(cells))
        sop = '' if cells[3].casefold() in ('none', 'todo', 'na') else cells[3]
        rows.append(dict(pn=cells[0], bios=cells[1], mb_prefix=cells[2], sop=sop, flags=cells[4]))
    return rows


def merge(names, customized):
    """One entry per model: tracker list order, customized info attached, extra customized added."""
    info = {row['pn'].casefold(): row for row in customized}
    models = []
    for name in dict.fromkeys(names + [row['pn'] for row in customized]):
        row = info.get(name.casefold())
        models.append(dict(pn=name, customized=bool(row), bios=row['bios'] if row else '',
                           mb_prefix=row['mb_prefix'] if row else '', sop=row['sop'] if row else '',
                           flags=row['flags'] if row else ''))
    return models


def tracker_session(email, password, timeout=8):
    """Log in to the tracker web UI. Returns ``get(path, timeout=None) -> (final url, html)``
    that reuses the login cookie."""
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    base = base_url()

    def get(path, timeout=timeout):
        with opener.open(base + path, timeout=timeout) as response:
            url, page = response.geturl(), response.read().decode('utf-8', 'replace')
        if urllib.parse.urlparse(url).path.rstrip('/') == '/login':
            raise TrackerLoginError('The tracker did not keep the login session.')
        return url, page

    with opener.open(base + '/login', timeout=timeout) as response:
        login_page = response.read().decode('utf-8', 'replace')
    token = re.search(r'name="csrf_token"[^>]*value="([^"]*)"', login_page)
    data = urllib.parse.urlencode({'csrf_token': token.group(1) if token else '', 'email': email,
                                   'password': password, 'submit': 'LogIn'}).encode('utf-8')
    with opener.open(urllib.request.Request(base + '/login', data=data, method='POST'), timeout=timeout) as response:
        if urllib.parse.urlparse(response.geturl()).path.rstrip('/') == '/login':
            raise TrackerLoginError('The tracker refused the login in TRACKER_EMAIL / TRACKER_PASSWORD.')
    return get


def fetch_models(email, password, timeout=8):
    """Log in to the tracker web UI and return the merged model list."""
    get = tracker_session(email, password, timeout)
    _, register_page = get('/register/workorder')
    _, customized_page = get('/customized')
    return merge(parse_datalist(register_page), parse_customized(customized_page))


def cached_models(login, refresh=False):
    """(models or None, error message or None, fetched_at epoch)."""
    with _lock:
        fresh = _cache['models'] is not None and time.time() - _cache['fetched_at'] < CACHE_SECONDS
        if fresh and not refresh:
            return _cache['models'], None, _cache['fetched_at']
        if not login:
            return _cache['models'], 'Set TRACKER_EMAIL and TRACKER_PASSWORD in .env to load tracker models.', \
                _cache['fetched_at']
        try:
            models = fetch_models(*login)
        except TrackerLoginError as exc:
            return _cache['models'], str(exc), _cache['fetched_at']
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return _cache['models'], f'Could not reach the tracker ({exc}).', _cache['fetched_at']
        if models:
            _cache.update(models=models, fetched_at=time.time())
            return models, None, _cache['fetched_at']
        return _cache['models'], 'The tracker returned no product models.', _cache['fetched_at']


def register_tracker_models(bp, env_login):
    @bp.route('/tracker/models')
    def tracker_models():
        models, error, fetched_at = cached_models(env_login(), refresh=request.args.get('refresh') == '1')
        return jsonify(ok=models is not None, models=models or [], error=error,
                       fetched_at=int(fetched_at) or None)
