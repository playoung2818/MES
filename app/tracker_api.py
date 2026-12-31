"""Read-only feed of saved WOs for the WorkOrder Tracker (one tracker entry per WO).

The tracker form wants one configuration per WO: a product model, the chassis
serials, CPU/Memory/GPU/Disk/OS and installation flags. MES stores item lines with
pooled serials, so the configuration is derived from part numbers here. Nothing
is written; no tables are created. Requests need ``X-API-Key: $TRACKER_API_KEY``.
"""
import hmac
import os
import re
from datetime import date, datetime
from flask import abort, jsonify, request
from .models import db, SalesOrder, ApprovedSO
from .serial_pruner import _is_na
from .so_workflow import production_item

SYSTEM_PREFIXES = ('nuvo-', 'nuvis-', 'poc-', 'nru-', 'semil-', 'csm-', 'flyc-')
NOT_A_MODULE = ('cbl', 'ant-', 'dtc-', 'dust cover')  # cables/antennas/dust caps
GPU_VENDORS = {'nvidia', 'pny', 'msi', 'oc', 'a', 'lp', 'industrial'}


def _norm(name):
    return str(name or '').strip()


def _is_module(name):
    return not name.casefold().startswith(NOT_A_MODULE)


def classify(name):
    """Return the tracker category for a part number, or None."""
    n = _norm(name)
    low = n.casefold()
    if low.startswith(SYSTEM_PREFIXES):
        return 'system'
    # Jetson modules count as the CPU, also when stocked as a GC- part (GC-Jetson-NX16G-Orin-Nvidia).
    if re.match(r'(i[3579]-\d{4}|core ultra \d|e-\d{4}|xeon|(gc-)?jetson)', low):
        return 'cpu'
    if re.match(r'ddr\d-\d+gb', low):
        return 'memory'
    if low.startswith('gc-'):
        return 'gpu'
    if re.search(r'(^|[-.])(ssd|hdd)-', low):
        return 'disk'
    if re.match(r'(win\d|windows|ubuntu|linux)', low):
        return 'os'
    if low.startswith('mezio-'):
        return 'mezio'
    if not _is_module(n):
        return None
    if 'wifi' in low:
        return 'wifi'
    if re.search(r'(^|[-_])\d*p?can($|[-_])', low):
        return 'can'
    if re.search(r'(^|[-_.])(lte|4g|5g)($|[-_])', low):
        return 'cellular'
    return None


def gpu_label(name):
    parts = _norm(name).split('-')[1:]
    while len(parts) > 1 and (parts[-1].casefold() in GPU_VENDORS or parts[-1].isdigit()):
        parts.pop()
    return '-'.join(parts) or _norm(name)


def cpu_label(name):
    """CPU name for the tracker; Jetson GC- parts drop the GC- prefix and vendor suffix."""
    n = _norm(name)
    if not n.casefold().startswith('gc-'):
        return n
    return re.sub(r'-nvidia$', '', n[3:], flags=re.I)  # keeps e.g. -INDUSTRIAL (a different module)


def disk_label(name):
    low = _norm(name).casefold()
    size = re.search(r'-(\d+)(g|t)b?(?=-|$)', low)
    size = size.group(1) + size.group(2).upper() + 'B' if size else ''
    if 'hdd' in low:
        kind = 'HDD'
    elif low.startswith('m.2') and re.search(r'pcie|nvme|-p\d\d', low):
        kind = 'NVME'
    else:
        kind = 'SSD'
    return kind + size


def memory_label(name):
    return re.match(r'ddr\d-(\d+gb)', _norm(name).casefold()).group(1).upper()


def _preinstalled(item):
    serials = [s for s in item.get('serials') or [] if str(s).strip()]
    note = str(item.get('notes') or '').casefold().replace('-', '').replace(' ', '')
    return 'preinstall' in note or (bool(serials) and all(_is_na(s) for s in serials))


def _real_serials(item):
    return [s for s in item.get('serials') or [] if str(s).strip() and not _is_na(s)]


def _placeholder(value):
    return (value.month, value.day) in ((7, 4), (12, 31))


def _lead_time(approval, warnings):
    raw = ((approval.metadata_fields or {}).get('ship_date') if approval else None) or ''
    try:
        value = date.fromisoformat(str(raw)[:10])
    except ValueError:
        if raw:
            warnings.append(f'Unreadable ship date: {raw}')
        return None
    if _placeholder(value):
        warnings.append(f'Ship date {value.isoformat()} is a placeholder; lead time left blank.')
        return None
    return value


def _per_unit(label, qty, units, warnings):
    """Format a component as LABELxN where N is the per-unit count, e.g. 16GBX2."""
    if units and qty % units == 0:
        return f'{label}X{qty // units}'
    if not units:  # accessory-only WO; already warned that no system unit exists
        return f'{label}X{qty}'
    warnings.append(f'{label}: quantity {qty} does not divide evenly across {units} unit(s); total shown.')
    return f'{label}X{qty}(total)'


def tracker_entry(order, approval=None):
    warnings = []
    items = [i for i in order.items or [] if production_item(i) and int(i.get('quantity') or 0) > 0]
    groups = {}
    for item in items:
        groups.setdefault(classify(item.get('item')), []).append(item)

    systems = groups.get('system', [])
    units = sum(int(i['quantity']) for i in systems)
    if not systems:
        warnings.append('No system unit found (Nuvo/POC/NRU/SEMIL...); product model left blank.')
    elif len({_norm(i['item']).casefold() for i in systems}) > 1:
        warnings.append('WO contains more than one system model.')
    chassis = sorted({s for i in systems for s in _real_serials(i)})
    if systems and len(chassis) != units:
        warnings.append(f'{units} system unit(s) but {len(chassis)} chassis serial(s).')

    def joined(category, label):
        # Different part numbers with the same label (e.g. two 2TB NVMe SKUs) are combined.
        qty_by_label = {}
        for i in groups.get(category, []):
            key = label(i['item'])
            qty_by_label[key] = qty_by_label.get(key, 0) + int(i['quantity'])
        return ' '.join(_per_unit(key, qty, units, warnings) for key, qty in qty_by_label.items()) or None

    def present(category):
        return bool(groups.get(category))

    def install(category):
        # Tracker semantics: checked = needs installing, unchecked = preinstalled.
        lines = groups.get(category, [])
        return bool(lines) and not all(_preinstalled(i) for i in lines)

    cpus = groups.get('cpu', [])
    os_lines = groups.get('os', [])
    disks = groups.get('disk', [])
    gpu = joined('gpu', gpu_label)
    disk = joined('disk', disk_label)

    entry = dict(
        workorder_number=order.document_number,
        sales_order=order.sales_order,
        release_number=order.release_number,
        customer_name=order.customer,
        customer_po=order.customer_po,
        product_model=', '.join(dict.fromkeys(_norm(i['item']) for i in systems)) or None,
        unit_quantity=units,
        chassis_serial_numbers=chassis,
        chassis_serial_number=', '.join(chassis) or None,
        cpu=', '.join(dict.fromkeys(cpu_label(i['item']) for i in cpus)) or None,
        memory=joined('memory', memory_label),
        gpu=gpu,
        disk=disk,
        installation_os_name=', '.join(dict.fromkeys(_norm(i['item']) for i in os_lines)) or None,
        including_wifi=present('wifi'),
        including_can=present('can'),
        including_4g5g=present('cellular'),
        os_activation=any(_real_serials(i) for i in os_lines),
        os_preinstalled=bool(os_lines) and all(_preinstalled(i) for i in os_lines),
        disk_preinstalled=bool(disks) and all(_preinstalled(i) for i in disks),
        cpu_installation=install('cpu'),
        memory_installation=install('memory'),
        gpu_installation=install('gpu'),
        wifi_installation=install('wifi'),
        can_installation=install('can'),
        mezio_installation=install('mezio'),
        cellular_installation=install('cellular'),
    )
    tags = [f'GPU-{gpu_label(i["item"])}' for i in groups.get('gpu', [])]
    tags += [disk_label(i['item']) for i in disks]
    tags += [flag for flag, on in (('WIFI', entry['including_wifi']), ('CAN', entry['including_can']),
                                   ('4G5G', entry['including_4g5g'])) if on]
    lead = _lead_time(approval, warnings)
    entry.update(
        tags='|'.join(dict.fromkeys(tags)) or None,
        lead_time=lead.isoformat() if lead else None,
        lead_time_display=lead.strftime('%m/%d/%Y') if lead else None,
        is_manual=order.is_manual,
        is_shipped=order.is_shipped,
        generated_at=_iso(order.generated_date),
        updated_at=_iso(order.pushed_at),
        unclassified_items=[_norm(i['item']) for i in groups.get(None, [])],
        items=order.items or [],
        warnings=warnings,
    )
    return entry


def _iso(value):
    return value.isoformat() if value else None


def _authorize():
    expected = os.getenv('TRACKER_API_KEY', '')
    if not expected:
        abort(503, description='Tracker API disabled: set TRACKER_API_KEY.')
    if not hmac.compare_digest(request.headers.get('X-API-Key', ''), expected):
        abort(401)


def register_tracker_api(bp):
    @bp.get('/api/tracker/workorders/<document_number>')
    def tracker_workorder(document_number):
        _authorize()
        order = SalesOrder.mes_query().filter_by(document_number=document_number.strip()).first()
        if order is None:
            return jsonify(error='Work order not found.'), 404
        return jsonify(tracker_entry(order, db.session.get(ApprovedSO, order.sales_order)))

    @bp.get('/api/tracker/workorders')
    def tracker_workorders():
        """List WOs, newest change first. ``since`` (ISO) supports incremental polling."""
        _authorize()
        query = SalesOrder.mes_query().filter(SalesOrder.document_number.isnot(None))
        since = request.args.get('since', '').strip()
        if since:
            try:
                query = query.filter(SalesOrder.pushed_at > datetime.fromisoformat(since))
            except ValueError:
                return jsonify(error='since must be an ISO date/time, e.g. 2026-12-01T00:00:00'), 400
        if request.args.get('sales_order', '').strip():
            query = query.filter_by(sales_order=request.args['sales_order'].strip())
        try:
            limit = min(max(int(request.args.get('limit', 100)), 1), 500)
        except ValueError:
            return jsonify(error='limit must be a number.'), 400
        orders = query.order_by(SalesOrder.pushed_at.desc()).limit(limit).all()
        approvals = {a.sales_order: a for a in ApprovedSO.query.filter(
            ApprovedSO.sales_order.in_({o.sales_order for o in orders})).all()} if orders else {}
        return jsonify(schema_version=1, count=len(orders),
                       workorders=[tracker_entry(o, approvals.get(o.sales_order)) for o in orders])
