import { describe, it, expect } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('step_status.js');
loadScript('step_bar.js');

describe('step bar end-to-end at module level', () => {
    it('feeds fake sources and shows pills and header badges, with wiring-style callbacks', async () => {
        document.body.innerHTML = `
          <div id="stepBar"></div>
          <section class="main-accordion-item"><div class="section-header" data-step="1">Step 1 · P</div><div><input id="bids_folder"></div></section>
          <section class="main-accordion-item"><div class="section-header" data-step="2">Step 2 · D</div><div></div></section>`;
        const c = (id, ok) => ({ id, label: id, ok, blocking: true });
        const bar = initStepBar({
            containerId: 'stepBar',
            getClientRunner: () => ({ checks: [c('project', true), c('pipeline', true), c('bids', false)] }),
            getClientHpc: () => ({ checks: [c('project', true)] }),
            getParams: () => ({ project_id: 'p' }),
            fetchFs: async () => ({ ok: true, json: async () => ({ ready: true, checks: [c('bids_exists', true)] }) }),
        });
        // what the readiness panels' onData/onError wiring does
        const onData = (src) => (d) => bar.setServer(src, d);
        onData('serverLocal')({ ready: true, checks: [c('container_file', true)] });
        window.__lastCohortErr = () => bar.setServer('serverCohort', null);
        onData('serverCohort')({ ready: true, checks: [c('datalad_compute', true)] });
        bar.refresh();
        await new Promise((r) => setTimeout(r, 0));
        const pills = [...document.querySelectorAll('.step-pill')].map((p) => p.className);
        expect(pills[0]).toContain('step-green');
        expect(pills[1]).toContain('step-red');
        expect(document.querySelector('[data-step="2"] .step-header-badge').className).toContain('step-red');
        expect(document.querySelector('[data-step="1"] .step-header-badge').className).toContain('step-green');
        window.__lastCohortErr();
        expect(document.querySelector('.step-pill:last-of-type, .step-pill[data-step="5"]').className).toContain('step-grey');
        expect(bar.jumpToField('bids_folder')).toBe(true);
    });
    it('a pipeline switch greys the server-fed steps, then recovers after the panels refresh', async () => {
        document.body.innerHTML = '<div id="stepBar"></div>';
        const c = (id, ok) => ({ id, label: id, ok, blocking: true });
        let pipeline = 'a';
        const bar = initStepBar({
            containerId: 'stepBar',
            getClientRunner: () => ({ checks: [c('project', true)] }),
            getClientHpc: () => ({ checks: [c('project', true)] }),
            getParams: () => ({ project_id: 'p', pipeline_id: pipeline }),
            fetchFs: async () => ({ ok: true, json: async () => ({ checks: [c('bids_exists', true)] }) }),
        });
        const panel = { refresh: () => setTimeout(() => bar.setServer('serverLocal', { checks: [c('container_file', true)] }, { project_id: 'p', pipeline_id: pipeline }), 0) };
        const cohort = { refresh: () => setTimeout(() => bar.setServer('serverCohort', { checks: [c('datalad_compute', true)] }, { project_id: 'p', pipeline_id: pipeline }), 0) };
        bar.panels = { local: panel, cohort };
        bar.setServer('serverLocal', { checks: [c('container_file', true)] });
        bar.setServer('serverCohort', { checks: [c('datalad_compute', true)] });
        bar.refresh();
        await new Promise((r) => setTimeout(r, 0));
        const st = () => [...document.querySelectorAll('.step-pill')].map((p) => p.className.match(/step-(green|red|grey)/)[1]);
        expect(st()[4]).toBe('green');
        pipeline = 'b';
        const done = bar.pipelineChanged();   // what switchActivePipelineById calls
        expect(st()[4]).toBe('grey');         // old preset's server data is gone immediately
        await done;
        await new Promise((r) => setTimeout(r, 5));   // panels answer asynchronously
        expect([st()[0], st()[1], st()[4]]).toEqual(['green', 'green', 'green']);   // panels + fs refetch recovered
    });
});
