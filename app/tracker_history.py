"""Customized-SOP reminder for the Tracker push form.

MES WOs use the base item name (``Nuvo-9006DE-PoE-UL``). The tracker gets the customized model
for that customer (``N9006DE-PoE-UL-i9IC-DS-BS01-25``), which has its own SOP and BIOS. The name
alone does not decide it: the same base item maps to different customized models per customer,
and other customers use the standard model. So we learn it from the tracker's own history:

1. A local copy of the tracker's work orders (ID, WO#, customer, PN) lives in
   ``instance/tracker_history.json``. It is built once from ``/query`` (about 1.5 minutes,
   in the background) and topped up hourly with the last few days.
2. For the current WO we look for past tracker WOs with a matching **customer** and a
   **customized** PN, and keep those whose product matches: the past SO in MES had the same
   base item, or the customized name grows out of the base item name.
"""
import html
import json
import os
import re
import threading
import time
import urllib.error
from datetime import date, datetime, timedelta

from .tracker_models import TrackerLoginError, tracker_session

MAX_AGE_SECONDS = 3600
OVERLAP_DAYS = 3
FULL_TIMEOUT = 300
_state = {'running': False, 'error': None}
_lock = threading.Lock()

SHARED_MIN_CUSTOMERS = 4  # used by this many customers = a shared configuration, not customer-specific
CUSTOMER_NOISE = {'inc', 'llc', 'ltd', 'corp', 'corporation', 'co', 'company', 'the', 'limited', 'gmbh',
                  'lp', 'plc', 'sa', 'ag', 'pty', 'cc'}


# ---------- history file ----------

def parse_history(page):
    """Rows of the tracker /query result table as [id, wo, customer, pn]."""
    rows = []
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', page, re.S | re.I):
        cells = [' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', c)).split())
                 for c in re.findall(r'<td[^>]*>(.*?)</td>', row, re.S | re.I)]
        if len(cells) >= 12 and cells[0].isdigit() and cells[3]:
            rows.append([int(cells[0]), cells[1], cells[2], cells[3]])
    return rows


def load_history(path):
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data.get('rows'), list) else None
    except (OSError, ValueError, AttributeError):
        return None


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, separators=(',', ':'))
    os.replace(tmp, path)


def sync_history(path, login, today=None):
    """Full download when there is no file, else the last few days merged in by tracker ID."""
    today = today or date.today()
    old = load_history(path)
    start = date(2015, 1, 1)
    if old and old.get('synced_on'):
        start = date.fromisoformat(old['synced_on']) - timedelta(days=OVERLAP_DAYS)
    get = tracker_session(*login)
    query = f'/query?startdate={start.isoformat()}&enddate={(today + timedelta(days=1)).isoformat()}&submit=Search'
    _, page = get(query, timeout=FULL_TIMEOUT)
    rows = {r[0]: r for r in (old or {}).get('rows', [])}
    rows.update({r[0]: r for r in parse_history(page)})
    data = dict(synced_on=today.isoformat(), synced_at=time.time(), rows=sorted(rows.values()))
    _write(path, data)
    return data


def _run_sync(path, login):
    try:
        sync_history(path, login)
        _state['error'] = None
    except TrackerLoginError as exc:
        _state['error'] = str(exc)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        _state['error'] = f'Could not read tracker history ({exc}).'
    finally:
        _state['running'] = False


def ensure_history(path, login):
    """(history or None, status). Starts a background sync when missing or older than an hour."""
    data = load_history(path)
    stale = not data or time.time() - float(data.get('synced_at') or 0) > MAX_AGE_SECONDS
    if stale and login:
        with _lock:
            if not _state['running']:
                _state['running'] = True
                threading.Thread(target=_run_sync, args=(path, login), daemon=True).start()
    if data:
        return data, 'ready'
    if not login:
        return None, 'no_login'
    return None, 'error' if _state['error'] and not _state['running'] else 'building'


# ---------- matching ----------

def so_key(wo):
    """Tracker WO# without a release suffix: 'SO-20261112(P2F)' -> 'SO-20261112'."""
    return re.sub(r'\s*\(.*\)\s*$', '', str(wo or '')).strip()


def squash(value):
    return re.sub(r'[^a-z0-9]', '', str(value or '').lower())


def customer_key(name):
    text = re.sub(r'\([^)]*\)', ' ', str(name or '').lower())
    return [t for t in re.split(r'[^a-z0-9]+', text) if t and t not in CUSTOMER_NOISE]


def customer_match(a, b):
    """2 = same customer name, 1 = same first word (e.g. FireFly Automatix / FireFly Robotics)."""
    ka, kb = customer_key(a), customer_key(b)
    if not ka or not kb:
        return 0
    ja, jb = ''.join(ka), ''.join(kb)
    if ja == jb or ja.startswith(jb) or jb.startswith(ja):
        return 2
    return 1 if ka[0] == kb[0] and len(ka[0]) >= 4 else 0


def family_keys(item):
    """Squashed name forms of a base item; ``Nuvo-9006DE`` is also written ``N9006DE``."""
    key = squash(item)
    keys = {key} if len(key) >= 5 else set()
    if key.startswith('nuvo') and len(key) > 8:
        keys.add('n' + key[4:])
    return keys


def name_related(pn, items):
    pn_key = squash(pn)
    return any(pn_key.startswith(k) for item in items for k in family_keys(item))


def wo_items(lines):
    return [str(line.get('item') or '').strip() for line in lines or [] if str(line.get('item') or '').strip()]


def find_customized(order_so, customer, items, rows, customized, past_items):
    """Customized models this WO probably needs.

    ``rows``: tracker history [id, wo, customer, pn]; ``customized``: {pn casefold: model info};
    ``past_items``: {sales order: [items]} from MES for the history WOs.
    Returns a list of matches, strongest first. ``level`` is 'same_so' (already pushed for this
    SO), 'strong' (customer + product match) or 'customer' (customer only, other product).
    Customized models bought by ``SHARED_MIN_CUSTOMERS`` or more customers (e.g. NRU-220S-JAO64G)
    are shared configurations, not customer SOPs, so they are not suggested here.
    """
    item_keys = {squash(i) for i in items}
    buyers = {}
    for _, _, cust, pn in rows:
        key = customer_key(cust)
        if key and pn.casefold() in customized:
            buyers.setdefault(pn.casefold(), set()).add(key[0])
    found = {}
    for tid, raw_wo, cust, pn in rows:
        wo = so_key(raw_wo)
        info = customized.get(pn.casefold())
        if not info or len(buyers.get(pn.casefold(), ())) >= SHARED_MIN_CUSTOMERS:
            continue
        same_so = bool(order_so) and wo == order_so
        cm = 2 if same_so else customer_match(customer, cust)
        if not cm:
            continue
        m = found.setdefault(info['pn'], dict(info, count=0, last_id=0, last_wo='', customers=set(), wos=set(),
                                              customer_level=0, same_so=False))
        m['count'] += 1
        m['customers'].add(cust)
        m['wos'].add(wo)
        m['customer_level'] = max(m['customer_level'], cm)
        m['same_so'] = m['same_so'] or same_so
        if tid > m['last_id']:
            m['last_id'], m['last_wo'] = tid, raw_wo
    out = []
    for m in found.values():
        bases = [past_items[w][0] for w in m['wos'] if past_items.get(w)]
        product = any(squash(b) in item_keys for b in bases) or name_related(m['pn'], items) \
            or (items and any(squash(items[0]) in {squash(i) for i in past_items.get(w, [])} for w in m['wos']))
        if m['same_so']:
            level = 'same_so'
        elif product:
            level = 'strong'
        elif m['customer_level'] == 2:
            level = 'customer'
        else:
            continue
        out.append(dict(pn=m['pn'], level=level, count=m['count'], last_wo=m['last_wo'], last_id=m['last_id'],
                        customers=sorted(m['customers']), base_items=sorted(set(bases))[:4],
                        sop=m.get('sop', ''), bios=m.get('bios', ''), mb_prefix=m.get('mb_prefix', ''),
                        flags=m.get('flags', '')))
    rank = {'same_so': 0, 'strong': 1, 'customer': 2}
    out.sort(key=lambda m: (rank[m['level']], -m['last_id'], m['pn']))  # most recently used first
    return out


def past_wo_items(sales_orders):
    """{sales order: items} from MES (saved WOs first, else the approved SO)."""
    from .models import ApprovedSO, SalesOrder
    names = sorted(set(sales_orders))
    result = {}
    for start in range(0, len(names), 500):
        chunk = names[start:start + 500]
        for so in SalesOrder.query.filter(SalesOrder.sales_order.in_(chunk)).all():
            result.setdefault(so.sales_order, wo_items(so.items))
        for so in ApprovedSO.query.filter(ApprovedSO.sales_order.in_(chunk)).all():
            if not result.get(so.sales_order):
                result[so.sales_order] = wo_items(so.items)
    return result


def customized_check(order, rows, models):
    customized = {m['pn'].casefold(): m for m in models or [] if m.get('customized')}
    items = wo_items(order.items)
    candidate_wos = [so_key(r[1]) for r in rows if r[3].casefold() in customized
                     and (so_key(r[1]) == order.sales_order or customer_match(order.customer, r[2]))]
    return find_customized(order.sales_order, order.customer, items, rows, customized,
                           past_wo_items(candidate_wos))


def register_customized_check(bp, env_login):
    from flask import abort, current_app, jsonify, request
    from .models import SalesOrder, db
    from .tracker_models import cached_models

    @bp.route('/generated/wo/<wo_id>/tracker/customized-check')
    def tracker_customized_check(wo_id):
        order = db.session.get(SalesOrder, wo_id)
        if order is None:
            abort(404)
        login = env_login()
        path = os.path.join(current_app.instance_path, 'tracker_history.json')
        data, status = ensure_history(path, login)
        if not data:
            messages = dict(no_login='Set TRACKER_EMAIL and TRACKER_PASSWORD in .env to check tracker history.',
                            building='Reading tracker history for the first time (about 2 minutes)…',
                            error=_state['error'] or 'Could not read tracker history.')
            return jsonify(status=status, message=messages[status], matches=[])
        models, error, _ = cached_models(login)
        if not models:
            return jsonify(status='error', message=error or 'Tracker models are not loaded.', matches=[])
        synced = datetime.fromtimestamp(float(data.get('synced_at') or 0)).strftime('%Y-%m-%d %H:%M')
        return jsonify(status='ready', matches=customized_check(order, data['rows'], models),
                       customer=order.customer or '', items=wo_items(order.items)[:3],
                       history_size=len(data['rows']), synced_at=synced,
                       refreshing=_state['running'], current_pn=request.args.get('pn', ''))
