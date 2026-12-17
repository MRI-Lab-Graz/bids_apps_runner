import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('pilot_panel.js');

const FIXTURE = `
<div id="pilotGatePanel"></div>
<input type="checkbox" id="cohortDryRun">
<button id="cohortSubmitBtn"></button>`;

const flush = () => new Promise((r) => setTimeout(r, 0));
const $ = (id) => document.getElementById(id);
const st = (state, extra = {}) => ({ state, subject: 'sub-01', detail: '', waived: false, ...extra });
const CANDS = { subjects: [{ id: 'sub-01', sessions: 2 }, { id: 'sub-02', sessions: 1 }], single_session: ['sub-02'], existing_pilot: null };

function make({ state = st('not_run'), cands = CANDS, post = {}, onJobStarted, isBusy, getParams, canRun } = {}) {
    const calls = [];
    const fetchJson = vi.fn(async (url, init) => {
        calls.push({ url, init });
        if (url.startsWith('/cohort/pilot_state')) {
            if (state instanceof Error) throw state;
            return state;
        }
        if (url.startsWith('/cohort/pilot_candidates')) return cands;
        const base = url.split('?')[0];
        if (post[base]) {
            const r = post[base];
            if (r instanceof Error) throw r;
            return r;
        }
        return {};
    });
    const onState = vi.fn();
    const panel = initPilotPanel({
        containerId: 'pilotGatePanel',
        getParams: getParams || (() => ({ project_id: 'p', pipeline_id: 'a' })),
        fetchJson, onState, onJobStarted, isBusy, canRun,
    });
    return { panel, fetchJson, calls, onState };
}

beforeEach(() => {
    document.body.innerHTML = FIXTURE;
    window.escapeHtml = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    window.stepBar = { refresh: vi.fn() };
    window.confirm = vi.fn().mockReturnValue(true);
});
afterEach(() => { vi.useRealTimers(); });

describe('state rendering', () => {
    it.each(['not_run', 'running', 'failed', 'needs_verify', 'done', 'stale', 'waived'])('renders %s with its label', async (s) => {
        const { panel } = make({ state: st(s, { detail: 'why <b>x</b>' }) });
        await panel.refresh();
        const line = $('pilotStateLine').innerHTML;
        expect(line).toContain(s);
        expect(line).toContain('why &lt;b&gt;x&lt;/b&gt;');
        expect(line).not.toContain('<b>x</b>');
    });

    it('shows Verify now only in needs_verify', async () => {
        const { panel } = make({ state: st('needs_verify') });
        await panel.refresh();
        expect($('pilotVerifyBtn').hidden).toBe(false);
        panel.renderState(st('done'));
        expect($('pilotVerifyBtn').hidden).toBe(true);
    });

    it('submitAllowed only for done/waived', () => {
        const { panel } = make();
        for (const s of ['not_run', 'running', 'failed', 'needs_verify', 'stale']) expect(panel.submitAllowed(st(s))).toBe(false);
        expect(panel.submitAllowed(st('done'))).toBe(true);
        expect(panel.submitAllowed(st('waived'))).toBe(true);
        expect(panel.submitAllowed(null)).toBe(false);
    });
});

describe('submit gating', () => {
    it('disables Submit with the detail as title unless dry run', async () => {
        const { panel } = make({ state: st('stale', { detail: 'Settings changed' }) });
        await panel.refresh();
        expect($('cohortSubmitBtn').disabled).toBe(true);
        expect($('cohortSubmitBtn').title).toBe('Settings changed');
        $('cohortDryRun').checked = true;
        $('cohortDryRun').dispatchEvent(new Event('change'));
        expect($('cohortSubmitBtn').disabled).toBe(false);
    });

    it('enables Submit when done', async () => {
        const { panel } = make({ state: st('done') });
        await panel.refresh();
        expect($('cohortSubmitBtn').disabled).toBe(false);
    });

    it('failed fetch shows an error line and keeps Submit disabled', async () => {
        const { panel } = make({ state: new Error('boom <i>') });
        await panel.refresh();
        expect($('pilotError').innerHTML).toContain('boom &lt;i&gt;');
        expect($('cohortSubmitBtn').disabled).toBe(true);
    });
});

describe('candidates and subject', () => {
    it('fills the datalist, notes single-session subjects, pre-fills a candidate', async () => {
        const { panel } = make();
        await panel.loadCandidates();
        const opts = [...document.querySelectorAll('#pilotCandidates option')];
        expect(opts.map((o) => o.value)).toEqual(['sub-01', 'sub-02']);
        expect(opts[0].label).toContain('2');
        expect($('pilotNote').textContent).toContain('sub-02');
        expect(['sub-01', 'sub-02']).toContain($('pilotSubject').value);
    });

    it('keeps a typed subject and Random picks a candidate', async () => {
        const { panel } = make();
        $('pilotSubject').value = 'sub-99';
        await panel.loadCandidates();
        expect($('pilotSubject').value).toBe('sub-99');
        $('pilotRandomBtn').click();
        expect(['sub-01', 'sub-02']).toContain($('pilotSubject').value);
    });

    it('disables Run pilot with a reason when no subject and no candidates', async () => {
        const { panel } = make({ cands: { subjects: [], single_session: [], existing_pilot: null } });
        await panel.loadCandidates();
        expect($('pilotRunBtn').disabled).toBe(true);
        expect($('pilotRunBtn').title).not.toBe('');
    });
});

describe('Run pilot', () => {
    it('posts the subject', async () => {
        const onJobStarted = vi.fn();
        const { panel, calls } = make({ onJobStarted, post: { '/cohort/run': { job_id: 'j1', pilot_marker: true } } });
        await panel.loadCandidates();
        $('pilotSubject').value = 'sub-02';
        await panel.runPilot();
        const c = calls.find((x) => x.url === '/cohort/run');
        expect(JSON.parse(c.init.body)).toEqual({ command: 'submit', pilot: true, pilot_subject: 'sub-02', project_id: 'p', pipeline_id: 'a' });
        expect(onJobStarted).toHaveBeenCalledWith(expect.objectContaining({ job_id: 'j1' }), 'submit');
    });

    it('asks to confirm overwrite and sends nothing if declined', async () => {
        const { panel, calls } = make({ cands: { ...CANDS, existing_pilot: 'sub-01' } });
        await panel.loadCandidates();
        $('pilotSubject').value = 'sub-02';
        window.confirm.mockReturnValue(false);
        await panel.runPilot();
        expect(window.confirm).toHaveBeenCalled();
        expect(window.confirm.mock.calls[0][0]).toContain('sub-01');
        expect(calls.find((x) => x.url === '/cohort/run')).toBeUndefined();
    });

    it('does not confirm when re-running the same subject', async () => {
        const { panel } = make({ cands: { ...CANDS, existing_pilot: 'sub-01' }, post: { '/cohort/run': { job_id: 'j' } } });
        await panel.loadCandidates();
        $('pilotSubject').value = 'sub-01';
        await panel.runPilot();
        expect(window.confirm).not.toHaveBeenCalled();
    });

    it('shows a warning from the server', async () => {
        const { panel } = make({ post: { '/cohort/run': { job_id: 'j', pilot_marker: false, warning: 'marker <x>' } } });
        await panel.loadCandidates();
        await panel.runPilot();
        expect($('pilotError').innerHTML).toContain('marker &lt;x&gt;');
    });
});

describe('verify and waive', () => {
    it('verify posts and renders the new state; 502 shows error and allows retry', async () => {
        const e = new Error('checker down'); e.status = 502;
        const { panel, calls } = make({ state: st('needs_verify'), post: { '/cohort/pilot_verify': e } });
        await panel.refresh();
        await panel.verify();
        expect(calls.some((x) => x.url.startsWith('/cohort/pilot_verify') && x.init.method === 'POST')).toBe(true);
        expect($('pilotError').textContent).toContain('checker down');
        expect($('pilotVerifyBtn').disabled).toBe(false);
    });

    it('verify success updates state', async () => {
        const { panel } = make({ state: st('needs_verify'), post: { '/cohort/pilot_verify': st('done') } });
        await panel.refresh();
        await panel.verify();
        expect($('pilotStateLine').textContent).toContain('done');
        expect($('cohortSubmitBtn').disabled).toBe(false);
    });

    it('waive asks for confirmation; declined sends nothing', async () => {
        const { panel, calls } = make({ post: { '/cohort/pilot_waive': st('waived') } });
        window.confirm.mockReturnValue(false);
        await panel.waive();
        expect(calls.find((x) => x.url.startsWith('/cohort/pilot_waive'))).toBeUndefined();
        window.confirm.mockReturnValue(true);
        await panel.waive();
        expect(calls.find((x) => x.url.startsWith('/cohort/pilot_waive'))).toBeDefined();
        expect($('cohortSubmitBtn').disabled).toBe(false);
    });
});

describe('polling and stepBar', () => {
    it('refreshes the step bar only when the state changes', async () => {
        const { panel } = make({ state: st('done') });
        await panel.refresh();
        expect(window.stepBar.refresh).toHaveBeenCalledTimes(1);
        await panel.refresh();
        expect(window.stepBar.refresh).toHaveBeenCalledTimes(1);
    });

    it('polls every 20s without overlapping', async () => {
        vi.useFakeTimers();
        let release;
        const gate = new Promise((r) => { release = r; });
        const fetchJson = vi.fn(async (url) => { if (url.startsWith('/cohort/pilot_state')) { await gate; return st('done'); } return CANDS; });
        const panel = initPilotPanel({ containerId: 'pilotGatePanel', getParams: () => ({ project_id: 'p', pipeline_id: 'a' }), fetchJson });
        panel.startPolling(20000);
        vi.advanceTimersByTime(20000);
        vi.advanceTimersByTime(20000);
        expect(fetchJson.mock.calls.filter((c) => c[0].startsWith('/cohort/pilot_state')).length).toBe(1);
        release();
        panel.stopPolling();
    });

    it('drops a response for a project that is no longer current', async () => {
        let proj = 'p';
        let release;
        const gate = new Promise((r) => { release = r; });
        const fetchJson = vi.fn(async (url) => { if (url.startsWith('/cohort/pilot_state')) { await gate; return st('done'); } return CANDS; });
        const panel = initPilotPanel({ containerId: 'pilotGatePanel', getParams: () => ({ project_id: proj, pipeline_id: 'a' }), fetchJson });
        const p = panel.refresh();
        proj = 'other';
        release();
        await p;
        expect($('cohortSubmitBtn').disabled).toBe(true);
        expect($('pilotStateLine').textContent).not.toContain('done');
    });
});

describe('project switch', () => {
    function twoProj(statesByProj) {
        let proj = 'A';
        const urls = [];
        const fetchJson = vi.fn(async (url) => {
            urls.push(url);
            const pr = new URLSearchParams(url.split('?')[1]).get('project_id');
            if (url.startsWith('/cohort/pilot_state')) return statesByProj[pr];
            return { subjects: [{ id: 'sub-' + pr, sessions: 2 }], single_session: [], existing_pilot: 'sub-' + pr };
        });
        const panel = initPilotPanel({ containerId: 'pilotGatePanel', getParams: () => ({ project_id: proj, pipeline_id: 'a' }), fetchJson });
        return { panel, urls, setProj: (p) => { proj = p; }, fetchJson };
    }

    it('disables Submit immediately on a switch and refetches for the new project', async () => {
        const t = twoProj({ A: st('done'), B: st('not_run', { detail: 'Run it' }) });
        await t.panel.refresh();
        await t.panel.loadCandidates();
        expect($('cohortSubmitBtn').disabled).toBe(false);
        expect($('pilotSubject').value).toBe('sub-A');
        t.setProj('B');
        t.panel.paramsChanged();
        expect($('cohortSubmitBtn').disabled).toBe(true);
        expect($('pilotSubject').value).toBe('');
        await flush();
        expect(t.urls.some((u) => u.startsWith('/cohort/pilot_state') && u.includes('project_id=B'))).toBe(true);
        expect($('pilotSubject').value).toBe('sub-B');
        expect($('cohortSubmitBtn').disabled).toBe(true);
    });

    it('updateSubmitGate itself notices a changed project', async () => {
        const t = twoProj({ A: st('done'), B: st('not_run') });
        await t.panel.refresh();
        t.setProj('B');
        t.panel.updateSubmitGate();
        expect($('cohortSubmitBtn').disabled).toBe(true);
    });

    it('ignores a response for A that lands after the switch', async () => {
        let release;
        const gate = new Promise((r) => { release = r; });
        let proj = 'A';
        const fetchJson = vi.fn(async (url) => {
            if (url.startsWith('/cohort/pilot_state') && url.includes('project_id=A')) { await gate; return st('done'); }
            if (url.startsWith('/cohort/pilot_state')) return st('not_run');
            return CANDS;
        });
        const panel = initPilotPanel({ containerId: 'pilotGatePanel', getParams: () => ({ project_id: proj, pipeline_id: 'a' }), fetchJson });
        const p = panel.refresh();
        proj = 'B';
        panel.paramsChanged();
        release();
        await p;
        await flush();
        expect($('cohortSubmitBtn').disabled).toBe(true);
        expect($('pilotStateLine').textContent).toContain('not_run');
    });
});

describe('Pilot status', () => {
    it('is hidden when not_run, visible otherwise, and posts a pilot status run', async () => {
        const onJobStarted = vi.fn();
        const { panel, calls } = make({ state: st('running'), onJobStarted, post: { '/cohort/run': { job_id: 's1' } } });
        await panel.refresh();
        expect($('pilotStatusBtn').hidden).toBe(false);
        panel.renderState(st('not_run'));
        expect($('pilotStatusBtn').hidden).toBe(true);
        panel.renderState(st('running'));
        await panel.pilotStatus();
        const c = calls.find((x) => x.url === '/cohort/run');
        expect(JSON.parse(c.init.body)).toEqual({ command: 'status', pilot: true, project_id: 'p', pipeline_id: 'a' });
        expect(onJobStarted).toHaveBeenCalledWith(expect.objectContaining({ job_id: 's1' }), 'status');
    });
});

describe('Run pilot disabling', () => {
    it('is disabled while running and not re-enabled by a finished request', async () => {
        const { panel } = make({ state: st('running'), post: { '/cohort/run': { job_id: 'j' } } });
        await panel.loadCandidates();
        await panel.refresh();
        expect($('pilotRunBtn').disabled).toBe(true);
        $('pilotSubject').value = 'sub-01';
        await panel.runPilot();
        expect($('pilotRunBtn').disabled).toBe(true);
    });

    it('is disabled while a cohort job is tracked and runPilot sends nothing', async () => {
        let busy = true;
        const { panel, calls } = make({ isBusy: () => busy });
        await panel.loadCandidates();
        await panel.refresh();
        expect($('pilotRunBtn').disabled).toBe(true);
        await panel.runPilot();
        expect(calls.find((x) => x.url === '/cohort/run')).toBeUndefined();
        busy = false;
        panel.updateSubmitGate();
        expect($('pilotRunBtn').disabled).toBe(false);
    });
});

describe('ordering and captured params', () => {
    it('an older refresh landing later does not overwrite a newer one', async () => {
        const rel = [];
        const fetchJson = vi.fn((url) => {
            if (!url.startsWith('/cohort/pilot_state')) return Promise.resolve(CANDS);
            return new Promise((r) => rel.push(r));
        });
        const panel = initPilotPanel({ containerId: 'pilotGatePanel', getParams: () => ({ project_id: 'p', pipeline_id: 'a' }), fetchJson });
        const p1 = panel.refresh();
        const p2 = panel.refresh();
        rel[1](st('done'));
        rel[0](st('not_run'));
        await Promise.all([p1, p2]);
        expect($('pilotStateLine').textContent).toContain('done');
    });

    it('waive uses params captured before confirm and ignores the response after a switch', async () => {
        let proj = 'A';
        const bodies = [];
        const fetchJson = vi.fn(async (url, init) => {
            if (init) bodies.push(JSON.parse(init.body));
            return st('waived');
        });
        const panel = initPilotPanel({ containerId: 'pilotGatePanel', getParams: () => ({ project_id: proj, pipeline_id: 'a' }), fetchJson });
        window.confirm = vi.fn(() => { proj = 'B'; return true; });
        await panel.waive();
        expect(bodies[0].project_id).toBe('A');
        expect($('cohortSubmitBtn').disabled).toBe(true);
    });
});

describe('Submit busy lock', () => {
    it('keeps Submit disabled while a job is tracked, even when done or dry-run', async () => {
        let busy = true;
        const { panel } = make({ state: st('done'), isBusy: () => busy });
        await panel.refresh();
        expect($('cohortSubmitBtn').disabled).toBe(true);
        expect($('cohortSubmitBtn').title).toContain('job');
        $('cohortDryRun').checked = true;
        panel.updateSubmitGate();
        expect($('cohortSubmitBtn').disabled).toBe(true);
        busy = false;
        panel.updateSubmitGate();
        expect($('cohortSubmitBtn').disabled).toBe(false);
    });
});

describe('canRun hook', () => {
    it('false blocks run and waive without any POST', async () => {
        const { panel, calls } = make({ canRun: () => false });
        await panel.loadCandidates();
        await panel.runPilot();
        await panel.waive();
        expect(calls.filter((c) => c.init)).toEqual([]);
    });

    it('true proceeds', async () => {
        const { panel, calls } = make({ canRun: () => true, post: { '/cohort/run': { job_id: 'j' }, '/cohort/pilot_waive': st('waived') } });
        await panel.loadCandidates();
        await panel.runPilot();
        await panel.waive();
        expect(calls.some((c) => c.url === '/cohort/run')).toBe(true);
        expect(calls.some((c) => c.url.startsWith('/cohort/pilot_waive'))).toBe(true);
    });
});
