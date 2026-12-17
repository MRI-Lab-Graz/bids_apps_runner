import { describe, it, expect } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('step_status.js');
loadScript('step_bar.js');
loadScript('step_apply.js');

describe('step 2 Apply through the step bar', () => {
    it('goes red on edit, green on successful apply, stays red on failed apply', async () => {
        document.body.innerHTML = `
          <div id="stepBar"></div>
          <section class="main-accordion-item"><div class="section-header" data-step="2">Step 2 · D</div><div>
            <input id="container_select" value="v1"><button id="step2ApplyBtn" disabled>Apply</button></div></section>`;
        const c = (id) => ({ id, label: id, ok: true, blocking: true });
        const bar = initStepBar({
            containerId: 'stepBar',
            getClientRunner: () => stepApply.withApplyCheck({ checks: [c('project'), c('container')] }),
            getClientHpc: () => ({ checks: [c('project')] }),
            getParams: () => ({ project_id: 'p' }),
            fetchFs: async () => ({ ok: true, json: async () => ({ checks: [c('bids_exists')] }) }),
        });
        window.stepBar = bar;
        bar.setServer('serverLocal', { checks: [c('container_file')] });
        bar.setServer('serverCohort', { checks: [c('datalad_compute')] });
        const pill = () => document.querySelector('.step-pill[data-step="2"]').className;
        stepApply.markApplied();
        bar.refresh(); await new Promise((r) => setTimeout(r, 0));
        expect(pill()).toContain('step-green');
        document.getElementById('container_select').value = 'v2';
        bar.refresh(); await new Promise((r) => setTimeout(r, 0));
        expect(pill()).toContain('step-red');
        document.querySelector('.step-pill[data-step="2"]').click();
        expect(document.body.innerHTML).toContain('Changes not applied');
        expect(document.querySelector('.step-goto[data-field="step2ApplyBtn"]')).not.toBeNull();
        expect(document.getElementById('step2ApplyBtn').disabled).toBe(false);
        await stepApply.apply(async () => false);
        bar.refresh(); await new Promise((r) => setTimeout(r, 0));
        expect(pill()).toContain('step-red');
        await stepApply.apply(async () => true);
        await new Promise((r) => setTimeout(r, 0));
        expect(pill()).toContain('step-green');
    });
});
