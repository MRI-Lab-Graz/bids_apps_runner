import { describe, it, expect, beforeEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('step_status.js');
loadScript('step_bar.js');

const FIXTURE = `
<div id="stepBar"></div>
<div id="acc">
  <section class="main-accordion-item">
    <div class="section-header main-accordion-header" data-step="1" aria-expanded="false">Step 1 · Project &amp; preset</div>
    <div class="main-accordion-body"></div>
  </section>
  <section class="main-accordion-item">
    <div class="section-header main-accordion-header" data-step="2" aria-expanded="false">Step 2 · Data</div>
    <div class="main-accordion-body"><input id="bids_folder"></div>
  </section>
  <section class="main-accordion-item">
    <div class="section-header main-accordion-header" data-step="4" aria-expanded="false">Step 4 · Resources</div>
    <div class="main-accordion-body"><div id="hpcRunPanel" style="display:none"><input id="hpc_mem"></div></div>
  </section>
</div>`;

const ok = (id, extra = {}) => ({ id, label: id, ok: true, blocking: true, ...extra });
const bad = (id, extra = {}) => ({ id, label: 'Label ' + id, ok: false, blocking: true, ...extra });

function make(over = {}) {
    const opts = {
        containerId: 'stepBar',
        getClientRunner: () => ({ checks: [ok('project'), ok('pipeline'), ok('bids'), ok('output'), ok('container'), ok('options'), ok('fs_license')] }),
        getClientHpc: () => ({ checks: [ok('project'), ok('hpc_partition'), ok('hpc_time'), ok('hpc_mem'), ok('hpc_cpus'), ok('hpc_environment'), ok('datalad_ssh'), ok('hpc_dirty'), ok('hpc_form')] }),
        getParams: () => ({ project_id: 'p', pipeline_id: 'a' }),
        fetchFs: () => Promise.resolve({ ok: true, json: async () => ({ ready: true, checks: [ok('bids_exists')] }) }),
        ...over,
    };
    return initStepBar(opts);
}
const flush = () => new Promise((r) => setTimeout(r, 0));
const states = () => [...document.querySelectorAll('#stepBar .step-pill')].map((p) => p.className.match(/step-(green|red|grey)/)[1]);

beforeEach(() => { document.body.innerHTML = FIXTURE; });

describe('step bar', () => {
    it('renders five pills, all grey before any server source loads', () => {
        const bar = make();
        bar.refresh();
        expect(states()).toEqual(['grey', 'grey', 'grey', 'grey', 'grey']);
        const p = document.querySelector('.step-pill');
        expect(p.getAttribute('aria-label')).toMatch(/grey/);
        expect(p.title).toBe('Project & preset');
    });

    it('renders state classes from merged checks', async () => {
        const bar = make();
        bar.setServer('serverLocal', { ready: true, checks: [ok('container_file')] });
        bar.setServer('serverCohort', { ready: true, checks: [ok('datalad_compute')] });
        bar.refresh(); await flush();
        expect(states()).toEqual(['green', 'green', 'green', 'green', 'green']);
        bar.setServer('serverLocal', { ready: false, checks: [bad('container_file')] });
        expect(states()[1]).toBe('red');
    });

    it('fetchFs rejection => data step grey, never green', async () => {
        const bar = make({ fetchFs: () => Promise.reject(new Error('boom')) });
        bar.setServer('serverLocal', { ready: true, checks: [] });
        bar.setServer('serverCohort', { ready: true, checks: [ok('datalad_compute')] });
        bar.refresh(); await flush();
        expect(states()[1]).toBe('grey');
    });

    it('non-OK fs response => data step grey', async () => {
        const bar = make({ fetchFs: () => Promise.resolve({ ok: false, json: async () => ({}) }) });
        bar.setServer('serverLocal', { ready: true, checks: [] });
        bar.setServer('serverCohort', { ready: true, checks: [] });
        bar.refresh(); await flush();
        expect(states()[1]).toBe('grey');
    });

    it('ignores a late fs response from an older refresh', async () => {
        const resolvers = [];
        const bar = make({ fetchFs: () => new Promise((r) => resolvers.push(r)) });
        bar.setServer('serverLocal', { ready: true, checks: [] });
        bar.setServer('serverCohort', { ready: true, checks: [] });
        bar.refresh(); bar.refresh();
        const resp = (c) => ({ ok: true, json: async () => ({ ready: true, checks: [c] }) });
        resolvers[1](resp(ok('bids_exists')));
        await flush();
        expect(states()[1]).toBe('green');
        resolvers[0](resp(bad('bids_exists')));
        await flush();
        expect(states()[1]).toBe('green');
    });

    it('setServer(source, null) greys the steps that source feeds', () => {
        const bar = make();
        bar.setServer('serverLocal', { ready: true, checks: [] });
        bar.setServer('serverCohort', { ready: true, checks: [ok('datalad_compute')] });
        bar.setServer('serverCohort', null);
        expect(states()[4]).toBe('grey');
    });

    it('unknown fs check renders grey', async () => {
        const bar = make({ fetchFs: () => Promise.resolve({ ok: true, json: async () => ({ ready: false, checks: [{ ...bad('bids_exists'), state: 'unknown' }] }) }) });
        bar.setServer('serverLocal', { ready: true, checks: [] });
        bar.setServer('serverCohort', { ready: true, checks: [] });
        bar.refresh(); await flush();
        expect(states()[1]).toBe('grey');
    });

    it('section-header badges mirror step state and are replaced, not appended', async () => {
        const bar = make();
        bar.setServer('serverLocal', { ready: true, checks: [bad('container_file')] });
        bar.setServer('serverCohort', { ready: true, checks: [] });
        bar.refresh(); await flush(); bar.refresh(); await flush();
        const h2 = document.querySelector('.section-header[data-step="2"]');
        expect(h2.querySelectorAll('.step-header-badge')).toHaveLength(1);
        expect(h2.querySelector('.step-header-badge').className).toContain('step-red');
        const h1 = document.querySelector('.section-header[data-step="1"]');
        expect(h1.querySelector('.step-header-badge').className).toContain('step-green');
    });

    it('clicking the badge still toggles the accordion (no stopPropagation)', () => {
        const bar = make();
        bar.refresh();
        const h = document.querySelector('.section-header[data-step="1"]');
        const spy = vi.fn();
        h.addEventListener('click', spy);
        h.querySelector('.step-header-badge').click();
        expect(spy).toHaveBeenCalled();
    });

    it('detail list lists failing checks with a go-to-field button', async () => {
        const bar = make();
        bar.setServer('serverLocal', { ready: true, checks: [bad('container_file')] });
        bar.setServer('serverCohort', { ready: true, checks: [] });
        bar.refresh(); await flush();
        document.querySelectorAll('.step-pill')[1].click();
        const btn = document.querySelector('#stepBar .step-goto');
        expect(btn).not.toBeNull();
    });

    it('refreshClient re-reads client sources without fetching fs', () => {
        const fetchFs = vi.fn(() => new Promise(() => {}));
        let runner = [ok('project'), ok('pipeline')];
        const bar = make({ fetchFs, getClientRunner: () => ({ checks: runner }) });
        bar.refreshClient();
        expect(fetchFs).not.toHaveBeenCalled();
        expect(document.querySelectorAll('.step-pill')).toHaveLength(5);
    });

    it('Recheck button calls fetchFs again', async () => {
        const fetchFs = vi.fn(() => Promise.resolve({ ok: true, json: async () => ({ ready: true, checks: [] }) }));
        const bar = make({ fetchFs });
        bar.refresh(); await flush();
        document.querySelector('#stepBar .step-recheck').click();
        expect(fetchFs).toHaveBeenCalledTimes(2);
    });

    it('jumpToField opens the closed accordion item and returns true; unknown id false', () => {
        const bar = make();
        expect(bar.jumpToField('bids_folder')).toBe(true);
        const item = document.getElementById('bids_folder').closest('.main-accordion-item');
        expect(item.classList.contains('is-open')).toBe(true);
        expect(item.querySelector('.main-accordion-header').getAttribute('aria-expanded')).toBe('true');
        expect(bar.jumpToField('nope')).toBe(false);
    });

    it('jumpToField returns false for a field inside a hidden panel', () => {
        const bar = make();
        expect(bar.jumpToField('hpc_mem')).toBe(false);
    });

    describe('project switch (I1)', () => {
        function withProject() {
            const cur = { project_id: 'A', pipeline_id: 'a' };
            const bar = make({ getParams: () => cur });
            bar.setServer('serverLocal', { ready: true, checks: [ok('container_file')] }, { project_id: 'A', pipeline_id: 'a' });
            bar.setServer('serverCohort', { ready: true, checks: [ok('datalad_compute')] }, { project_id: 'A', pipeline_id: 'a' });
            bar.refresh();
            return { cur, bar };
        }

        it('projectChanged greys server-fed steps until a payload for the NEW project arrives', async () => {
            const { cur, bar } = withProject();
            await flush();
            expect(states()).toEqual(['green', 'green', 'green', 'green', 'green']);
            cur.project_id = 'B';
            bar.projectChanged();
            expect(states().every((x) => x === 'grey')).toBe(true);
            bar.setServer('serverLocal', { ready: true, checks: [ok('container_file')] }, { project_id: 'B', pipeline_id: 'a' });
            bar.setServer('serverCohort', { ready: true, checks: [ok('datalad_compute')] }, { project_id: 'B', pipeline_id: 'a' });
            bar.refresh(); await flush();
            expect(states()).toEqual(['green', 'green', 'green', 'green', 'green']);
        });

        it('a late payload for the OLD project is ignored', async () => {
            const { cur, bar } = withProject();
            await flush();
            cur.project_id = 'B';
            bar.projectChanged();
            bar.setServer('serverLocal', { ready: true, checks: [ok('container_file')] }, { project_id: 'A', pipeline_id: 'a' });
            bar.setServer('serverCohort', { ready: true, checks: [ok('datalad_compute')] }, { project_id: 'A' });
            expect(states().every((x) => x === 'grey')).toBe(true);
            cur.pipeline_id = 'z';
            bar.setServer('serverLocal', { ready: true, checks: [] }, { project_id: 'B', pipeline_id: 'a' });
            expect(states().every((x) => x === 'grey')).toBe(true);
        });

        it('a project change seen by refresh greys servers and drops an in-flight old fs response', async () => {
            const cur = { project_id: 'A' };
            let resolve;
            const bar = make({ getParams: () => cur, fetchFs: () => new Promise((r) => { resolve = r; }) });
            bar.refresh();
            cur.project_id = 'B';
            bar.refreshClient();
            resolve({ ok: true, json: async () => ({ ready: true, checks: [ok('bids_exists')] }) });
            await flush();
            expect(states()[1]).toBe('grey');
        });
    });

    describe('detail text and escaping', () => {
        it('shows failNote for client checks and detail for server checks', async () => {
            const bar = make({
                getClientRunner: () => ({ checks: [ok('project'), ok('pipeline'), bad('bids', { failNote: 'folder is empty' })] }),
            });
            bar.setServer('serverLocal', { ready: false, checks: [bad('container_file', { detail: 'No such file' })] });
            bar.setServer('serverCohort', { ready: true, checks: [] });
            bar.refresh(); await flush();
            document.querySelectorAll('.step-pill')[1].click();
            const txt = document.querySelector('.step-detail').textContent;
            expect(txt).toContain('folder is empty');
            expect(txt).toContain('No such file');
        });

        it('escapes quotes and tags in labels, titles and field ids', async () => {
            const bar = make({
                getClientRunner: () => ({ checks: [ok('project'), ok('pipeline'), bad('bids', { label: 'a"b\'c<script>x</script>', failNote: '"><img src=x>' })] }),
            });
            bar.refresh(); await flush();
            document.querySelectorAll('.step-pill')[1].click();
            expect(document.querySelector('#stepBar script')).toBeNull();
            expect(document.querySelector('#stepBar img')).toBeNull();
            expect(document.querySelector('.step-detail li').textContent).toContain('a"b\'c<script>x</script>');
        });
    });

    it('a rejected (aborted) fetch is treated as failed and the next poll tick runs again', async () => {
        vi.useFakeTimers();
        try {
            const fetchFs = vi.fn(() => Promise.reject(new DOMException('timeout', 'TimeoutError')));
            const bar = make({ fetchFs });
            bar.setServer('serverLocal', { ready: true, checks: [] });
            bar.setServer('serverCohort', { ready: true, checks: [] });
            bar.refresh();
            await vi.advanceTimersByTimeAsync(0);
            expect(states()[1]).toBe('grey');
            bar.startPolling(1000);
            await vi.advanceTimersByTimeAsync(1000);
            expect(fetchFs).toHaveBeenCalledTimes(2);
            await vi.advanceTimersByTimeAsync(1000);
            expect(fetchFs).toHaveBeenCalledTimes(3);
            bar.stopPolling();
        } finally { vi.useRealTimers(); }
    });
    it('esc() round-trips a hostile string through title/aria-label/data-field attributes', () => {
        const nasty = `a"b'c<script>x</script>`;
        const bar = make({ getClientRunner: () => ({ checks: [ok('project')] }) });
        // hostile fieldId can only arrive via an unmapped table entry; poke the table
        CHECK_TABLE.__nasty = { step: 2, fieldId: nasty };
        _ALIAS_INDEX.__nasty = '__nasty';
        bar.setServer('serverLocal', { checks: [ok('project'), { id: '__nasty', label: nasty, ok: false, blocking: true, detail: nasty }] });
        document.querySelector('.step-pill[data-step="2"]').click();
        const go = document.querySelector('#stepBar .step-goto');
        expect(go.getAttribute('data-field')).toBe(nasty);
        expect([...go.attributes].map((a) => a.name).sort()).toEqual(['class', 'data-field', 'type']);
        expect(document.querySelectorAll('#stepBar script').length).toBe(0);
        expect(document.querySelector('#stepBar li').textContent).toContain(nasty);
        delete CHECK_TABLE.__nasty;
        delete _ALIAS_INDEX.__nasty;
    });

    it('a throwing client source greys that source only and does not break refresh', async () => {
        const bar = make({ getClientRunner: () => { throw new Error('boom'); } });
        const err = vi.spyOn(console, 'error').mockImplementation(() => {});
        bar.setServer('serverLocal', { checks: [ok('project'), ok('container_file')] });
        await bar.refresh();
        await flush();
        expect(err).toHaveBeenCalled();
        const s = states();
        expect(s).toHaveLength(5);
        // clientHpc and serverLocal still fed (step 4 can be green via hpc checks), clientRunner feeds 1-3 -> not green
        expect(s[2]).toBe('grey');
        err.mockRestore();
    });

    it('a render() throw after the fs await does not stall later polls', async () => {
        vi.useFakeTimers();
        const err = vi.spyOn(console, 'error').mockImplementation(() => {});
        let calls = 0;
        const bar = make({ fetchFs: () => { calls++; return Promise.resolve({ ok: true, json: async () => ({ checks: [ok('bids_exists')] }) }); } });
        const el = document.getElementById('stepBar');
        const orig = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
        let sets = 0;
        let thrown = false;
        // sets 1-2 are the sync renders in refresh(); set 3 is the render after the await
        Object.defineProperty(el, 'innerHTML', { configurable: true, get() { return orig.get.call(this); }, set(v) { sets++; if (sets === 3) { thrown = true; throw new Error('render boom'); } orig.set.call(this, v); } });
        bar.startPolling(1000);
        await vi.advanceTimersByTimeAsync(1000);
        expect(thrown).toBe(true);
        const before = calls;
        await vi.advanceTimersByTimeAsync(1000);
        bar.stopPolling();
        vi.useRealTimers();
        err.mockRestore();
        expect(calls).toBeGreaterThan(before);
    });
});
