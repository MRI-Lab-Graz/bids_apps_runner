// When the GUI runs in its own small node allocation, Local execution is
// refused server-side (scripts/gui_node.py); mirror that in the UI.
function applyGuiNodeMode(onNode) {
    if (!onNode) return;
    const btn = document.getElementById('modeLocalBtn');
    if (btn) {
        btn.disabled = true;
        btn.title = 'Local execution is disabled while the GUI runs in its own small compute-node allocation. Use HPC / SLURM instead.';
    }
    if (typeof window.switchRunMode === 'function') window.switchRunMode('hpc');
}
window.applyGuiNodeMode = applyGuiNodeMode;
