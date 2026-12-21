import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

beforeAll(() => loadScript('execution_target.js'));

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
