import { describe, it, expect, beforeEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('step_apply.js');

const TRACKED = ['container_folder', 'container_engine', 'container_app_select', 'container_select', 'container_docker_repo', 'container_docker_tag', 'fs_license_file'];
const FIXTURE = `
<input id="container_docker_repo" value="r">
<input id="container_docker_tag" value="t">
<input id="container_folder" value="/c">
<input id="container_engine" value="apptainer">
<input id="container_app_select" value="fmriprep">
<select id="container_select"><option value="a">a</option><option value="b">b</option></select>
<input id="fs_license_file" value=" /lic ">
<button id="step2ApplyBtn">Apply</button>`;

const $ = (id) => document.getElementById(id);

describe('stepApply', () => {
    beforeEach(() => {
        document.body.innerHTML = FIXTURE;
        window.stepApply.__reset();
        window.stepBar = undefined;
    });

    it('readValues trims and returns empty for missing elements', () => {
        expect(window.stepApply.readValues().fs_license_file).toBe('/lic');
        $('container_folder').remove();
        expect(window.stepApply.readValues().container_folder).toBe('');
    });

    it('is not pending without a snapshot', () => {
        expect(window.stepApply.isPending()).toBe(false);
    });

    it('tracks pending after edit and reverts', () => {
        window.stepApply.markApplied();
        expect(window.stepApply.isPending()).toBe(false);
        $('container_select').value = 'b';
        expect(window.stepApply.isPending()).toBe(true);
        $('container_select').value = 'a';
        expect(window.stepApply.isPending()).toBe(false);
    });

    it('withApplyCheck appends only when pending, without mutating', () => {
        window.stepApply.markApplied();
        const arr = [];
        expect(window.stepApply.withApplyCheck(arr)).toEqual([]);
        $('container_select').value = 'b';
        const out = window.stepApply.withApplyCheck(arr);
        expect(arr).toEqual([]);
        expect(out).toHaveLength(1);
        const CHECK = {
            id: 'step2_applied',
            label: 'Container & tools applied',
            ok: false,
            blocking: true,
            failNote: 'Changes not applied: click Apply in Container & Tools',
        };
        expect(out[0]).toEqual(CHECK);
        const obj = { checks: [] };
        const out2 = window.stepApply.withApplyCheck(obj);
        expect(obj.checks).toEqual([]);
        expect(out2.checks[0]).toEqual(CHECK);
        expect(window.stepApply.withApplyCheck(null)).toBe(null);
        expect(window.stepApply.withApplyCheck('x')).toBe('x');
    });

    it('apply snapshots on true', async () => {
        $('container_select').value = 'b';
        expect(await window.stepApply.apply(async () => true)).toBe(true);
        expect(window.stepApply.isPending()).toBe(false);
    });

    it('apply leaves pending on false/undefined/throw', async () => {
        window.stepApply.markApplied();
        $('container_select').value = 'b';
        expect(await window.stepApply.apply(async () => false)).toBe(false);
        expect(await window.stepApply.apply(async () => undefined)).toBe(false);
        expect(await window.stepApply.apply(async () => { throw new Error('x'); })).toBe(false);
        expect(window.stepApply.isPending()).toBe(true);
    });

    it('apply refreshes the step bar only on success', async () => {
        const refreshClient = vi.fn();
        window.stepBar = { refreshClient };
        await window.stepApply.apply(async () => false);
        expect(refreshClient).not.toHaveBeenCalled();
        await window.stepApply.apply(async () => true);
        expect(refreshClient).toHaveBeenCalledTimes(1);
    });

    it('sync toggles the button', () => {
        window.stepApply.markApplied();
        window.stepApply.sync();
        expect($('step2ApplyBtn').disabled).toBe(true);
        $('container_select').value = 'b';
        window.stepApply.sync();
        expect($('step2ApplyBtn').disabled).toBe(false);
    });
});

describe('stepApply restore + delegated listeners', () => {
    beforeEach(() => { document.body.innerHTML = FIXTURE; window.stepApply.__reset(); delete window.stepBar; });

    it('markAppliedUnlessStale snapshots and refreshes when not stale', () => {
        window.stepBar = { refreshClient: vi.fn() };
        expect(window.stepApply.markAppliedUnlessStale(() => false)).toBe(true);
        expect(window.stepBar.refreshClient).toHaveBeenCalledTimes(1);
        document.getElementById('container_select').value = 'b';
        expect(window.stepApply.isPending()).toBe(true);
    });
    it('markAppliedUnlessStale does nothing when stale', () => {
        window.stepBar = { refreshClient: vi.fn() };
        expect(window.stepApply.markAppliedUnlessStale(() => true)).toBe(false);
        expect(window.stepBar.refreshClient).not.toHaveBeenCalled();
        expect(window.stepApply.isPending()).toBe(false);
    });
    it('input on each step 2 field refreshes the bar; other ids do not', () => {
        window.stepBar = { refreshClient: vi.fn() };
        for (const id of TRACKED) {
            document.getElementById(id).dispatchEvent(new Event('input', { bubbles: true }));
        }
        expect(window.stepBar.refreshClient).toHaveBeenCalledTimes(7);
        document.getElementById('step2ApplyBtn').dispatchEvent(new Event('input', { bubbles: true }));
        expect(window.stepBar.refreshClient).toHaveBeenCalledTimes(7);
    });
});

describe('stepApply.clear and docker ids', () => {
    beforeEach(() => { document.body.innerHTML = FIXTURE; window.stepApply.__reset(); });
    it('clear makes it not pending and disables the button', () => {
        window.stepApply.markApplied();
        document.getElementById('container_select').value = 'b';
        window.stepApply.sync();
        expect(document.getElementById('step2ApplyBtn').disabled).toBe(false);
        window.stepApply.clear();
        expect(window.stepApply.isPending()).toBe(false);
        expect(document.getElementById('step2ApplyBtn').disabled).toBe(true);
    });
    it('docker repo/tag edits are tracked', () => {
        window.stepApply.markApplied();
        document.getElementById('container_docker_tag').value = 'new';
        expect(window.stepApply.isPending()).toBe(true);
    });
});
