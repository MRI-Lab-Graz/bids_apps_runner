import { describe, it, expect, beforeEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('save_state.js');

const $ = (id) => document.getElementById(id);
const btn = () => $('saveBtn');

let hasProject;
let hpcPending;
let onProjectDirty;

beforeEach(() => {
    document.body.innerHTML = `
        <button id="saveBtn"></button>
        <form id="runnerForm">
            <input id="jobs" type="number" value="1">
            <input id="dry" class="runner-opt" type="checkbox">
            <input id="pilot_subject" value="">
            <div id="optionsContainer"></div>
        </form>
        <div id="sharedRunSection"><select id="container_select"><option value="a">a</option><option value="b">b</option></select></div>
        <div id="hpcRunPanel"><input id="hpc_mem" value="8G"></div>
        <input id="machine_settings_docker_repo" value="">`;
    hasProject = true;
    hpcPending = false;
    onProjectDirty = vi.fn();
    saveState.clear();
    saveState.init({ hasProject: () => hasProject, hpcPending: () => hpcPending, onProjectDirty });
    saveState.commit('project', saveState.read('project'));
    saveState.commit('machine', saveState.read('machine'));
});

function set(id, value) {
    const el = $(id);
    if (el.type === 'checkbox') el.checked = value;
    else el.value = value;
    el.dispatchEvent(new Event('change', { bubbles: true }));
}

const OPTIONS = `
    <select class="dynamic-opt" data-flag="--a"><option value=""></option><option value="x">x</option></select>
    <select class="dynamic-opt-bool" data-flag="--b" data-negated="true"><option value="enabled">e</option><option value="disabled">d</option></select>
    <input type="checkbox" class="dynamic-opt-multi" data-flag="--c" value="v">`;

describe('saveState', () => {
    it('counts an edit and uncounts an undo', () => {
        set('jobs', '2');
        expect(saveState.count()).toBe(1);
        expect(btn().textContent).toBe('Save (1)');
        expect(btn().disabled).toBe(false);
        set('jobs', '1');
        expect(saveState.count()).toBe(0);
        expect(btn().textContent).toBe('Saved');
        expect(btn().disabled).toBe(true);
    });

    it('ignores this-run fields', () => {
        set('dry', true);
        set('pilot_subject', '01');
        expect(saveState.count()).toBe(0);
    });

    it('options loaded at their unset value do not count', () => {
        $('optionsContainer').innerHTML = OPTIONS;
        expect(saveState.count()).toBe(0);
        const select = document.querySelector('.dynamic-opt');
        select.value = 'x';
        expect(saveState.count()).toBe(1);
        document.querySelector('.dynamic-opt-multi').checked = true;
        expect(saveState.count()).toBe(2);
    });

    it('a removed option that was set counts', () => {
        $('optionsContainer').innerHTML = OPTIONS;
        document.querySelector('.dynamic-opt').value = 'x';
        saveState.commit('project', saveState.read('project'));
        $('optionsContainer').innerHTML = '';
        expect(saveState.count()).toBe(1);
    });

    it('an edit after read stays counted', () => {
        const v = saveState.read('project');
        set('jobs', '2');
        saveState.commit('project', v);
        expect(saveState.count()).toBe(1);
    });

    it('keep retains old values', () => {
        set('jobs', '2');
        set('hpc_mem', '16G');
        saveState.commit('project', saveState.read('project'), { keep: saveState.isHpcKey });
        expect([...saveState.changed('project')]).toEqual(['hpc_mem']);
    });

    it('marks count and survive suspend and commitUnlessStale', () => {
        saveState.markChanged('preset');
        saveState.suspend();
        expect(saveState.count()).toBe(1);
        expect(saveState.commitUnlessStale(() => false)).toBe(true);
        expect(saveState.count()).toBe(1);
        saveState.commit('project', saveState.read('project'));
        expect(saveState.count()).toBe(0);
    });

    it('stale restore takes no snapshot', () => {
        saveState.clear();
        expect(saveState.commitUnlessStale(() => true)).toBe(false);
        set('jobs', '2');
        expect(saveState.count()).toBe(0);
    });

    it('pending SLURM settings count once', () => {
        hpcPending = true;
        expect(saveState.count()).toBe(1);
        expect(saveState.projectDirty()).toBe(true);
        set('hpc_mem', '16G');
        expect(saveState.count()).toBe(1);
    });

    it('machine edits count but do not make the project dirty', () => {
        set('machine_settings_docker_repo', 'repo');
        expect(saveState.count()).toBe(1);
        expect(onProjectDirty).toHaveBeenLastCalledWith(false);
    });

    it('no project keeps the button usable', () => {
        hasProject = false;
        saveState.refresh();
        expect(btn().textContent).toBe('Save');
        expect(btn().disabled).toBe(false);
    });

    it('step 2 check only while a step 2 field is unsaved', () => {
        expect(saveState.withSaveCheck([])).toEqual([]);
        set('container_select', 'b');
        const checks = saveState.withSaveCheck([]);
        expect(checks.map((c) => c.id)).toEqual(['step2_applied']);
        expect(saveState.withSaveCheck({ checks: [] }).checks).toEqual(checks);
    });
});
