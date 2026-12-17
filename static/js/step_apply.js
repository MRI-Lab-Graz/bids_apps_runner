/* Step 2 "Apply" confirmation: tracks whether container/tool choices were approved. */
(function () {
    'use strict';
    const IDS = ['container_folder', 'container_engine', 'container_app_select', 'container_select', 'container_docker_repo', 'container_docker_tag', 'fs_license_file'];
    let snapshot = null;

    function readValues() {
        const out = {};
        IDS.forEach((id) => {
            const el = document.getElementById(id);
            out[id] = el && el.value != null ? String(el.value).trim() : '';
        });
        return out;
    }

    function clear() { snapshot = null; sync(); }

    function markApplied() { snapshot = JSON.stringify(readValues()); }

    function isPending() { return snapshot !== null && JSON.stringify(readValues()) !== snapshot; }

    function sync() {
        const btn = document.getElementById('step2ApplyBtn');
        if (btn) btn.disabled = !isPending();
    }

    function withApplyCheck(result) {
        sync();
        if (!isPending()) return result;
        const check = {
            id: 'step2_applied',
            label: 'Container & tools applied',
            ok: false,
            blocking: true,
            failNote: 'Changes not applied: click Apply in Container & Tools',
        };
        if (Array.isArray(result)) return [...result, check];
        if (result && typeof result === 'object' && Array.isArray(result.checks)) {
            return { ...result, checks: [...result.checks, check] };
        }
        return result;
    }

    async function apply(saveFn) {
        let ok = false;
        try { ok = (await saveFn()) === true; } catch { ok = false; }
        if (ok) {
            markApplied();
            if (window.stepBar && typeof window.stepBar.refreshClient === 'function') window.stepBar.refreshClient();
        }
        sync();
        return ok;
    }

    // Snapshot the restored values unless a newer project load superseded this one.
    function markAppliedUnlessStale(isStale) {
        if (isStale()) return false;
        markApplied();
        if (window.stepBar && typeof window.stepBar.refreshClient === 'function') window.stepBar.refreshClient();
        sync();
        return true;
    }

    // Step 2 fields outside #runnerForm miss the form-level listeners: refresh on edit.
    if (!window.__stepApplyListening) {
        window.__stepApplyListening = true;
        ['input', 'change'].forEach((t) => document.addEventListener(t, (e) => {
            if (!e.target || !IDS.includes(e.target.id)) return;
            if (window.stepBar && typeof window.stepBar.refreshClient === 'function') window.stepBar.refreshClient();
            sync();
        }));
    }

    const api = { clear, markAppliedUnlessStale, readValues, markApplied, isPending, withApplyCheck, apply, sync, __reset() { snapshot = null; } };
    window.stepApply = api;
})();
