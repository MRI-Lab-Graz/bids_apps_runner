/**
 * Step 5 substep badges (Setup, Pilot, Submit, Status) and the SLURM resource
 * recap above the cohort card. Classic script (globals substepStates,
 * initStep5Flow).
 */
(function (global) {
  'use strict';

  var CLASS = { green: 'bg-success', red: 'bg-danger', grey: 'bg-secondary' };

  function jobState(job) {
    return job.status === 'completed' ? 'green' : job.status === 'failed' ? 'red' : 'grey';
  }

  function substepStates(o) {
    var pilot = o.pilot, gate = o.submitGate, setup = o.setupJob, status = o.statusJob;
    var name = pilot && pilot.state;
    // This session's running/failed/cancelled job beats the marker on disk.
    var unfinished = setup && setup.status !== 'completed';
    var done = !unfinished && (o.setupMarker === true || !!setup);
    return [
      { id: 'setup', state: unfinished ? jobState(setup) : done ? 'green' : 'grey',
        note: unfinished ? setup.status : done ? 'done'
          : o.setupMarker === false ? 'not done' : 'not run this session' },
      { id: 'pilot', note: name || 'unknown',
        state: name === 'done' || name === 'waived' ? 'green' : name === 'failed' || name === 'stale' ? 'red' : 'grey' },
      { id: 'submit', state: !gate ? 'grey' : gate.allowed ? 'green' : 'red',
        note: !gate ? 'unknown' : gate.allowed ? 'ready' : gate.reason },
      { id: 'status', state: status ? jobState(status) : 'grey',
        note: status ? status.command + ' ' + status.status : 'idle' },
    ];
  }

  function initStep5Flow(opts) {
    var jobs = {};        // key -> { setup, status }
    var active = null;    // the job jobDone() resolves
    var pilot = null;     // { key, s }
    var readiness = null; // { key, data }

    function keyOf(p) { return String(p.project_id || '') + '|' + String(p.pipeline_id || ''); }
    function byId(id) { return document.getElementById(id); }
    function dryChecked() { var d = byId('cohortDryRun'); return !!(d && d.checked); }

    function gate(p, r) {
      if (!p || !r) return null;
      var dry = dryChecked();
      // The server is never ready without a pilot (pilot_done); a dry run needs none.
      var blocker = (r.checks || []).find(function (c) {
        return !c.ok && c.blocking && !(dry && c.id === 'pilot_done');
      });
      var allowed = dry ? !blocker : !!r.ready && (p.state === 'done' || p.state === 'waived');
      return { allowed: allowed, reason: (blocker && blocker.label) || p.detail || 'Pilot gate: ' + p.state };
    }

    function refresh() {
      var key = keyOf(opts.getParams());
      var p = pilot && pilot.key === key ? pilot.s : null;
      var r = readiness && readiness.key === key ? readiness.data : null;
      var mine = jobs[key] || {};
      var marker = r && (r.checks || []).find(function (c) { return c.id === 'setup_done'; });
      substepStates({ pilot: p, submitGate: gate(p, r), setupJob: mine.setup, statusJob: mine.status,
        setupMarker: marker ? marker.ok : undefined })
        .forEach(function (s) {
          var el = document.querySelector('[data-substep="' + s.id + '"]');
          if (!el) return;
          el.className = 'badge ' + CLASS[s.state];
          el.textContent = s.note;
        });
      var recap = byId('step5Recap');
      if (recap) {
        recap.textContent = [['partition', 'hpc_partition'], ['time', 'hpc_time'], ['mem', 'hpc_mem'], ['CPUs', 'hpc_cpus']]
          .map(function (f) { var el = byId(f[1]); return f[0] + ' ' + ((el && el.value) || '–'); })
          .join(' · ');
      }
    }

    function setPilot(s) {
      pilot = { key: keyOf(opts.getParams()), s: s };
      refresh();
    }

    function setReadiness(data, params) {
      var key = keyOf(params || {});
      readiness = { key: key, data: data };
      // Once readiness reports the marker, it replaces a completed Setup job.
      var mine = jobs[key];
      if (mine && mine.setup && mine.setup.status === 'completed' &&
          ((data && data.checks) || []).some(function (c) { return c.id === 'setup_done'; })) {
        delete mine.setup;
      }
      refresh();
    }

    function jobStarted(command, o) {
      // runCohort and then cohortTrackJob both report the same job: keep the
      // first, which was taken before the user could switch projects.
      if (active && active.command === command) return;
      var key = keyOf(opts.getParams());
      var mine = jobs[key] || (jobs[key] = {});
      active = mine.status = { command: command, status: 'running' };
      if (command === 'setup' && !(o && o.dryRun)) mine.setup = active;
      refresh();
    }

    function jobDone(status) {
      if (!active) return;
      active.status = status;
      active = null;
      refresh();
    }

    ['hpc_partition', 'hpc_time', 'hpc_mem', 'hpc_cpus'].forEach(function (id) {
      var el = byId(id);
      if (el) el.addEventListener('input', refresh);
    });
    var dry = byId('cohortDryRun');
    if (dry) dry.addEventListener('change', refresh);
    refresh();

    return { setPilot: setPilot, setReadiness: setReadiness, jobStarted: jobStarted, jobDone: jobDone, refresh: refresh };
  }

  global.substepStates = substepStates;
  global.initStep5Flow = initStep5Flow;
})(window);
