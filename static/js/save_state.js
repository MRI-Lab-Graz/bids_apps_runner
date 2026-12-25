/* Unsaved-field count: each field against its value at load or last save. */
(function () {
    'use strict';
    const PROJECT = ['runnerForm', 'sharedRunSection', 'hpcRunPanel', 'checkTab', 'runnerPipelineSection']
        .map((id) => `#${id} :is(input, select, textarea)`).join(', ');
    // "This run" fields and pickers: never saved, so never counted.
    const IGNORED = '.runner-opt, [id^="pilot_"], #pilotGatePanel, #createProjectForm, #browserModal, #configModal, ' +
        ['limit_pipeline_usage', 'max_usage_percent', 'autoScroll', 'cohortDryRun', 'cohortResume', 'cohortStorageForceUnverified',
            'active_pipeline_select', 'container_app_select', 'remote_dataset_study', 'remote_dataset_clone_dir',
            'config_name', 'config_folder', 'loadProjectPath',
            // display only
            'cohortDatasetIdDisplay', 'machine_settings_machine_id', 'machine_settings_resolved_engine'].map((id) => `#${id}`).join(', ');
    const STEP2 = ['container_folder', 'container_engine', 'container_select', 'container_docker_repo', 'container_docker_tag', 'fs_license_file'];

    let hooks = { hasProject: () => false, hpcPending: () => false, onProjectDirty: () => {} };
    const snapshots = { project: null, machine: null };
    const marks = new Set();

    const isHpcKey = (key) => /^hpc_|^cohort_(max_concurrent|batch_size)$/.test(key);

    // Pickers that fill a saved field from their own change handler.
    const SETS = { remote_dataset_study: 'bids_folder' };

    // Value a dynamically built option has when nothing was chosen.
    function unsetValues(el) {
        if (el.classList.contains('dynamic-opt-bool')) return [el.dataset.negated === 'true' ? 'enabled' : 'disabled'];
        return el.type === 'checkbox' || el.type === 'radio' ? ['0'] : [''];
    }

    function keyOf(el) {
        const flag = el.dataset.flag;
        return el.id || (flag && (el.classList.contains('dynamic-opt-multi') ? `${flag}=${el.value}` : flag));
    }

    function read(scope) {
        const out = new Map();
        document.querySelectorAll(scope === 'machine' ? '[id^="machine_settings_"]:is(input, select, textarea)' : PROJECT).forEach((el) => {
            if (el.closest(IGNORED)) return;
            const key = keyOf(el);
            if (!key) return;
            const value = el.type === 'checkbox' || el.type === 'radio' ? (el.checked ? '1' : '0') : el.value;
            if (!el.id && unsetValues(el).includes(value)) return;
            out.set(key, value);
        });
        return out;
    }

    function changed(scope) {
        const out = new Set(scope === 'project' ? marks : []);
        const old = snapshots[scope];
        if (!old) return out;
        const now = read(scope);
        new Set([...old.keys(), ...now.keys()]).forEach((k) => { if (old.get(k) !== now.get(k)) out.add(k); });
        return out;
    }

    function count() {
        const project = changed('project');
        const hpc = hooks.hpcPending() && ![...project].some(isHpcKey) ? 1 : 0;
        return project.size + changed('machine').size + hpc;
    }

    const projectDirty = () => changed('project').size > 0 || hooks.hpcPending();

    // A loaded project without a snapshot: its form is still being filled.
    const loading = () => hooks.hasProject() && !snapshots.project;

    // The user changed this element. With no snapshot to compare with, mark it,
    // or the snapshot taken after the restore would show it as saved.
    function edited(el) {
        if (!snapshots.project && el?.matches) {
            if (SETS[el.id]) marks.add(SETS[el.id]);
            else if (el.matches(PROJECT) && !el.closest(IGNORED) && keyOf(el)) marks.add(keyOf(el));
        }
        refresh();
    }

    // For code that fills a field on a user action: no event fires by itself.
    function set(el, value) {
        const prop = el.type === 'checkbox' ? 'checked' : 'value';
        const before = el[prop];
        el[prop] = value;
        if (el[prop] !== before) edited(el);
    }

    function refresh() {
        // The floating button and the one in the machine drawer.
        document.querySelectorAll('#saveBtn, #drawerSaveBtn').forEach((btn) => {
            const n = count();
            const hasProject = hooks.hasProject();
            const idle = n ? `Save (${n})` : (hasProject ? 'Saved' : 'Save');
            btn.textContent = loading() ? 'Loading…' : idle;
            btn.disabled = loading() || (!n && hasProject);
        });
        hooks.onProjectDirty(projectDirty());
        window.stepBar?.refreshClient();
    }

    function commit(scope, values, { keep } = {}) {
        const old = snapshots[scope];
        const next = new Map(values);
        if (keep && old) {
            new Set([...old.keys(), ...values.keys()]).forEach((k) => {
                if (!keep(k)) return;
                if (old.has(k)) next.set(k, old.get(k));
                else next.delete(k);
            });
        }
        snapshots[scope] = next;
        if (scope === 'project') marks.clear();
        refresh();
    }

    // Snapshot the restored values unless a newer project load superseded this one.
    function commitUnlessStale(isStale) {
        if (isStale()) return false;
        snapshots.project = read('project');
        refresh();
        return true;
    }

    // These fields were reloaded from disk; other edits and marks stay counted.
    function rebase(pick) {
        const old = snapshots.project;
        if (!old) return;
        read('project').forEach((v, k) => { if (pick(k)) old.set(k, v); });
        refresh();
    }

    function clear() { snapshots.project = null; marks.clear(); refresh(); }

    function suspend() { snapshots.project = null; refresh(); }

    function markChanged(name) { marks.add(name); refresh(); }

    // Must not call refresh(): refresh() runs the step bar, which calls this.
    function withSaveCheck(result) {
        const dirty = changed('project');
        if (!STEP2.some((id) => dirty.has(id))) return result;
        const check = {
            id: 'step2_applied',
            label: 'Container & tools saved',
            ok: false,
            blocking: true,
            failNote: 'Unsaved changes: click Save',
        };
        if (Array.isArray(result)) return [...result, check];
        if (result && typeof result === 'object' && Array.isArray(result.checks)) {
            return { ...result, checks: [...result.checks, check] };
        }
        return result;
    }

    if (!window.__saveStateListening) {
        window.__saveStateListening = true;
        ['input', 'change'].forEach((t) => document.addEventListener(t, (e) => window.saveState.edited(e.target)));
    }

    window.saveState = {
        init(h) { hooks = h; },
        read, commit, commitUnlessStale, rebase, clear, suspend, markChanged, changed, count, projectDirty, isHpcKey, withSaveCheck, refresh, edited, loading, set,
    };
})();
