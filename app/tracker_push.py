"""Push a saved WO into the WorkOrder Tracker (POST /api/v1/workorders).

The form is prefilled from ``tracker_entry`` and every field stays editable, plus the
entries MES has no data for (Operator, SIM, Pack & Go). The tracker login comes from
``TRACKER_EMAIL`` / ``TRACKER_PASSWORD`` in .env only; without both, pushing is disabled. The tracker creates all work orders or none, and refuses
a WO# + CSN# that already exists, so pushing twice cannot create duplicates.
"""
import base64
import json
import os
import urllib.error
import urllib.request
from datetime import date
from uuid import uuid4
from flask import abort, current_app, flash, redirect, render_template, request, session, url_for
from .models import db, SalesOrder, ApprovedSO
from .tracker_api import tracker_entry
from .tracker_models import register_tracker_models
from .tracker_history import register_customized_check

TEXT_FIELDS = ('wo', 'customers', 'pn', 'cputype', 'memorysize', 'gpu', 'disksize',
               'osinstall', 'doc_items', 'ldtime', 'operator')
CHECK_FIELDS = ('withwifi', 'withcan', 'withfg5g', 'withSIM', 'ospreinstalled', 'osactivation',
                'diskpreinstalled')
INSTALL_FIELDS = ('cpuinstall', 'memoryinstall', 'gpuinstall', 'wifiinstall', 'caninstall',
                  'mezioinstall', 'fg5ginstall')
BOOL_FIELDS = CHECK_FIELDS + INSTALL_FIELDS + ('packgo',)
MAX_LENGTH = {'osinstall': 40, 'doc_items': 512}
LABELS = dict(
    wo='WorkOrder # (NTA Order ID)', customers='Customer', pn='Product model (PN)', csn='Chassis serial numbers',
    cputype='CPU type', memorysize='Memory size', gpu='GPU', disksize='Disk size',
    osinstall='OS to install', doc_items='DOC items (PNxQTY, separated by |)', ldtime='Lead time',
    operator='Operator (assembler user name)',
    withwifi='WiFi', withcan='CAN', withfg5g='4G/5G', withSIM='SIM card', ospreinstalled='OS preinstalled',
    osactivation='OS activation', diskpreinstalled='Disk preinstalled',
    cpuinstall='CPU', memoryinstall='Memory', gpuinstall='GPU', wifiinstall='WiFi', caninstall='CAN',
    mezioinstall='MezIO', fg5ginstall='4G/5G', packgo='Pack & Go')


def tracker_url():
    return os.getenv('TRACKER_URL', 'http://192.168.61.252:5000').rstrip('/') + '/api/v1/workorders'


def wo_lead_time(approval):
    """The WO's lead time (SO ship date) as YYYY-MM-DD, copied as is."""
    raw = str(((approval.metadata_fields or {}).get('ship_date') if approval else None) or '')[:10]
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return ''


def _qty(line):
    try:
        return int(float(line.get('quantity') or 0))
    except (TypeError, ValueError):
        return 0


def doc_items_from_wo(order):
    """DOC items in the tracker's own format: one ``PNxQTY`` per picking-table row, then
    ``End of Part``. This is what the tracker builds when a Word WO is uploaded (same rows as
    the Word picking table) and what its packing calculator parses back."""
    rows = [f"{str(line.get('item') or '').strip()}x{_qty(line)}" for line in order.items or []
            if _qty(line) > 0 and str(line.get('item') or '').strip()]
    return with_end_marker('|'.join(rows))


def first_line(order):
    return (order.items or [{}])[0]


def form_defaults(entry, order, approval=None):
    """Map the WO to the tracker's POST field names.

    WorkOrder # = NTA Order ID; Customer, Lead time copied from the WO; Product model and
    chassis serials come from the WO's first part-number line.
    """
    first = first_line(order)
    serials = dict.fromkeys(str(s).strip() for s in first.get('serials') or [] if str(s).strip())
    return dict(
        wo=order.sales_order or '', customers=order.customer or '',
        pn=str(first.get('item') or '').strip(), csn='\n'.join(serials), ldtime=wo_lead_time(approval),
        cputype=entry['cpu'] or '', memorysize=entry['memory'] or '', gpu=entry['gpu'] or '',
        disksize=entry['disk'] or '', osinstall=entry['installation_os_name'] or '',
        doc_items=doc_items_from_wo(order), operator='',
        withwifi=entry['including_wifi'], withcan=entry['including_can'], withfg5g=entry['including_4g5g'],
        withSIM=False, ospreinstalled=entry['os_preinstalled'], osactivation=entry['os_activation'],
        diskpreinstalled=entry['disk_preinstalled'],
        cpuinstall=entry['cpu_installation'], memoryinstall=entry['memory_installation'],
        gpuinstall=entry['gpu_installation'], wifiinstall=entry['wifi_installation'],
        caninstall=entry['can_installation'], mezioinstall=entry['mezio_installation'],
        fg5ginstall=entry['cellular_installation'], packgo=False)


END_OF_PARTS = 'End of Part'


def with_end_marker(doc_items):
    """Parts list ending with exactly one '|End of Part' (the tracker needs this marker)."""
    parts = [p.strip() for p in str(doc_items or '').split('|') if p.strip()]
    parts = [p for p in parts if p.casefold() != END_OF_PARTS.casefold()]
    return '|'.join(parts + [END_OF_PARTS])


def form_values(form):
    values = {name: form.get(name, '').strip() for name in TEXT_FIELDS}
    values['csn'] = form.get('csn', '')
    values['doc_items'] = with_end_marker(values['doc_items'])
    values.update({name: form.get(name) == 'on' for name in BOOL_FIELDS})
    return values


def build_payload(values):
    """Return (payload, errors). Errors use the tracker's {field: [messages]} shape."""
    errors = {}
    serials = list(dict.fromkeys(s.strip() for s in values['csn'].splitlines() if s.strip()))
    for name in ('wo', 'customers', 'pn'):
        if not values[name]:
            errors.setdefault(name, []).append(f'Please input {LABELS[name]}')
    if not serials:
        errors.setdefault('csn', []).append('Please input at least one chassis serial number')
    if ',' in values['pn']:
        errors.setdefault('pn', []).append('Only one product model per push. Split this WO by model.')
    if values['cpuinstall'] and not values['cputype']:
        errors.setdefault('cputype', []).append('Please input CPU type')
    if values['memoryinstall'] and not values['memorysize']:
        errors.setdefault('memorysize', []).append('Please input memory size')
    for name, limit in MAX_LENGTH.items():
        if len(values[name]) > limit:
            errors.setdefault(name, []).append(f'At most {limit} characters ({len(values[name])} now)')
    if values['ldtime']:
        try:
            date.fromisoformat(values['ldtime'])
        except ValueError:
            errors.setdefault('ldtime', []).append('Use YYYY-MM-DD')
    payload = {name: values[name] for name in TEXT_FIELDS if values[name]}  # blanks are left out, not null
    payload['csn'] = serials
    payload.update({name: values[name] for name in BOOL_FIELDS})
    return payload, errors


def env_login():
    """(email, password) from .env, or None when not both are set."""
    email, password = os.getenv('TRACKER_EMAIL', '').strip(), os.getenv('TRACKER_PASSWORD', '')
    return (email, password) if email and password else None


def send(payload, email, password, timeout=20):
    """POST to the tracker. Returns (status, json body or None)."""
    token = base64.b64encode(f'{email}:{password}'.encode('utf-8')).decode('ascii')
    req = urllib.request.Request(tracker_url(), data=json.dumps(payload).encode('utf-8'), method='POST',
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                                          'Authorization': f'Basic {token}'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        body = json.loads(raw.decode('utf-8')) if raw else None
    except ValueError:
        body = None
    return status, body if isinstance(body, dict) else None


def _csrf_token():
    return session.setdefault('planning_csrf', str(uuid4()))


def register_tracker_push(bp):
    register_tracker_models(bp, env_login)
    register_customized_check(bp, env_login)

    @bp.route('/generated/wo/<wo_id>/tracker', methods=['GET', 'POST'])
    def push_to_tracker(wo_id):
        order = db.session.get(SalesOrder, wo_id)
        if order is None or order.record_source != 'mes':
            abort(404)
        approval = db.session.get(ApprovedSO, order.sales_order)
        entry = tracker_entry(order, approval)
        # Product model, serials and lead time are copied from the WO, so the feed's guesses about
        # them do not apply here.
        entry['warnings'] = [w for w in entry['warnings'] if not w.startswith(
            ('No system unit', 'WO contains more than one system', 'Ship date'))
            and 'chassis serial' not in w]
        values, errors, status = form_defaults(entry, order, approval), {}, 200
        login = env_login()
        if request.method == 'POST':
            from .planning_routes import _csrf_valid
            if not _csrf_valid():
                abort(403)
            values = form_values(request.form)
            payload, errors = build_payload(values)
            if not login:
                flash('Push is disabled: set TRACKER_EMAIL and TRACKER_PASSWORD in .env, then restart MES.',
                      'danger')
                status = 503
            elif errors:
                flash('Fix the marked fields. Nothing was sent to the tracker.', 'danger')
                status = 400
            else:
                try:
                    code, body = send(payload, *login)
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    current_app.logger.warning('Tracker push failed: %s', exc)
                    flash('Could not reach the WorkOrder Tracker. If the push timed out, check the tracker '
                          'before pushing again (duplicates are refused, not created twice).', 'danger')
                    code, body, status = None, None, 502
                body = body or {}
                if code == 201:
                    created = body.get('workorders') or []
                    flash(f"{body.get('message') or 'Work orders created.'} "
                          f"Tracker IDs: {', '.join(str(w.get('id')) for w in created) or '—'}", 'success')
                    return redirect(url_for('main.generated_detail', wo_id=order.id))
                if code == 400:
                    errors = {k: v if isinstance(v, list) else [str(v)] for k, v in (body.get('errors') or {}).items()}
                    flash(body.get('message') or 'Tracker validation failed. No work order was created.', 'danger')
                    status = 400
                elif code == 401:
                    flash('The tracker refused the login (wrong email/password or disabled account). Check '
                          'TRACKER_EMAIL / TRACKER_PASSWORD in .env. No work order was created.', 'danger')
                    status = 400
                elif code is not None:
                    flash(f"Tracker error {code}: {body.get('message') or 'no details'}. No work order was created.",
                          'danger')
                    status = 502
        known = set(TEXT_FIELDS) | set(BOOL_FIELDS) | {'csn'}
        return render_template('tracker_push.html', order=order, entry=entry, v=values, errors=errors,
                               other_errors={k: m for k, m in errors.items() if k not in known},
                               labels=LABELS, check_fields=CHECK_FIELDS, install_fields=INSTALL_FIELDS,
                               login_configured=bool(login), csrf_token=_csrf_token(), tracker_url=tracker_url()), status
