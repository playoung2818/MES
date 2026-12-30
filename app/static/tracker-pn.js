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
    var rec = recommend(value, 6);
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
})();
