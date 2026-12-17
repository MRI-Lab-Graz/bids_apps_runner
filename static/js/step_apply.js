/* Step 2 "Apply" confirmation: tracks whether container/tool choices were approved. */
(function () {
    'use strict';
    const IDS = ['container_folder', 'container_engine', 'container_app_select', 'container_select', 'fs_license_file'];
    let snapshot = null;

    function readValues() {
        const out = {};
        IDS.forEach((id) => {
            const el = document.getElementById(id);
            out[id] = el && el.value != null ? String(el.value).trim() : '';
        });
        return out;
    }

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
            label: 'Step 2 choices applied',
            ok: false,
            blocking: true,
            detail: 'Container or tool selection changed. Click Apply to confirm.',
        };
        if (Array.isArray(result)) return [...result, check];
        if (result && typeof result === 'object' && Array.isArray(result.checks)) {
            return { ...result, checks: [...result.checks, check] };
        }
        return result;
    }

    async function apply(saveFn) {
        let ok = false;
        try { ok = (await saveFn()) === true; } catch (e) { ok = false; }
        if (ok) {
            markApplied();
            if (window.stepBar && typeof window.stepBar.refreshClient === 'function') window.stepBar.refreshClient();
        }
        sync();
        return ok;
    }

    const api = { readValues, markApplied, isPending, withApplyCheck, apply, sync, __reset() { snapshot = null; } };
    window.stepApply = api;
})();
