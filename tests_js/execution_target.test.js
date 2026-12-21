import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

beforeAll(() => loadScript('execution_target.js'));

describe('local target and HPC/cohort checks', () => {
    let cohort;
    beforeEach(() => {
        document.body.innerHTML = '';
        window.switchRunMode = vi.fn();
        cohort = { refresh: vi.fn(), startPolling: vi.fn(), stopPolling: vi.fn() };
        window.stepBar = { panels: {}, refreshClient: vi.fn() };
        applyExecutionTarget('slurm');
    });
    afterEach(() => { applyExecutionTarget('slurm'); delete window.stepBar; });

    it('follows a target that arrives after the sources were created', () => {
        const getClientHpc = hpcChecksForTarget(() => ({ checks: ['x'] }));
        startCohortReadiness(cohort);
        expect(cohort.refresh).toHaveBeenCalled();
        expect(cohort.startPolling).toHaveBeenCalledWith(20000);
        expect(window.stepBar.panels.cohort).toBe(cohort);
        expect(getClientHpc()).toEqual({ checks: ['x'] });
        expect(isSkippedStepSource('serverCohort')).toBe(false);

        applyExecutionTarget('local');
        expect(getClientHpc()).toEqual([]);
        expect(cohort.stopPolling).toHaveBeenCalled();
        expect(window.stepBar.panels.cohort).toBeUndefined();
        expect(isSkippedStepSource('serverCohort')).toBe(true);
        expect(isSkippedStepSource('serverLocal')).toBe(false);
        expect(window.stepBar.refreshClient).toHaveBeenCalled();
    });

    it('never starts cohort readiness when already local', () => {
        applyExecutionTarget('local');
        startCohortReadiness(cohort);
        expect(cohort.refresh).not.toHaveBeenCalled();
        expect(cohort.startPolling).not.toHaveBeenCalled();
    });
});

describe('step bar with a local target', () => {
    it('ignores a skipped cohort source, including its failing pilot check', () => {
        loadScript('step_status.js');
        loadScript('step_bar.js');
        document.body.innerHTML = '<div id="stepBar"></div>';
        window.switchRunMode = vi.fn();
        const bar = initStepBar({
            containerId: 'stepBar',
            getClientRunner: () => [{ id: 'project', ok: true, blocking: true }],
            getClientHpc: hpcChecksForTarget(() => [{ id: 'hpc_partition', label: 'p', ok: false, blocking: true }]),
            skipSource: isSkippedStepSource,
            getParams: () => ({ project_id: 'p' }),
        });
        applyExecutionTarget('local');
        bar.setServer('serverCohort', { checks: [{ id: 'pilot_done', label: 'pilot', ok: false, blocking: true }] });
        bar.refreshClient();
        expect(document.querySelectorAll('.step-red')).toHaveLength(0);
        applyExecutionTarget('slurm');
    });
});

describe('applyExecutionTarget', () => {
    beforeEach(() => {
        document.body.innerHTML = '<div id="runModeChooser"></div>';
        window.switchRunMode = vi.fn();
    });

    const hidden = () => document.getElementById('runModeChooser').classList.contains('d-none');

    it.each([['slurm', 'hpc'], ['local', 'local']])('%s forces %s and hides the chooser', (target, mode) => {
        applyExecutionTarget(target);
        expect(window.switchRunMode).toHaveBeenCalledWith(mode);
        expect(hidden()).toBe(true);
    });

    it.each([undefined, '', 'other'])('%s leaves the page alone', (target) => {
        applyExecutionTarget(target);
        expect(window.switchRunMode).not.toHaveBeenCalled();
        expect(hidden()).toBe(false);
    });

    it('does not throw without the chooser or switchRunMode', () => {
        document.body.innerHTML = '';
        delete window.switchRunMode;
        expect(() => applyExecutionTarget('slurm')).not.toThrow();
    });
});
