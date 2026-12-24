/**
 * Run App step bar: five green/red/grey pills plus a badge on each
 * `.section-header[data-step]`, fed by step_status.js `mergeChecks`.
 * Classic script (global initStepBar); no dependency on inline-script
 * globals: the host passes the client evaluators and the fs fetcher in.
 *
 *   const bar = initStepBar({ containerId, getClientRunner, getClientHpc,
 *                             getParams, fetchFs });
 *   bar.setServer('serverLocal', {ready, checks} | null);  // null = failed
 *   bar.refresh();            // re-read clients, refetch fs
 *   bar.refreshClient();      // re-read clients only (no network)
 *   bar.startPolling(20000);  // fs tick; skipped while one is in flight
 *   bar.jumpToField('bids_folder');
 *
 * Every render passes all five sources (minus opts.skipSource) to mergeChecks; a source that has not
 * loaded or failed is ok:false so the bar is grey, never falsely green.
 */
(function (global) {
  'use strict';

  var SOURCES = ['clientRunner', 'clientHpc', 'serverLocal', 'serverCohort', 'serverFs'];
  var LABEL = { green: 'ok', red: 'blocked', grey: 'unknown' };

  function esc(v) {
    var d = document.createElement('div');
    d.textContent = String(v == null ? '' : v);
    return d.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function isHidden(el) {
    for (var n = el; n && n !== document.body; n = n.parentElement) {
      if (n.hidden || (n.style && n.style.display === 'none') || n.classList.contains('d-none')) return true;
    }
    return false;
  }

  function initStepBar(opts) {
    var container = document.getElementById(opts.containerId);
    var data = {};   // source -> {source, ok, checks}
    SOURCES.forEach(function (s) { data[s] = { source: s, ok: false, checks: [] }; });
    var generation = 0;
    var pending = 0;
    var timer = null;
    var selected = null;
    var last = null;

    function readClient(source, getter) {
      try {
        var r = typeof getter === 'function' ? getter() : null;
        var checks = Array.isArray(r) ? r : (r && r.checks);
        data[source] = Array.isArray(checks) ? { source: source, ok: true, checks: checks } : { source: source, ok: false, checks: [] };
      } catch (e) {
        console.error('step_bar.js: ' + source + ' threw', e);
        data[source] = { source: source, ok: false, checks: [] };
      }
    }

    function currentParams() {
      try { return (typeof opts.getParams === 'function' ? opts.getParams() : {}) || {}; } catch (e) { return {}; }
    }

    // True if a response requested with `req` belongs to another project/pipeline
    // than the one loaded now.
    function isStale(req) {
      if (!req) return false;
      var cur = currentParams();
      if (String(req.project_id || '') !== String(cur.project_id || '')) return true;
      return !!req.pipeline_id && String(req.pipeline_id) !== String(cur.pipeline_id || '');
    }

    function greyServers() {
      ['serverLocal', 'serverCohort', 'serverFs'].forEach(function (s) {
        data[s] = { source: s, ok: false, checks: [] };
      });
      generation++;   // in-flight fs responses are now stale
    }

    // Call when a project load starts: server data is for the old project.
    function projectChanged() {
      greyServers();
      lastKey = keyNow();
      render();
    }

    var lastKey = null;
    function keyNow() {
      var cur = currentParams();
      return (cur.project_id || '') + '|' + (cur.pipeline_id || '');
    }
    function syncProject() {
      var key = keyNow();
      if (lastKey !== null && key !== lastKey) greyServers();
      lastKey = key;
    }

    function setServer(source, payload, reqParams) {
      syncProject();
      if (isStale(reqParams)) return;
      data[source] = payload && Array.isArray(payload.checks)
        ? { source: source, ok: true, checks: payload.checks }
        : { source: source, ok: false, checks: [] };
      render();
    }

    function render() {
      var used = SOURCES.filter(function (s) { return !(opts.skipSource && opts.skipSource(s)); });
      last = global.mergeChecks(used.map(function (s) { return data[s]; }));
      renderHeaders(last.steps);
      if (!container) return;
      if (selected == null) {
        var first = last.steps.filter(function (s) { return s.state !== 'green'; })[0];
        selected = first ? first.id : null;
      }
      var pills = last.steps.map(function (s) {
        return '<button type="button" class="step-pill step-' + s.state + (s.id === selected ? ' selected' : '') +
          '" data-step="' + s.id + '" title="' + esc(s.title) + '" aria-label="' + esc('Step ' + s.id + ' ' + s.title + ': ' + LABEL[s.state] + ' (' + s.state + ')') + '">' +
          s.id + ' ' + esc(s.title) + '</button>';
      }).join('');
      var sel = last.steps.filter(function (s) { return s.id === selected; })[0];
      var items = sel ? sel.checks.filter(function (c) { return !c.ok || c.unknown; }).map(function (c) {
        var go = c.fieldId ? ' <button type="button" class="btn btn-link btn-sm p-0 step-goto" data-field="' + esc(c.fieldId) + '">go to field</button>' : '';
        var why = c.failNote || c.detail;
        return '<li>' + esc(c.label) + (c.unknown ? ' (unknown)' : '') + (why ? ' <span class="text-muted">(' + esc(why) + ')</span>' : '') + go + '</li>';
      }).join('') : '';
      container.innerHTML = '<div class="step-pills">' + pills +
        ' <button type="button" class="btn btn-outline-secondary btn-sm step-recheck">Recheck</button></div>' +
        (items ? '<ul class="step-detail small mb-0">' + items + '</ul>' : '');
    }

    function renderHeaders(steps) {
      var byId = {};
      steps.forEach(function (s) { byId[s.id] = s; });
      document.querySelectorAll('.section-header[data-step]').forEach(function (h) {
        var s = byId[Number(h.getAttribute('data-step'))];
        if (!s) return;
        h.querySelectorAll('.step-header-badge').forEach(function (b) { b.remove(); });
        var b = document.createElement('span');
        b.className = 'step-header-badge step-' + s.state;
        b.textContent = LABEL[s.state];
        b.setAttribute('aria-label', 'Step ' + s.id + ': ' + LABEL[s.state]);
        h.appendChild(b);
      });
    }

    async function fetchFsOnce(myGen) {
      var next;
      var reqParams;
      try {
        var params = currentParams();
        reqParams = Object.assign({}, params);
        var r = await opts.fetchFs(params);
        if (r && typeof r.json === 'function') {
          if (r.ok === false) throw new Error('HTTP ' + r.status);
          r = await r.json();
        }
        next = r && Array.isArray(r.checks) ? { source: 'serverFs', ok: true, checks: r.checks } : null;
      } catch (e) {
        next = null;
      }
      if (myGen !== generation || isStale(reqParams)) return;   // superseded by a newer refresh
      data.serverFs = next || { source: 'serverFs', ok: false, checks: [] };
      render();
    }

    // Cheap: re-read the client evaluators and re-render, no network.
    function refreshClient() {
      syncProject();
      readClient('clientRunner', opts.getClientRunner);
      readClient('clientHpc', opts.getClientHpc);
      render();
    }

    function refresh() {
      refreshClient();
      var myGen = ++generation;
      render();
      pending++;
      // finally: a throw from render() after the await must not leave
      // pending > 0 (that would stall fs polling forever).
      return fetchFsOnce(myGen).finally(function () { pending--; });
    }

    // Call when the active pipeline preset changes: the server-fed steps
    // belong to the old preset. Greys them now, then refreshes the readiness
    // panels and the bar; resolves when the bar's own refetch is done.
    function pipelineChanged() {
      projectChanged();
      Object.keys(bar.panels || {}).forEach(function (k) { bar.panels[k].refresh(); });
      return refresh();
    }

    function tick() {
      if (pending > 0 || (typeof document !== 'undefined' && document.hidden)) return;
      refresh().catch(function (e) { console.error('step_bar.js: poll failed', e); });
    }

    function startPolling(ms) {
      stopPolling();
      timer = setInterval(tick, ms || 20000);
    }

    function stopPolling() {
      if (timer) { clearInterval(timer); timer = null; }
    }

    function jumpToField(fieldId) {
      var el = document.getElementById(fieldId);
      if (!el || isHidden(el)) return false;
      var item = el.closest('.main-accordion-item');
      if (item) {
        item.classList.add('is-open');
        var h = item.querySelector('.main-accordion-header');
        if (h) h.setAttribute('aria-expanded', 'true');
      }
      if (el.scrollIntoView) el.scrollIntoView({ block: 'center' });
      if (el.focus) el.focus();
      return true;
    }

    if (container) {
      container.addEventListener('click', function (ev) {
        var t = ev.target.closest && ev.target.closest('button');
        if (!t) return;
        if (t.classList.contains('step-recheck')) refresh();
        else if (t.classList.contains('step-goto')) jumpToField(t.getAttribute('data-field'));
        else if (t.classList.contains('step-pill')) { selected = Number(t.getAttribute('data-step')); render(); }
      });
    }

    render();
    var bar = { setServer: setServer, refresh: refresh, refreshClient: refreshClient, projectChanged: projectChanged, pipelineChanged: pipelineChanged, jumpToField: jumpToField, startPolling: startPolling, stopPolling: stopPolling };
    return bar;
  }

  global.initStepBar = initStepBar;
  // Without this, window.stepBar is the <div id="stepBar"> until the bar exists.
  global.stepBar = null;
})(window);
