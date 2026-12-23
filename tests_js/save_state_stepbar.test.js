import { describe, it, expect } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('step_status.js');
loadScript('step_bar.js');
loadScript('save_state.js');

describe('unsaved step 2 field through the step bar', () => {
    it('goes red on edit, green once committed', async () => {
        document.body.innerHTML = `
          <div id="stepBar"></div>
          <section class="main-accordion-item" id="sharedRunSection"><div class="section-header" data-step="2">Step 2 · D</div><div>
            <input id="container_select" value="v1"></div></section>
          <button id="saveBtn">Save</button>`;
        const c = (id) => ({ id, label: id, ok: true, blocking: true });
        const bar = initStepBar({
            containerId: 'stepBar',
            getClientRunner: () => saveState.withSaveCheck({ checks: [c('project'), c('container')] }),
            getClientHpc: () => ({ checks: [c('project')] }),
            getParams: () => ({ project_id: 'p' }),
            fetchFs: async () => ({ ok: true, json: async () => ({ checks: [c('bids_exists')] }) }),
        });
        window.stepBar = bar;
        bar.setServer('serverLocal', { checks: [c('container_file')] });
        bar.setServer('serverCohort', { checks: [c('datalad_compute')] });
        const pill = () => document.querySelector('.step-pill[data-step="2"]').className;
        const tick = () => new Promise((r) => setTimeout(r, 0));
        const save = () => saveState.commit('project', saveState.read('project'));
        save();
        bar.refresh(); await tick();
        expect(pill()).toContain('step-green');
        document.getElementById('container_select').value = 'v2';
        saveState.refresh(); await tick();
        expect(pill()).toContain('step-red');
        document.querySelector('.step-pill[data-step="2"]').click();
        expect(document.body.innerHTML).toContain('Unsaved changes');
        expect(document.querySelector('.step-goto[data-field="saveBtn"]')).not.toBeNull();
        save(); await tick();
        expect(pill()).toContain('step-green');
    });
});
