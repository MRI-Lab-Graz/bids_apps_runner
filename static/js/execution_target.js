// Show only the execution mode the host supports (GET /global_settings
// execution_target). switchRunMode sets _currentRunMode, so the forced mode
// survives the page's later "restore last run mode" call.
function applyExecutionTarget(target) {
    const mode = { slurm: 'hpc', local: 'local' }[target];
    if (!mode) return;
    if (typeof window.switchRunMode === 'function') window.switchRunMode(mode);
    document.getElementById('runModeChooser')?.classList.add('d-none');
}
window.applyExecutionTarget = applyExecutionTarget;
