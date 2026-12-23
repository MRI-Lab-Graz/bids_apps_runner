import { describe, it, expect, beforeEach } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('step5_flow.js');

const running = (command) => ({ command, status: 'running' });
const job = (command, status) => ({ command, status });

describe('substepStates', () => {
    const none = { pilot: null, submitGate: null, setupJob: null, statusJob: null };
    const row = (input, id) => window.substepStates({ ...none, ...input }).find((s) => s.id === id);

    it('keeps the substep order', () => {
        expect(window.substepStates(none).map((s) => s.id)).toEqual(['setup', 'pilot', 'submit', 'status']);
    });

    it.each([
        ['setup', {}, 'grey', 'not run this session'],
        ['setup', { setupJob: running('setup') }, 'grey', 'running'],
        ['setup', { setupJob: job('setup', 'cancelled') }, 'grey', 'cancelled'],
        ['setup', { setupJob: job('setup', 'completed') }, 'green', 'done'],
        ['setup', { setupJob: job('setup', 'failed') }, 'red', 'failed'],
        ['pilot', {}, 'grey', 'unknown'],
        ['pilot', { pilot: { state: 'done' } }, 'green', 'done'],
        ['pilot', { pilot: { state: 'waived' } }, 'green', 'waived'],
        ['pilot', { pilot: { state: 'failed' } }, 'red', 'failed'],
        ['pilot', { pilot: { state: 'stale' } }, 'red', 'stale'],
        ['pilot', { pilot: { state: 'needs_verify' } }, 'grey', 'needs_verify'],
        ['submit', {}, 'grey', 'unknown'],
        ['submit', { submitGate: { allowed: true, reason: 'x' } }, 'green', 'ready'],
        ['submit', { submitGate: { allowed: false, reason: 'why' } }, 'red', 'why'],
        ['status', {}, 'grey', 'idle'],
        ['status', { statusJob: running('submit') }, 'grey', 'submit running'],
        ['status', { statusJob: job('submit', 'cancelled') }, 'grey', 'submit cancelled'],
        ['status', { statusJob: job('status', 'completed') }, 'green', 'status completed'],
        ['status', { statusJob: job('submit', 'failed') }, 'red', 'submit failed'],
    ])('%s %j -> %s "%s"', (id, input, state, note) => {
        expect(row(input, id)).toEqual({ id, state, note });
    });
});

describe('setup badge', () => {
    it.each([
        [null, true, 'green', 'done'],
        [null, false, 'grey', 'not done'],
        [null, undefined, 'grey', 'not run this session'],
        [{ command: 'setup', status: 'failed' }, true, 'red', 'failed'],
        [{ command: 'setup', status: 'running' }, true, 'grey', 'running'],
    ])('setup badge %#', (setupJob, setupMarker, state, note) => {
        expect(substepStates({ setupJob, setupMarker })[0]).toEqual({ id: 'setup', state, note });
    });
});

describe('initStep5Flow', () => {
    let params;
    let flow;
    const el = (id) => document.getElementById(id);
    const badge = (id) => document.querySelector(`[data-substep="${id}"]`);

    beforeEach(() => {
        document.body.innerHTML = ['setup', 'pilot', 'submit', 'status']
            .map((id) => `<span class="badge" data-substep="${id}"></span>`).join('') +
            '<div id="step5Recap"></div><input id="hpc_partition"><input id="hpc_time">' +
            '<input id="hpc_mem"><input id="hpc_cpus"><input type="checkbox" id="cohortDryRun">';
        params = { project_id: 'a', pipeline_id: 'p' };
        flow = window.initStep5Flow({ getParams: () => params });
    });

    it('renders on init', () => {
        expect(badge('setup').textContent).toBe('not run this session');
        expect(badge('setup').className).toBe('badge bg-secondary');
    });

    it('reads the marker from readiness, per project', () => {
        flow.setReadiness({ ready: false, checks: [{ id: 'setup_done', ok: true, blocking: false }] }, params);
        expect(badge('setup').textContent).toBe('done');
        params = { project_id: 'b', pipeline_id: 'p' }; flow.refresh();
        expect(badge('setup').textContent).toBe('not run this session');
    });

    it('shows a missing marker until a setup completes', () => {
        flow.setReadiness({ ready: false, checks: [{ id: 'setup_done', ok: false, blocking: false }] }, params);
        expect(badge('setup').textContent).toBe('not done');
        flow.jobStarted('setup', {}); flow.jobDone('completed');
        expect(badge('setup').textContent).toBe('done');
    });

    it('lets a later marker answer replace a completed setup job', () => {
        const answer = (ok) => flow.setReadiness(
            { ready: false, checks: [{ id: 'setup_done', ok, blocking: false }] }, params);
        flow.jobStarted('setup', {}); flow.jobDone('completed');
        flow.setReadiness({ ready: false, checks: [] }, params);
        expect(badge('setup').textContent).toBe('done');   // no answer: keep the job
        answer(false);
        expect(badge('setup').textContent).toBe('not done');
        expect(badge('status').textContent).toBe('setup completed');
        flow.jobStarted('setup', {}); flow.jobDone('failed');
        answer(true);
        expect(badge('setup').textContent).toBe('failed');
    });

    it('keeps jobs per project', () => {
        flow.jobStarted('setup', {}); flow.jobDone('completed');
        expect(badge('setup').textContent).toBe('done');
        expect(badge('setup').className).toBe('badge bg-success');
        params = { project_id: 'b', pipeline_id: 'p' }; flow.refresh();
        expect(badge('setup').textContent).toBe('not run this session');
        expect(badge('status').textContent).toBe('idle');
    });

    it('applies jobDone to the job project even after a switch', () => {
        flow.jobStarted('setup', {});
        params = { project_id: 'b', pipeline_id: 'p' };
        flow.jobStarted('setup', {});   // runCohort + cohortTrackJob report one job twice
        flow.jobDone('failed');
        expect(badge('setup').textContent).toBe('not run this session');
        params = { project_id: 'a', pipeline_id: 'p' }; flow.refresh();
        expect(badge('setup').textContent).toBe('failed');
    });

    it('ignores a dry-run setup for the Setup badge', () => {
        flow.jobStarted('setup', { dryRun: true }); flow.jobDone('completed');
        expect(badge('setup').textContent).toBe('not run this session');
        expect(badge('status').textContent).toBe('setup completed');
    });

    it('resolves a cancelled setup', () => {
        flow.jobStarted('setup', {}); flow.jobDone('cancelled');
        expect(badge('setup').textContent).toBe('cancelled');
    });

    it('drops readiness that belongs to another project', () => {
        flow.setPilot({ state: 'done' });
        flow.setReadiness({ ready: true, checks: [] }, { project_id: 'zzz', pipeline_id: 'p' });
        expect(badge('submit').textContent).toBe('unknown');
    });

    it('drops pilot and readiness of the previous project after a switch', () => {
        flow.setPilot({ state: 'done' });
        flow.setReadiness({ ready: true, checks: [] }, params);
        expect(badge('submit').textContent).toBe('ready');
        params = { project_id: 'b', pipeline_id: 'p' }; flow.refresh();
        expect(badge('pilot').textContent).toBe('unknown');
        expect(badge('submit').textContent).toBe('unknown');
    });

    it('shows the blocking readiness reason', () => {
        flow.setPilot({ state: 'done' });
        flow.setReadiness({ ready: false, checks: [
            { label: 'optional', ok: false, blocking: false },
            { label: 'HPC partition', ok: false, blocking: true },
        ] }, params);
        expect(badge('submit').textContent).toBe('HPC partition');
        expect(badge('submit').className).toContain('bg-danger');
    });

    it('falls back to the pilot detail, then the pilot state', () => {
        flow.setReadiness({ ready: true, checks: [] }, params);
        flow.setPilot({ state: 'stale', detail: 'settings changed' });
        expect(badge('submit').textContent).toBe('settings changed');
        flow.setPilot({ state: 'not_run' });
        expect(badge('submit').textContent).toBe('Pilot gate: not_run');
    });

    it('lets a dry run through without a pilot, on checkbox change', () => {
        flow.setReadiness({ ready: true, checks: [] }, params);
        flow.setPilot({ state: 'not_run' });
        el('cohortDryRun').checked = true;
        el('cohortDryRun').dispatchEvent(new Event('change'));
        expect(badge('submit').textContent).toBe('ready');
    });

    it('ignores only the pilot_done check on a dry run', () => {
        const pilotDone = { id: 'pilot_done', label: 'Pilot run', ok: false, blocking: true };
        const dry = (checked) => {
            el('cohortDryRun').checked = checked;
            el('cohortDryRun').dispatchEvent(new Event('change'));
        };
        flow.setPilot({ state: 'not_run' });
        flow.setReadiness({ ready: false, checks: [pilotDone] }, params);
        expect(badge('submit').textContent).toBe('Pilot run');
        dry(true);
        expect(badge('submit').textContent).toBe('ready');
        flow.setReadiness({ ready: false, checks: [pilotDone,
            { id: 'bids', label: 'BIDS folder', ok: false, blocking: true }] }, params);
        expect(badge('submit').textContent).toBe('BIDS folder');
        expect(badge('submit').className).toContain('bg-danger');
    });

    it('never interprets a reason as markup', () => {
        flow.setPilot({ state: 'stale', detail: '<b>x</b>' });
        flow.setReadiness({ ready: true, checks: [] }, params);
        expect(badge('submit').innerHTML).toBe('&lt;b&gt;x&lt;/b&gt;');
    });

    it('recaps resources', () => {
        el('hpc_partition').value = 'hpc'; flow.refresh();
        expect(el('step5Recap').textContent).toBe('partition hpc · time – · mem – · CPUs –');
    });

    it('re-renders the recap on input', () => {
        el('hpc_cpus').value = '4';
        el('hpc_cpus').dispatchEvent(new Event('input'));
        expect(el('step5Recap').textContent).toContain('CPUs 4');
    });
});
