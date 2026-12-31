// Product model (PN) suggestions on the Push to Tracker form.
// Loads the tracker's product list (incl. customized models) from /tracker/models, fills the
// <datalist> for type-ahead, and recommends close matches when the PN is not in the list.
(function () {
  var box = document.querySelector('[data-pn-picker]');
  if (!box) return;
  var input = box.querySelector('input');
  var list = box.querySelector('datalist');
  var hint = box.querySelector('[role=status]');
  var picks = box.querySelector('.pn-suggestions');
  var models = [];
  var byKey = {};

  function key(s) { return String(s || '').trim().toLowerCase(); }
  function squash(s) { return key(s).replace(/[^a-z0-9]/g, ''); }
  function tokens(s) { return key(s).split(/[^a-z0-9]+/).filter(Boolean); }

  function describe(m) {
    if (!m.customized) return 'Standard model in the tracker product list.';
    var parts = ['Customized model'];
    if (m.bios) parts.push('BIOS ' + m.bios);
    if (m.mb_prefix) parts.push('MB ' + m.mb_prefix);
    parts.push(m.sop ? 'SOP ' + m.sop : 'No SOP file yet');
    if (m.flags) parts.push('Check: ' + m.flags);
    return parts.join(' · ');
  }

  // Higher score = better match. Customized models win ties, because a WO PN that is close
  // to a customized model usually means that customized build.
  function recommend(value, limit) {
    var q = squash(value), qt = tokens(value);
    if (!q) return [];
    var scored = [];
    models.forEach(function (m) {
      var s = squash(m.pn), score = 0;
      if (s.indexOf(q) === 0) score = 4;              // typed text is the start of a model
      else if (q.indexOf(s) === 0 && s.length >= 4) score = 1; // model is the base of typed text
      else if (s.indexOf(q) > 0) score = 2;
      else {
        var mt = tokens(m.pn), shared = qt.filter(function (t) { return t.length > 1 && mt.indexOf(t) >= 0; });
        if (shared.length >= 2 || (shared.length === 1 && qt.length === 1)) score = shared.length / Math.max(qt.length, mt.length);
      }
      if (score > 0) scored.push({ m: m, score: score + (m.customized ? 0.5 : 0) });
    });
    scored.sort(function (a, b) { return b.score - a.score || a.m.pn.length - b.m.pn.length; });
    return scored.slice(0, limit).map(function (x) { return x.m; });
  }

  function showPicks(items) {
    picks.textContent = '';
    picks.hidden = !items.length;
    items.forEach(function (m) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn btn-sm ' + (m.customized ? 'btn-outline-primary' : 'btn-outline-secondary') + ' me-1 mb-1';
      b.textContent = m.pn;
      b.title = describe(m);
      b.addEventListener('click', function () { input.value = m.pn; update(); input.focus(); });
      picks.appendChild(b);
    });
  }

  function update() {
    if (!models.length) return;
    var value = input.value.trim();
    var exact = byKey[key(value)];
    if (!value) { hint.textContent = 'Start typing to see tracker models.'; showPicks([]); return; }
    if (exact && exact.pn === value) {
      // A standard base model may have customized builds (e.g. Nuvo-9002E -> Nuvo-9002E-IFCN-CF1).
      var variants = exact.customized ? [] : models.filter(function (m) {
        return m.customized && squash(m.pn).indexOf(squash(value)) === 0 && m !== exact;
      }).slice(0, 6);
      hint.textContent = describe(exact) + (variants.length ? ' Customized versions of this model:' : '');
      showPicks(variants);
      return;
    }
    if (exact) {
      hint.textContent = 'The tracker spells this model "' + exact.pn + '". Click it to use that spelling.';
      showPicks([exact]);
      return;
    }
    var rec = recommend(value, 4);
    hint.textContent = 'Not in the tracker product list, so the tracker will refuse this PN unless Pack & Go is on.' +
      (rec.length ? ' Recommended models:' : '');
    showPicks(rec);
  }

  fetch(box.getAttribute('data-models-url'), { headers: { Accept: 'application/json' } })
    .then(function (r) { return r.json(); })
    .then(function (data) {
      models = data.models || [];
      models.forEach(function (m) {
        byKey[key(m.pn)] = m;
        var o = document.createElement('option');
        o.value = m.pn;
        if (m.customized) o.label = 'Customized' + (m.sop ? ' · ' + m.sop : '');
        list.appendChild(o);
      });
      if (!models.length) { hint.textContent = data.error || 'No tracker models loaded.'; return; }
      update();
      if (data.error) hint.textContent += ' (Using the last loaded list: ' + data.error + ')';
    })
    .catch(function () { hint.textContent = 'Could not load tracker models. You can still type the PN.'; });

  input.addEventListener('input', update);
  input.addEventListener('change', update);

  // ---- Customized SOP reminder (tracker history for this customer + product) ----
  var card = document.getElementById('customized-check');
  if (!card) return;
  var check = null;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function usePn(pn) { input.value = pn; update(); renderCheck(); input.focus(); }

  function matchRow(m) {
    var row = el('div', 'customized-match py-2');
    var head = el('div', 'd-flex flex-wrap align-items-center gap-2');
    head.appendChild(el('strong', 'font-monospace', m.pn));
    if (key(input.value) === key(m.pn)) head.appendChild(el('span', 'badge text-bg-success', 'In use'));
    else {
      var b = el('button', 'btn btn-sm btn-primary', 'Use this model');
      b.type = 'button';
      b.addEventListener('click', function () { usePn(m.pn); });
      head.appendChild(b);
    }
    row.appendChild(head);
    var facts = [m.sop ? 'SOP ' + m.sop : 'No SOP file listed'];
    if (m.bios) facts.push('BIOS ' + m.bios);
    if (m.mb_prefix) facts.push('MB ' + m.mb_prefix);
    if (m.flags) facts.push('Check: ' + m.flags);
    row.appendChild(el('div', 'small', facts.join(' · ')));
    var used = m.level === 'same_so' ? 'Already pushed for this SO. ' : '';
    used += 'Used on ' + m.count + ' tracker WO' + (m.count === 1 ? '' : 's') + ', last ' + m.last_wo;
    if (m.base_items && m.base_items.length) used += ' · MES item: ' + m.base_items.join(', ');
    used += ' · Customer: ' + m.customers.join(' / ');
    row.appendChild(el('div', 'small text-body-secondary', used));
    return row;
  }

  function renderCheck() {
    var data = check;
    if (!data) return;
    card.textContent = '';
    if (data.status !== 'ready') { card.appendChild(el('div', 'data-note', data.message)); return; }
    var strong = data.matches.filter(function (m) { return m.level !== 'customer'; });
    var other = data.matches.filter(function (m) { return m.level === 'customer'; });
    var source = 'Tracker history: ' + data.history_size + ' WOs, updated ' + data.synced_at +
      (data.refreshing ? ' (refreshing now)' : '') + '.';
    if (strong.length) {
      var chosen = strong.some(function (m) { return key(m.pn) === key(input.value); });
      var box = el('div', 'alert mb-0 ' + (chosen ? 'alert-success' : 'alert-warning'));
      box.appendChild(el('strong', null, chosen ? 'Customized model selected.' : 'Customized SOP reminder:'));
      box.appendChild(document.createTextNode(' ' + (data.customer || 'This customer') +
        ' got a customized model for ' + (data.items[0] || 'this product') + ' before. ' +
        (strong.length > 1 ? 'Most recent first; pick the one that matches this configuration.' :
          'Check that this WO uses it.')));
      strong.slice(0, 5).forEach(function (m) { box.appendChild(matchRow(m)); });
      box.appendChild(el('div', 'small text-body-secondary mt-1', source));
      card.appendChild(box);
      return;
    }
    if (other.length) {
      var info = el('div', 'alert alert-info mb-0');
      info.appendChild(el('strong', null, 'Check for customized SOP: '));
      info.appendChild(document.createTextNode((data.customer || 'This customer') +
        ' has customized models for other products: ' + other.slice(0, 6).map(function (m) { return m.pn; }).join(', ') +
        '. None matches ' + (data.items[0] || 'this product') + ', so the standard model is probably right.'));
      info.appendChild(el('div', 'small text-body-secondary mt-1', source));
      card.appendChild(info);
      return;
    }
    card.appendChild(el('div', 'data-note', 'No customized model found for ' + (data.customer || 'this customer') +
      ' and ' + (data.items[0] || 'this product') + ' in tracker history. ' + source));
  }

  function loadCheck() {
    fetch(card.getAttribute('data-url'), { headers: { Accept: 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        check = data;
        renderCheck();
        if (data.status === 'building') setTimeout(loadCheck, 15000);
      })
      .catch(function () {
        card.textContent = '';
        card.appendChild(el('div', 'data-note', 'Could not check tracker history for customized models.'));
      });
  }

  input.addEventListener('input', renderCheck);
  loadCheck();
})();
