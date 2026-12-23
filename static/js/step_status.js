// Pure model for the Run App step bar: merges check lists from several
// sources (client preflights, server readiness endpoints) into five steps.
// No DOM access. Classic script; globals: STEP_DEFS, CHECK_TABLE,
// SOURCE_DEFAULT_STEP, mergeChecks.
//
// CHECK_TABLE maps a canonical check id to a spec step (1 Project & preset,
// 2 Data & containers, 3 App arguments, 4 Resources, 5 Run). Ids come from
// _local_run_checks (gui_run_routes.py), _cohort_readiness_checks
// (gui_cohort_routes.py), evaluateRunnerPreflight / evaluateHpcPreflight
// (templates/index.html). Aliases are the same check under another source's
// name (client `bids` == server `bids_folder`). Rationale:
//   1 project, pipeline                    - what is loaded
//   2 bids/output/container/templateflow/engine/datalad_ssh/fs checks
//                                          - where data and images live
//   3 options, fs_license, execution_adapter - app-level arguments
//   4 hpc_* and notify_email, gpu_feasibility, hpc_dirty, hpc_form - SLURM
//   5 datalad_compute, pilot_done, setup_done - last gates before submitting
// Deliberately unmapped: cohort_config (a derivation failure with no input
// of its own) and anything new; those fall to SOURCE_DEFAULT_STEP and warn.
// fieldId is a verified DOM id in templates/index.html; omitted when there is
// no sensible input (templateflow_dir is a hidden input, engine/datalad
// checks have none or are not directly editable).

var STEP_DEFS = [
    { id: 1, title: 'Project & preset' },
    { id: 2, title: 'Data & containers' },
    { id: 3, title: 'App arguments' },
    { id: 4, title: 'Resources' },
    { id: 5, title: 'Run' },
];

var CHECK_TABLE = {
    project: { step: 1 },
    pipeline: { step: 1 },
    bids: { step: 2, fieldId: 'bids_folder', aliases: ['bids_folder'] },
    output: { step: 2, fieldId: 'output_folder', aliases: ['output_folder'] },
    container: { step: 2, fieldId: 'container_select' },
    app_name_matches_output: { step: 2, fieldId: 'output_folder' },
    templateflow_dir: { step: 2 },
    container_engine: { step: 2, fieldId: 'container_engine' },
    bids_exists: { step: 2, fieldId: 'bids_folder' },
    bids_dataset_description: { step: 2, fieldId: 'bids_folder' },
    container_file: { step: 2, fieldId: 'container_select' },
    output_location: { step: 2, fieldId: 'output_folder' },
    scratch_location: { step: 2 },
    datalad_ssh: { step: 2 },
    step2_applied: { step: 2, fieldId: 'step2ApplyBtn' },
    options: { step: 3 },
    fs_license: { step: 3, fieldId: 'fs_license_file', aliases: ['fs_license_file'] },
    execution_adapter: { step: 3 },
    hpc_partition: { step: 4, fieldId: 'hpc_partition' },
    hpc_time: { step: 4, fieldId: 'hpc_time' },
    hpc_mem: { step: 4, fieldId: 'hpc_mem' },
    hpc_cpus: { step: 4, fieldId: 'hpc_cpus' },
    hpc_environment: { step: 4, fieldId: 'hpc_environment' },
    hpc_form: { step: 4 },
    notify_email: { step: 4, fieldId: 'notify_email' },
    gpu_feasibility: { step: 4 },
    hpc_dirty: { step: 4, forceNonBlocking: true },
    datalad_compute: { step: 5 },
    pilot_done: { step: 5, fieldId: 'pilotRunBtn' },
    setup_done: { step: 5, fieldId: 'cohortSetupBtn' },
};

var SOURCE_DEFAULT_STEP = { clientRunner: 3, clientHpc: 4, serverLocal: 3, serverCohort: 5, serverFs: 2 };

// Steps a source feeds; if the source fails to load, these cannot be green.
var _SOURCE_FEEDS = {
    clientRunner: [1, 2, 3],
    clientHpc: [1, 4],
    serverLocal: [1, 2, 3, 4],
    serverCohort: [1, 2, 3, 4, 5],
    serverFs: [2],
};
var _SERVER_SOURCES = { serverLocal: 1, serverCohort: 1, serverFs: 1 };

var _ALIAS_INDEX = (function () {
    var idx = {};
    Object.keys(CHECK_TABLE).forEach(function (canon) {
        idx[canon] = canon;
        (CHECK_TABLE[canon].aliases || []).forEach(function (a) { idx[a] = canon; });
    });
    return idx;
})();

// Badness for same-tier duplicates: red (2) > unknown (1) > ok (0).
// At equal badness a blocking check outranks a non-blocking one.
function _badness(c) {
    if (c.unknown) return 1;
    if (c.ok) return 0;
    return c.blocking ? 3 : 2;
}

var _stepStatusWarned = {};

function mergeChecks(sources) {
    var byKey = {};   // dedupe key -> merged check
    var order = [];
    var failedFeeds = {};

    (sources || []).forEach(function (src) {
        if (!src.ok) {
            (_SOURCE_FEEDS[src.source] || []).forEach(function (n) { failedFeeds[n] = true; });
            return;
        }
        (src.checks || []).forEach(function (c) {
            var canon = c.id ? _ALIAS_INDEX[c.id] : undefined;
            var entry = canon ? CHECK_TABLE[canon] : null;
            var stepId;
            var key;
            if (entry) {
                stepId = entry.step;
                key = canon;
            } else {
                stepId = SOURCE_DEFAULT_STEP[src.source] || 3;
                key = src.source + ':' + (c.id || c.label);
                var warnKey = c.id || c.label;
                if (!_stepStatusWarned[warnKey]) {
                    _stepStatusWarned[warnKey] = true;
                    console.warn('step_status: unmapped check "' + warnKey + '" from ' + src.source
                        + ' placed in step ' + stepId);
                }
            }
            var merged = Object.assign({}, c, {
                canonicalId: canon || c.id || c.label,
                fieldId: entry ? entry.fieldId : undefined,
                from: src.source,
                unknown: !!(c.pending || c.state === 'unknown'),
                _step: stepId,
            });
            if (entry && entry.forceNonBlocking) merged.blocking = false;
            var prev = byKey[key];
            if (!prev) {
                byKey[key] = merged;
                order.push(key);
            } else if (!!_SERVER_SOURCES[src.source] !== !!_SERVER_SOURCES[prev.from]) {
                // Different tiers: the server copy wins, even if better --
                // except that a client blocking red is never hidden by a
                // server ok (unsaved edits; a green must not coexist with a
                // blocking red).
                var clientCopy = _SERVER_SOURCES[src.source] ? prev : merged;
                var clientRed = clientCopy.blocking && !clientCopy.ok && !clientCopy.unknown;
                if (_SERVER_SOURCES[src.source] && !clientRed) byKey[key] = merged;
                else if (!_SERVER_SOURCES[src.source] && clientRed && _SERVER_SOURCES[prev.from]) byKey[key] = merged;
            } else if (_badness(merged) > _badness(prev)) {
                // Same tier: keep the worse so a failure is never hidden.
                byKey[key] = merged;
            }
        });
    });

    var projectCheck = byKey.project;
    // Missing, failed or unknown project check all mean "no project yet".
    var noProject = !(projectCheck && projectCheck.ok && !projectCheck.unknown);

    var steps = STEP_DEFS.map(function (def) {
        var checks = order.map(function (k) { return byKey[k]; })
            .filter(function (c) { return c._step === def.id; })
            .map(function (c) { var o = Object.assign({}, c); delete o._step; return o; });
        var state;
        var blocking = checks.filter(function (c) { return c.blocking; });
        if (noProject && def.id > 1) {
            state = 'grey';
        } else if (noProject) {
            // Step 1 without a good project check: red only if that check failed.
            var pFailed = projectCheck && !projectCheck.ok && !projectCheck.unknown;
            state = pFailed ? 'red' : 'grey';
        } else if (blocking.some(function (c) { return !c.ok && !c.unknown; })) {
            state = 'red';
        } else if (!checks.length || failedFeeds[def.id] || blocking.some(function (c) { return c.unknown; })) {
            state = 'grey';
        } else {
            state = 'green';
        }
        return { id: def.id, title: def.title, state: state, checks: checks };
    });
    return { steps: steps };
}
