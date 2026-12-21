// Show only the execution mode the host supports (GET /global_settings
// execution_target). switchRunMode sets _currentRunMode, so the forced mode
// survives the page's later "restore last run mode" call.
var _executionTarget;
const isLocalTarget = () => _executionTarget === 'local';

// The target arrives (GET /global_settings) after the step bar and the cohort
// readiness panel are created, so both ask at call time. A local host has no
// SLURM settings or pilot: those checks would be red with no visible field.
function hpcChecksForTarget(evaluate) {
    return () => (isLocalTarget() ? [] : evaluate());
}

function isSkippedStepSource(source) {
    return source === 'serverCohort' && isLocalTarget();
}

function startCohortReadiness(panel) {
    if (isLocalTarget()) return;
    panel.refresh();
    if (window.stepBar) (window.stepBar.panels = window.stepBar.panels || {}).cohort = panel;
    panel.startPolling(20000);
}

function _dropCohortReadiness() {
    const panels = window.stepBar?.panels;
    panels?.cohort?.stopPolling();
    if (panels) delete panels.cohort;
    window.stepBar?.refreshClient();
}

function applyExecutionTarget(target) {
    _executionTarget = target;
    if (isLocalTarget()) _dropCohortReadiness();
    const mode = { slurm: 'hpc', local: 'local' }[target];
    if (!mode) return;
    if (typeof window.switchRunMode === 'function') window.switchRunMode(mode);
    document.getElementById('runModeChooser')?.classList.add('d-none');
}
Object.assign(window, {
    applyExecutionTarget, hpcChecksForTarget, isSkippedStepSource, startCohortReadiness,
});
