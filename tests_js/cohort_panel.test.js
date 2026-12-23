import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { loadScript } from './helpers/loadScript.js';

const FIXTURE_HTML = `
    <input id="cohort_max_concurrent" value="50">
    <input id="cohort_batch_size" value="10">
    <div id="cohortStoragePanel" style="display:none;">
        <span id="cohortStorageBadge"></span>
        <div id="cohortStorageDetail"></div>
        <div id="cohortStorageForceUnverifiedWrap" style="display:none;">
            <input type="checkbox" id="cohortStorageForceUnverified">
            <label id="cohortStorageForceUnverifiedLabel"></label>
        </div>
        <button id="cohortCleanupStorageBtn" style="display:none;"></button>
    </div>
    <input type="checkbox" id="cohortDryRun">
    <input type="checkbox" id="cohortResume">
    <button id="cohortSetupBtn"></button>
    <button id="cohortSubmitBtn"></button>
    <button id="cohortStatusBtn"></button>
    <button id="cohortSubmitSubregionsBtn"></button>
    <button id="cohortCancelBtn" style="display:none;"></button>
    <div id="cohortStatusBadge" style="display:none;">
        <span id="cohortBadge"></span>
        <span id="cohortStatusMsg"></span>
    </div>
    <pre id="cohortConfigPreview" style="display:none;"></pre>
`;

beforeEach(() => {
    document.body.innerHTML = FIXTURE_HTML;
    window.lastProjectId = 'proj-1';
    window.currentPipelineId = 'default';
    window.logHPC = vi.fn();
    window.escapeHtml = (s) => s;
    window._requireSavedProjectForHpc = vi.fn().mockReturnValue(true);
    loadScript('missing_items.js');
    loadScript('cohort_panel.js');
});

describe('checkCohortStorageSync', () => {
    it('shows "Fully synced & complete" and the cleanup button when can_reclaim is true', async () => {
        window.fetch = vi.fn().mockResolvedValue({
            json: () => Promise.resolve({
                output_cloned: true,
                can_reclaim: true,
                output_sync: { ok: true, uncommitted: 0, unpushed: 0 },
                completeness: { ok: true, supported: true, pipeline: 'qsiprep', missing_items: [] },
            }),
        });

        await checkCohortStorageSync();

        expect(document.getElementById('cohortStorageBadge').textContent).toBe('Fully synced & complete');
        expect(document.getElementById('cohortCleanupStorageBtn').style.display).toBe('inline-flex');
        expect(document.getElementById('cohortStorageForceUnverifiedWrap').style.display).toBe('none');
    });

    it('shows missing items and an overridable checkbox when the pipeline output is incomplete', async () => {
        window.fetch = vi.fn().mockResolvedValue({
            json: () => Promise.resolve({
                output_cloned: true,
                can_reclaim: false,
                output_sync: { ok: true, uncommitted: 0, unpushed: 0 },
                completeness: {
                    ok: false,
                    supported: true,
                    pipeline: 'qsiprep',
                    missing_items: ['[ERROR] DWI directory missing for session with DWI data in other sessions:\n    Subject:  sub-01\n    Session:  ses-2'],
                },
            }),
        });

        await checkCohortStorageSync();

        expect(document.getElementById('cohortStorageBadge').textContent).toBe('Incomplete output');
        expect(document.getElementById('cohortCleanupStorageBtn').style.display).toBe('none');
        expect(document.getElementById('cohortStorageDetail').innerHTML).toContain('sub-01');

        // Overridable: checking the box (operator knows why, e.g. excluded
        // subjects) reveals the cleanup button.
        const forceWrap = document.getElementById('cohortStorageForceUnverifiedWrap');
        expect(forceWrap.style.display).toBe('block');
        expect(document.getElementById('cohortStorageForceUnverifiedLabel').textContent).toContain('incomplete');

        const forceCheckbox = document.getElementById('cohortStorageForceUnverified');
        forceCheckbox.checked = true;
        forceCheckbox.onchange();
        expect(document.getElementById('cohortCleanupStorageBtn').style.display).toBe('inline-flex');
    });

    it('shows the force-unverified checkbox for pipelines with no automated checker, and reveals cleanup when checked', async () => {
        window.fetch = vi.fn().mockResolvedValue({
            json: () => Promise.resolve({
                output_cloned: true,
                can_reclaim: false,
                output_sync: { ok: true, uncommitted: 0, unpushed: 0 },
                completeness: {
                    ok: false,
                    supported: false,
                    pipeline: 'custom_app',
                    missing_items: [],
                    error: "No automated output-completeness checker is available for pipeline 'custom_app'.",
                },
            }),
        });

        await checkCohortStorageSync();

        expect(document.getElementById('cohortStorageBadge').textContent).toBe('Unverified');
        expect(document.getElementById('cohortCleanupStorageBtn').style.display).toBe('none');
        const forceWrap = document.getElementById('cohortStorageForceUnverifiedWrap');
        expect(forceWrap.style.display).toBe('block');

        const forceCheckbox = document.getElementById('cohortStorageForceUnverified');
        forceCheckbox.checked = true;
        forceCheckbox.onchange();
        expect(document.getElementById('cohortCleanupStorageBtn').style.display).toBe('inline-flex');
    });

    it('shows "Not synced" with counts and hides the button when can_reclaim is false', async () => {
        window.fetch = vi.fn().mockResolvedValue({
            json: () => Promise.resolve({
                output_cloned: true,
                can_reclaim: false,
                output_sync: { ok: false, uncommitted: 3, unpushed: 2, error: null },
            }),
        });

        await checkCohortStorageSync();

        expect(document.getElementById('cohortStorageBadge').textContent).toBe('Not synced');
        expect(document.getElementById('cohortCleanupStorageBtn').style.display).toBe('none');
        const detail = document.getElementById('cohortStorageDetail').textContent;
        expect(detail).toContain('3 uncommitted');
        expect(detail).toContain('2 unpushed');
    });

    it('shows "Not cloned" when the output dataset has no clone yet', async () => {
        window.fetch = vi.fn().mockResolvedValue({
            json: () => Promise.resolve({ output_cloned: false, can_reclaim: false }),
        });

        await checkCohortStorageSync();

        expect(document.getElementById('cohortStorageBadge').textContent).toBe('Not cloned');
        expect(document.getElementById('cohortCleanupStorageBtn').style.display).toBe('none');
    });

    it('does nothing when no project is loaded', async () => {
        window.lastProjectId = null;
        window.fetch = vi.fn();

        await checkCohortStorageSync();

        expect(window.fetch).not.toHaveBeenCalled();
    });
});

describe('cleanupCohortLocalStorage', () => {
    it('does not call fetch when the user cancels the confirmation', async () => {
        window.confirm = vi.fn().mockReturnValue(false);
        window.fetch = vi.fn();

        await cleanupCohortLocalStorage();

        expect(window.fetch).not.toHaveBeenCalled();
    });

    it('posts to /cohort/cleanup_local_storage and re-checks sync status when confirmed', async () => {
        window.confirm = vi.fn().mockReturnValue(true);
        const fetchMock = vi.fn()
            .mockResolvedValueOnce({ json: () => Promise.resolve({ ok: true }) })
            .mockResolvedValueOnce({ json: () => Promise.resolve({ output_cloned: true, can_reclaim: true }) });
        window.fetch = fetchMock;

        await cleanupCohortLocalStorage();

        expect(fetchMock).toHaveBeenCalledTimes(2);
        const [url, options] = fetchMock.mock.calls[0];
        expect(url).toBe('/cohort/cleanup_local_storage');
        expect(options.method).toBe('POST');
        expect(JSON.parse(options.body)).toMatchObject({ project_id: 'proj-1' });
        expect(fetchMock.mock.calls[1][0]).toContain('/cohort/check_storage_sync');
        expect(document.getElementById('cohortCleanupStorageBtn').disabled).toBe(false);
    });

    it('sends force_incomplete_output (not force_unverified) when overriding an incomplete-but-known pipeline', async () => {
        window.fetch = vi.fn().mockResolvedValue({
            json: () => Promise.resolve({
                output_cloned: true,
                can_reclaim: false,
                output_sync: { ok: true, uncommitted: 0, unpushed: 0 },
                completeness: { ok: false, supported: true, pipeline: 'qsiprep', missing_items: ['[ERROR] sub-99 excluded'] },
            }),
        });
        await checkCohortStorageSync();
        document.getElementById('cohortStorageForceUnverified').checked = true;

        window.confirm = vi.fn().mockReturnValue(true);
        const fetchMock = vi.fn()
            .mockResolvedValueOnce({ json: () => Promise.resolve({ ok: true }) })
            .mockResolvedValueOnce({ json: () => Promise.resolve({ output_cloned: true, can_reclaim: true }) });
        window.fetch = fetchMock;

        await cleanupCohortLocalStorage();

        const [, options] = fetchMock.mock.calls[0];
        const body = JSON.parse(options.body);
        expect(body.force_incomplete_output).toBe(true);
        expect(body.force_unverified).toBe(false);
        expect(window.confirm.mock.calls[0][0]).toContain('INCOMPLETE');
    });

    it('sends force_unverified (not force_incomplete_output) when overriding an unsupported pipeline', async () => {
        window.fetch = vi.fn().mockResolvedValue({
            json: () => Promise.resolve({
                output_cloned: true,
                can_reclaim: false,
                output_sync: { ok: true, uncommitted: 0, unpushed: 0 },
                completeness: { ok: false, supported: false, pipeline: 'custom_app', missing_items: [], error: 'no checker' },
            }),
        });
        await checkCohortStorageSync();
        document.getElementById('cohortStorageForceUnverified').checked = true;

        window.confirm = vi.fn().mockReturnValue(true);
        const fetchMock = vi.fn()
            .mockResolvedValueOnce({ json: () => Promise.resolve({ ok: true }) })
            .mockResolvedValueOnce({ json: () => Promise.resolve({ output_cloned: true, can_reclaim: true }) });
        window.fetch = fetchMock;

        await cleanupCohortLocalStorage();

        const [, options] = fetchMock.mock.calls[0];
        const body = JSON.parse(options.body);
        expect(body.force_unverified).toBe(true);
        expect(body.force_incomplete_output).toBe(false);
    });
});

describe('runCohort', () => {
    it('sends batch_size alongside max_concurrent in the /cohort/run POST body', async () => {
        document.getElementById('cohort_batch_size').value = '15';
        const fetchMock = vi.fn().mockResolvedValue({
            ok: true,
            json: () => Promise.resolve({ job_id: 'job-1' }),
        });
        window.fetch = fetchMock;
        vi.useFakeTimers();

        await runCohort('submit');

        expect(fetchMock).toHaveBeenCalledTimes(1);
        const [url, options] = fetchMock.mock.calls[0];
        expect(url).toBe('/cohort/run');
        const body = JSON.parse(options.body);
        expect(body.batch_size).toBe('15');
        expect(body.max_concurrent).toBe('50');

        vi.useRealTimers();
    });

    it('defaults batch_size to 10 when the field is empty', async () => {
        document.getElementById('cohort_batch_size').value = '';
        const fetchMock = vi.fn().mockResolvedValue({
            ok: true,
            json: () => Promise.resolve({ job_id: 'job-1' }),
        });
        window.fetch = fetchMock;
        vi.useFakeTimers();

        await runCohort('submit');

        const body = JSON.parse(fetchMock.mock.calls[0][1].body);
        expect(body.batch_size).toBe(10);

        vi.useRealTimers();
    });
});

describe('previewCohortConfig', () => {
    it('includes batch_size in the /cohort/preview_config query params', async () => {
        document.getElementById('cohort_batch_size').value = '20';
        const fetchMock = vi.fn().mockResolvedValue({
            ok: true,
            json: () => Promise.resolve({ config: { hpc: { batch_size: 20 } } }),
        });
        window.fetch = fetchMock;

        await previewCohortConfig();

        expect(fetchMock).toHaveBeenCalledTimes(1);
        const [url] = fetchMock.mock.calls[0];
        expect(url).toContain('batch_size=20');
    });
});

describe('toggleCohortPanel', () => {
    // The datalad-slurm "open jobs" check is gone with datalad-slurm itself:
    // annex-slurm keeps no bookkeeping DB (SLURM's own squeue/sacct is the
    // only job state), so there is nothing stuck to detect or close.
    beforeEach(() => {
        // Includes the old open-jobs panel markup: with it present the old
        // code reaches fetch(); without it the check bails out early and this
        // test could not tell old from new.
        document.body.insertAdjacentHTML('beforeend', `
            <div id="cohortPanelBody" style="display:none;"></div>
            <span id="cohortPanelIcon"></span>
            <div id="cohortJobsPanel"><span id="cohortJobsBadge"></span>
                <div id="cohortJobsDetail"></div><button id="cohortCloseJobsBtn"></button></div>`);
    });

    it('dispatches no repository checks when opened (the button does that)', async () => {
        window.fetch = vi.fn().mockResolvedValue({ json: () => Promise.resolve({}) });

        toggleCohortPanel();
        await Promise.resolve();

        expect(document.getElementById('cohortPanelBody').style.display).toBe('block');
        expect(window.fetch).not.toHaveBeenCalled();
    });

    it('no longer defines the open-jobs functions', () => {
        expect(typeof window.checkCohortOpenJobs).toBe('undefined');
        expect(typeof window.closeCohortOpenJobs).toBe('undefined');
    });
});

describe('_cohortSetDone', () => {
    it('re-reads cohort readiness at once, after reporting the job', () => {
        const calls = [];
        window.step5Flow = { jobDone: () => calls.push('jobDone') };
        window.stepBar = { panels: { cohort: { refresh: () => calls.push('refresh') } } };
        _cohortSetDone('completed', 'setup');
        expect(calls).toEqual(['jobDone', 'refresh']);
        delete window.stepBar;
        delete window.step5Flow;
    });

    it('shows the final status without throwing (no leftover open-jobs call)', () => {
        expect(() => _cohortSetDone('completed', 'submit')).not.toThrow();
        expect(document.getElementById('cohortBadge').textContent).toBe('completed');
        expect(document.getElementById('cohortStatusMsg').textContent).toBe('submit finished');
        expect(document.getElementById('cohortSubmitBtn').disabled).toBe(false);
    });
});

describe('runCohort (pilot moved to the pilot panel)', () => {
    it('does not send a pilot flag and tracks the started job', async () => {
        vi.useFakeTimers();
        window.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ job_id: 'j9' }) });
        await runCohort('submit');
        const body = JSON.parse(window.fetch.mock.calls[0][1].body);
        expect(body.pilot).toBeUndefined();
        expect(window.logHPC).toHaveBeenCalledWith('Job started: j9');
        cancelCohort();
        vi.useRealTimers();
    });

    it('resolves the job as failed on a non-JSON reply', async () => {
        window.step5Flow = { jobStarted: vi.fn(), jobDone: vi.fn(), refresh: vi.fn() };
        window.fetch = vi.fn().mockResolvedValue({ ok: false, status: 500, json: () => Promise.reject(new SyntaxError('Unexpected token <')) });
        await runCohort('submit');
        expect(window.step5Flow.jobDone).toHaveBeenCalledWith('failed');
        expect(document.getElementById('cohortSubmitBtn').disabled).toBe(false);
        expect(window.logHPC).toHaveBeenCalledWith(expect.stringContaining('500'), true);
        delete window.step5Flow;
    });

    it('re-applies the pilot gate when a job finishes', () => {
        window.pilotPanel = { updateSubmitGate: vi.fn() };
        _cohortSetDone('completed', 'submit');
        expect(window.pilotPanel.updateSubmitGate).toHaveBeenCalled();
        delete window.pilotPanel;
    });
});

describe('storage result after a project/pipeline switch', () => {
    const el = (id) => document.getElementById(id);
    const reply = { output_cloned: true, can_reclaim: true, output_sync: { ok: true } };
    const render = async () => {
        window.fetch = vi.fn().mockResolvedValue({ json: () => Promise.resolve(reply) });
        await checkCohortStorageSync();
        el('cohortStorageForceUnverified').checked = true;
        window.fetch.mockClear();
    };
    const expectReset = () => {
        expect(el('cohortStoragePanel').style.display).toBe('none');
        expect(el('cohortCleanupStorageBtn').style.display).toBe('none');
        expect(el('cohortStorageForceUnverified').checked).toBe(false);
        expect(window.fetch).not.toHaveBeenCalled();
    };

    it.each([['lastProjectId', 'proj-2'], ['currentPipelineId', 'other']])(
        'hides and resets the panel when %s changes, without checking', async (name, value) => {
            await render();
            window[name] = value;
            resetCohortStorageIfSwitched();
            expectReset();
        });

    it('keeps the panel when nothing switched (e.g. a save)', async () => {
        await render();
        resetCohortStorageIfSwitched();
        expect(el('cohortStoragePanel').style.display).toBe('block');
        expect(el('cohortCleanupStorageBtn').style.display).toBe('inline-flex');
    });

    it('drops a reply that arrives after the switch', async () => {
        let answer;
        window.fetch = vi.fn().mockReturnValue(new Promise((r) => { answer = r; }));
        const running = checkCohortStorageSync();
        window.lastProjectId = 'proj-2';
        resetCohortStorageIfSwitched();
        answer({ json: () => Promise.resolve(reply) });
        await running;
        expect(el('cohortStoragePanel').style.display).toBe('none');
        expect(el('cohortCleanupStorageBtn').style.display).toBe('none');
    });

    it('is reset by the pipeline fallback in project_loader.js', async () => {
        await render();
        loadScript('project_loader.js');
        document.body.insertAdjacentHTML('beforeend',
            '<div id="runnerPipelineSection"><select id="active_pipeline_select"></select></div>');
        window.currentProjectPipelines = { other: { name: 'Other' } };
        window.currentPipelineId = 'gone';
        renderPipelinePresetSelector();
        expect(window.currentPipelineId).toBe('other');
        expectReset();
    });

    it('is reset everywhere the pilot panel hears of a switch', () => {
        const src = fs.readFileSync(path.resolve(__dirname, '../static/js/project_loader.js'), 'utf8');
        const lines = src.split('\n');
        const hooks = lines.map((l, i) => [l, lines[i + 1]]).filter(([l]) => l.includes('pilotPanel.paramsChanged()'));
        expect(hooks.length).toBeGreaterThan(0);
        for (const [, next] of hooks) expect(next).toContain('resetCohortStorageIfSwitched()');
    });
});

describe('step 5 flow notifications', () => {
    beforeEach(() => {
        vi.useFakeTimers();
        window.step5Flow = { jobStarted: vi.fn(), jobDone: vi.fn(), refresh: vi.fn() };
    });
    afterEach(() => {
        vi.clearAllTimers();
        vi.useRealTimers();
        delete window.step5Flow;
    });

    it('reports a tracked job and its outcome', () => {
        cohortTrackJob('1', 'setup');
        expect(window.step5Flow.jobStarted).toHaveBeenCalledWith('setup', { dryRun: false });
        _cohortSetDone('failed', 'setup');
        expect(window.step5Flow.jobDone).toHaveBeenCalledWith('failed');
    });

    it('refreshes the flow on a project/pipeline switch, even with no storage result shown', () => {
        resetCohortStorageIfSwitched();
        expect(window.step5Flow.refresh).toHaveBeenCalled();
    });
});
