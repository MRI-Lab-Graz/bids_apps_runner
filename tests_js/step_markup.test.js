import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const html = fs.readFileSync(path.resolve(__dirname, '../templates/index.html'), 'utf8');
const doc = new DOMParser().parseFromString(html, 'text/html');
const runner = doc.getElementById('runnerTab');

const MAP = {
    'Container & Tools': 2, 'Data Locations': 2,
    'QSIRecon Settings': 3, 'App-Specific Arguments': 3, 'Custom Options & Mounts': 3,
    'Execution Parameters': 4, 'Runner Overrides': 4, 'Resource Controls': 4,
    'Execution': 5,
    'Resources (SLURM)': 4, 'Cohort run': 5,
};

describe('Run App step markup', () => {
    it('has #stepBar inside #runnerTab, above the scope notice', () => {
        const bar = runner.querySelector('#stepBar');
        expect(bar).not.toBeNull();
        const notice = runner.querySelector('#runnerProjectScopeNotice');
        expect(bar.compareDocumentPosition(notice) & 4).toBeTruthy(); // notice follows bar
    });

    it('marks all eleven section headers with data-step and "Step N · title"', () => {
        const headers = [...runner.querySelectorAll('.section-header')];
        expect(headers).toHaveLength(11);
        for (const h of headers) {
            const n = Number(h.getAttribute('data-step'));
            expect(n).toBeGreaterThanOrEqual(1);
            expect(n).toBeLessThanOrEqual(5);
            const label = h.cloneNode(true);
            label.querySelectorAll('.scope-tag').forEach((t) => t.remove());
            const m = label.textContent.trim().match(/^Step (\d) · (.+?)(\s+Documentation)?$/);
            expect(m, h.textContent).not.toBeNull();
            expect(Number(m[1])).toBe(n);
            expect(MAP[m[2].trim()]).toBe(n);
        }
    });

    it('loads step_status.js before step_bar.js', () => {
        const a = html.indexOf('js/step_status.js');
        const b = html.indexOf('js/step_bar.js');
        expect(a).toBeGreaterThan(-1);
        expect(b).toBeGreaterThan(a);
    });

    it('has no single-job submit path left', () => {
        for (const s of ['hpcSubmitBtn', 'hpcPreviewBtn', 'hpcJobLogPanel', 'submitHPCJob', 'toggleHPCPreview',
            'generate_hpc_script', 'submit_hpc_job', 'get_hpc_job_status', 'get_hpc_job_log']) {
            expect(html, s).not.toContain(s);
        }
    });

    it('wires step5_flow.js to the pilot panel, readiness and HPC preflight', () => {
        const tag = html.indexOf('js/step5_flow.js');
        expect(tag).toBeGreaterThan(-1);
        expect(tag).toBeLessThan(html.indexOf('js/pilot_panel.js'));
        expect(html.indexOf('window.step5Flow = initStep5Flow')).toBeLessThan(html.indexOf('window.pilotPanel = initPilotPanel'));
        for (const s of ['onState: (s) => window.step5Flow?.setPilot(s)', 'window.step5Flow?.setReadiness(d, p)',
            'window.step5Flow?.setReadiness(null, p)', 'window.step5Flow?.refresh()']) {
            expect(html, s).toContain(s);
        }
    });

    it('gives every HPC preflight check an id', () => {
        const start = html.indexOf('function evaluateHpcPreflight');
        const body = html.slice(start, html.indexOf('function updateHpcPreflightPanel', start));
        for (const id of ['project', 'hpc_partition', 'hpc_time', 'hpc_mem', 'hpc_cpus',
            'hpc_environment', 'datalad_ssh', 'hpc_dirty', 'hpc_form']) {
            expect(body).toContain(`id: '${id}'`);
        }
    });
    it.each(['.step-pill', '.step-green', '.step-red', '.step-grey', '.step-header-badge'])(
        'defines %s exactly once in index.html', (sel) => {
            const esc = sel.replace('.', '\\.');
            const n = (html.match(new RegExp('(^|[\\s,}])' + esc + '\\s*\\{', 'g')) || []).length;
            expect(n).toBe(1);
        });

    it('has one #saveBtn outside the tab panels and loads save_state.js after step_bar.js', () => {
        expect(html.match(/id="saveBtn"/g)).toHaveLength(1);
        expect(doc.getElementById('saveBtn').closest('.tab-panel')).toBeNull();
        expect(html.indexOf('js/save_state.js')).toBeGreaterThan(html.indexOf('js/step_bar.js'));
        expect(html).not.toContain('step2ApplyBtn');
        expect(html).not.toContain('step_apply.js');
    });

    it('handleSaveAndRun commits what it sent, keeping the unwritten SLURM edits', () => {
        const js = fs.readFileSync(path.resolve(__dirname, '../static/js/save_actions.js'), 'utf8');
        const body = js.slice(js.indexOf('async function handleSaveAndRun'));
        expect(body).toMatch(/saveState\.read\('project'\)[\s\S]*fetch\('\/save_config'[\s\S]*const keep = hpcSettings \? undefined : saveState\.isHpcKey;[\s\S]*saveState\.commit\('project', \w+, \{ keep \}\)[\s\S]*return true;/);
    });

    it('has one save path: the old buttons are gone', () => {
        for (const s of ['saveCurrentProjectFromProjectsTab', 'saveHPCSettings', 'hpcSaveBtn', '>Save Only<',
            'Save for This Machine', 'onclick="saveMachineSettings', 'Click "Save Only"']) {
            expect(html, s).not.toContain(s);
        }
        expect(html.match(/onclick="saveAll\(\)"/g)).toHaveLength(2);   // floating and drawer
        expect(html.match(/onclick="handleSaveAndRun\(true\)"/g)).toHaveLength(1);
        expect(html.indexOf('js/save_actions.js')).toBeGreaterThan(html.indexOf('js/save_state.js'));
    });

    it('tags each block with what a save covers', () => {
        const tags = [...doc.querySelectorAll('.scope-tag')].map((t) => t.textContent);
        expect(new Set(tags)).toEqual(new Set(['machine', 'project', 'this run']));
    });

    it('keeps the Save button above the drawer and below the dialogs', () => {
        const z = Number(doc.getElementById('saveBtn').parentElement.style.zIndex);
        expect(z).toBeGreaterThan(1045);   // Bootstrap offcanvas
        const browse = Number(html.match(/#browseModal\s*\{[^}]*z-index:\s*(\d+)/)[1]);
        const dialogs = ['configModal', 'tfModal', 'reportModal'].map((id) => Number(doc.getElementById(id).style.zIndex));
        [browse, ...dialogs].forEach((d) => expect(d).toBeGreaterThan(z));
    });

    it('leaves project dirtiness in project_loader.js to saveState', () => {
        const loader = fs.readFileSync(path.resolve(__dirname, '../static/js/project_loader.js'), 'utf8');
        expect(loader).not.toContain('stepApply');
        expect(loader).not.toContain('setProjectDirty(true)');
    });

    const precedes = (a, b) => !!(a.compareDocumentPosition(b) & 4);
    const q = (s) => doc.querySelector(s);
    it('orders resources, then setup, pilot, submit, status', () => {
        const order = ['#hpcConfigEditor', '#step5Recap', '[data-substep="setup"]', '#cohortSetupBtn',
            '[data-substep="pilot"]', '#pilotGatePanel', '[data-substep="submit"]', '#cohortSubmitBtn',
            '[data-substep="status"]', '#cohortStatusBtn'].map(q);
        order.slice(1).forEach((el, i) => expect(precedes(order[i], el), el.outerHTML).toBe(true));
    });
    it('keeps the SLURM settings ids and opens the cohort card', () => {
        for (const id of ['hpc_partition', 'hpc_time', 'hpc_mem', 'hpc_cpus']) expect(q('#' + id)).not.toBeNull();
        expect(q('#cohortPanelBody').getAttribute('style') || '').not.toContain('display:none');
    });
    it('has no section header that can fold the HPC flow', () => {
        expect(doc.querySelectorAll('#runnerCardBody > .section-header')).toHaveLength(0);
        // the parsed DOM closes #runnerCardBody early, so also check the panels' real parent
        const parent = q('#hpcRunPanel').parentElement;
        expect(parent.querySelectorAll(':scope > .section-header')).toHaveLength(0);
    });
    it('offers the local storage check as a button in the status block', () => {
        const btn = q('#cohortPanelBody [onclick="checkCohortStorageSync()"]');
        expect(btn).not.toBeNull();
        expect(precedes(q('[data-substep="status"]'), btn)).toBe(true);
        expect(precedes(btn, q('#cohortStoragePanel'))).toBe(true);
    });
    it('keeps the local run action bar out of any accordion: Step 5 header is not a direct child', () => {
        const panel = q('#localRunPanel');
        const header = panel.querySelector('.section-header[data-step="5"]');
        expect(header.parentElement).toBe(panel.firstElementChild);
        expect(header.parentElement).not.toBe(panel);
        expect(header.parentElement.children).toHaveLength(1);
        expect(html).not.toContain("#localRunPanel .main-accordion-header");
    });
    it('shows #statusAlert next to #saveBtn, on every tab', () => {
        const alert = q('#statusAlert');
        expect(alert.closest('.tab-panel')).toBeNull();
        expect(alert.parentElement).toBe(q('#saveBtn').parentElement);
        expect(precedes(alert, q('#saveBtn'))).toBe(true);   // grows upward, not over the button
    });
    it('wires the execution target into the step bar and cohort readiness', () => {
        for (const s of ['getClientHpc: hpcChecksForTarget(evaluateHpcPreflight)',
            'skipSource: isSkippedStepSource', 'startCohortReadiness(cohortReadiness)']) {
            expect(html, s).toContain(s);
        }
        expect(html).not.toContain('cohortReadiness.startPolling');
    });
});
