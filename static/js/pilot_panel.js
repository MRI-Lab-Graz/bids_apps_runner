/**
 * Pilot gate panel: pick a pilot subject, run it, verify, or waive; gates the
 * cohort Submit button (server contract: gui/gui_cohort_routes.py
 * /cohort/pilot_*). Classic script (global initPilotPanel).
 *
 *   const p = initPilotPanel({ containerId, getParams, fetchJson, onState,
 *                              onJobStarted });
 *   fetchJson(url, init) -> parsed JSON; throws Error (with .status/.data)
 *   when the response is not ok.
 *
 * Returns { refresh, renderState, loadCandidates, submitAllowed, runPilot,
 *           verify, waive, updateSubmitGate, startPolling, stopPolling }.
 */
(function (global) {
  'use strict';

  var BADGE = {
    not_run: 'bg-secondary', running: 'bg-warning text-dark', failed: 'bg-danger',
    needs_verify: 'bg-warning text-dark', done: 'bg-success', stale: 'bg-danger', waived: 'bg-info text-dark',
  };

  function esc(v) { return global.escapeHtml(String(v == null ? '' : v)); }

  function initPilotPanel(opts) {
    var container = document.getElementById(opts.containerId);
    var state = null;          // last accepted state object (null = unknown)
    var lastName = null;       // last state name, for change detection
    var cands = { subjects: [], single_session: [], existing_pilot: null };
    var pending = 0;
    var timer = null;
    var submitTitle = null;
    var seq = 0;
    var ownerKey = null;

    container.innerHTML =
      '<div class="d-flex gap-2 align-items-center mb-1">' +
        '<input type="text" class="form-control form-control-sm" id="pilotSubject" list="pilotCandidates" placeholder="pilot subject (sub-XX)" style="max-width:16rem">' +
        '<datalist id="pilotCandidates"></datalist>' +
        '<button type="button" class="btn btn-outline-secondary btn-sm" id="pilotRandomBtn">Random</button>' +
        '<button type="button" class="btn btn-outline-primary btn-sm" id="pilotRunBtn">Run pilot</button>' +
        '<button type="button" class="btn btn-outline-info btn-sm" id="pilotStatusBtn" hidden>Pilot status</button>' +
      '</div>' +
      '<div id="pilotNote" class="small text-muted mb-1"></div>' +
      '<div id="pilotStateLine" class="small mb-1"></div>' +
      '<div class="d-flex gap-2 mb-1">' +
        '<button type="button" class="btn btn-warning btn-sm" id="pilotVerifyBtn" hidden>Verify now</button>' +
        '<button type="button" class="btn btn-link btn-sm p-0" id="pilotWaiveBtn">Pilot not needed for this config</button>' +
      '</div>' +
      '<div id="pilotError" class="small text-danger"></div>';

    function el(id) { return document.getElementById(id); }

    function query() {
      var p = {};
      try { p = (typeof opts.getParams === 'function' ? opts.getParams() : {}) || {}; } catch (e) { p = {}; }
      var q = new URLSearchParams();
      Object.keys(p).forEach(function (k) { if (p[k]) q.set(k, p[k]); });
      return { params: p, qs: q.toString() };
    }

    function keyOf(p) { return String(p.project_id || '') + '|' + String(p.pipeline_id || ''); }

    // State/candidates belong to ownerKey; when the host's params differ,
    // drop everything (Submit disabled) and refetch for the new project.
    function syncParams() {
      var q = query();
      var k = keyOf(q.params);
      if (ownerKey === null) { ownerKey = k; return; }
      if (k === ownerKey) return;
      ownerKey = k;
      seq++;
      cands = { subjects: [], single_session: [], existing_pilot: null };
      el('pilotSubject').value = '';
      el('pilotCandidates').innerHTML = '';
      el('pilotNote').textContent = '';
      showError('');
      renderState(null);
      updateRunBtn();
      if (q.params.project_id) { refresh(); loadCandidates(); }
    }

    function busy() {
      try { return typeof opts.isBusy === 'function' && !!opts.isBusy(); } catch (e) { return false; }
    }

    function isStale(req) {
      var cur = query().params;
      return String(req.project_id || '') !== String(cur.project_id || '') ||
        String(req.pipeline_id || '') !== String(cur.pipeline_id || '');
    }

    function showError(msg) { el('pilotError').innerHTML = msg ? esc(msg) : ''; }

    function submitAllowed(s) { return !!s && (s.state === 'done' || s.state === 'waived'); }

    function updateSubmitGate() {
      syncParams();
      updateRunBtn();
      var btn = document.getElementById('cohortSubmitBtn');
      if (!btn) return;
      if (submitTitle === null) submitTitle = btn.title || '';
      var dry = document.getElementById('cohortDryRun');
      var allowed = submitAllowed(state) || !!(dry && dry.checked);
      var b = busy();
      btn.disabled = !allowed || b;
      btn.title = b ? 'A cohort job is running' : allowed ? submitTitle : (state ? (state.detail || 'Pilot gate: ' + state.state) : 'Pilot state unknown');
    }

    function updateRunBtn() {
      var btn = el('pilotRunBtn');
      var empty = !el('pilotSubject').value.trim();
      var running = !!state && state.state === 'running';
      var b = busy();
      btn.disabled = empty || running || b;
      btn.title = empty ? 'Enter a pilot subject (no candidates available)'
        : running ? 'The pilot is still running' : b ? 'Another cohort job is in progress' : '';
      el('pilotStatusBtn').hidden = !(state && state.state !== 'not_run');
      el('pilotStatusBtn').disabled = b;
    }

    function renderState(s) {
      state = s;
      var name = s && s.state;
      if (s) {
        el('pilotStateLine').innerHTML =
          'Pilot: <span class="badge ' + (BADGE[name] || 'bg-secondary') + '">' + esc(name) + '</span>' +
          (s.subject ? ' ' + esc(s.subject) : '') + (s.detail ? ' <span class="text-muted">' + esc(s.detail) + '</span>' : '');
      } else {
        el('pilotStateLine').innerHTML = '';
      }
      el('pilotVerifyBtn').hidden = name !== 'needs_verify';
      updateSubmitGate();
      if (name !== lastName) {
        lastName = name;
        if (typeof opts.onState === 'function') opts.onState(s);
        if (global.stepBar && typeof global.stepBar.refresh === 'function') global.stepBar.refresh();
      }
    }

    async function refresh() {
      var q = query();
      var req = Object.assign({}, q.params);
      var mine = ++seq;
      pending++;
      try {
        var s = await opts.fetchJson('/cohort/pilot_state?' + q.qs);
        if (isStale(req) || mine !== seq) return;
        showError('');
        renderState(s);
      } catch (e) {
        if (isStale(req) || mine !== seq) return;
        showError('Pilot state unavailable: ' + (e && e.message ? e.message : e));
        renderState(null);
      } finally {
        pending--;
      }
    }

    function pick(exclude) {
      var ids = cands.subjects.map(function (x) { return x.id; });
      var pool = ids.filter(function (i) { return i !== exclude; });
      if (!pool.length) pool = ids;
      return pool.length ? pool[Math.floor(Math.random() * pool.length)] : '';
    }

    async function loadCandidates() {
      var q = query();
      var req = Object.assign({}, q.params);
      try {
        var c = await opts.fetchJson('/cohort/pilot_candidates?' + q.qs);
        if (isStale(req)) return;
        cands = { subjects: c.subjects || [], single_session: c.single_session || [], existing_pilot: c.existing_pilot || null };
      } catch (e) {
        if (isStale(req)) return;
        showError('Pilot candidates unavailable: ' + (e && e.message ? e.message : e));
        cands = { subjects: [], single_session: [], existing_pilot: null };
      }
      el('pilotCandidates').innerHTML = cands.subjects.map(function (x) {
        return '<option value="' + esc(x.id) + '" label="' + esc(x.id + ' (' + x.sessions + ' session' + (x.sessions === 1 ? '' : 's') + ')') + '"></option>';
      }).join('');
      var notes = [];
      if (cands.single_session.length) notes.push('Single-session subjects (informational): ' + cands.single_session.join(', '));
      if (cands.existing_pilot) notes.push('Existing pilot: ' + cands.existing_pilot);
      el('pilotNote').textContent = notes.join(' | ');
      var input = el('pilotSubject');
      if (!input.value.trim()) input.value = pick('');
      updateRunBtn();
    }

    async function post(url, body, q) {
      q = q || query();
      return opts.fetchJson(url + (body ? '' : '?' + q.qs), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || { project_id: q.params.project_id, pipeline_id: q.params.pipeline_id }),
      });
    }

    function mayRun() {
      return typeof opts.canRun !== 'function' || !!opts.canRun();
    }

    async function runPilot() {
      if (!mayRun()) return;
      var subject = el('pilotSubject').value.trim();
      if (!subject) { showError('Choose a pilot subject first.'); return; }
      if (busy() || (state && state.state === 'running')) { showError('A pilot or cohort job is already in progress.'); return; }
      if (cands.existing_pilot && cands.existing_pilot !== subject &&
          !global.confirm('A pilot already exists for ' + cands.existing_pilot + '. Running ' + subject + ' will overwrite it. Continue?')) return;
      var q = query();
      var note = '';
      el('pilotRunBtn').disabled = true;
      try {
        var r = await post('/cohort/run', { command: 'submit', pilot: true, pilot_subject: subject, project_id: q.params.project_id, pipeline_id: q.params.pipeline_id });
        note = r && r.warning ? r.warning : (r && r.pilot_marker === false ? 'Pilot marker was not written; the gate cannot be satisfied by this run.' : '');
        if (typeof opts.onJobStarted === 'function') opts.onJobStarted(r, 'pilot');   // label only; the server command is submit
      } catch (e) {
        note = 'Run pilot failed: ' + (e && e.message ? e.message : e);
      } finally {
        updateRunBtn();
      }
      await refresh();
      await loadCandidates();
      if (note) showError(note);
    }

    async function pilotStatus() {
      var q = query();
      try {
        var r = await post('/cohort/run', { command: 'status', pilot: true, project_id: q.params.project_id, pipeline_id: q.params.pipeline_id }, q);
        if (typeof opts.onJobStarted === 'function') opts.onJobStarted(r, 'status');
      } catch (e) {
        showError('Pilot status failed: ' + (e && e.message ? e.message : e));
      }
      updateRunBtn();
    }

    async function verify() {
      var q = query();
      var req = Object.assign({}, q.params);
      el('pilotVerifyBtn').disabled = true;
      try {
        var s = await post('/cohort/pilot_verify', null, q);
        if (isStale(req)) return;
        showError('');
        renderState(s);
      } catch (e) {
        if (isStale(req)) return;
        showError('Verify failed: ' + (e && e.message ? e.message : e) + (e && e.status === 502 ? ' (you can retry)' : ''));
      } finally {
        el('pilotVerifyBtn').disabled = false;
      }
    }

    async function waive() {
      if (!mayRun()) return;
      var q = query();
      var req = Object.assign({}, q.params);
      if (!global.confirm('Skip the pilot for this config? Submit will be allowed until settings change.')) return;
      try {
        var s = await post('/cohort/pilot_waive', null, q);
        if (isStale(req)) return;
        showError('');
        renderState(s);
      } catch (e) {
        if (isStale(req)) return;
        showError('Waive failed: ' + (e && e.message ? e.message : e));
      }
    }

    function tick() {
      syncParams();
      if (pending > 0 || (typeof document !== 'undefined' && document.hidden)) return;
      refresh();
    }
    function startPolling(ms) { stopPolling(); timer = setInterval(tick, ms || 20000); }
    function stopPolling() { if (timer) { clearInterval(timer); timer = null; } }

    el('pilotRandomBtn').addEventListener('click', function () {
      el('pilotSubject').value = pick(el('pilotSubject').value.trim());
      updateRunBtn();
    });
    el('pilotSubject').addEventListener('input', updateRunBtn);
    el('pilotRunBtn').addEventListener('click', runPilot);
    el('pilotStatusBtn').addEventListener('click', pilotStatus);
    el('pilotVerifyBtn').addEventListener('click', verify);
    el('pilotWaiveBtn').addEventListener('click', waive);
    var dry = document.getElementById('cohortDryRun');
    if (dry) dry.addEventListener('change', updateSubmitGate);
    updateRunBtn();
    updateSubmitGate();

    return {
      refresh: refresh, renderState: renderState, loadCandidates: loadCandidates, submitAllowed: submitAllowed,
      runPilot: runPilot, pilotStatus: pilotStatus, paramsChanged: syncParams, verify: verify, waive: waive, updateSubmitGate: updateSubmitGate,
      startPolling: startPolling, stopPolling: stopPolling,
    };
  }

  global.initPilotPanel = initPilotPanel;
})(window);
