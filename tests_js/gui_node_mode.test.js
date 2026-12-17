import { describe, it, expect, beforeEach } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

describe('applyGuiNodeMode', () => {
    beforeEach(() => {
        document.body.innerHTML = '<button id="modeLocalBtn"></button>';
        delete window.switchRunMode;
        loadScript('gui_node_mode.js');
    });

    it('disables Local and switches to hpc when on a node', () => {
        const calls = [];
        window.switchRunMode = (m) => calls.push(m);
        applyGuiNodeMode(true);
        const btn = document.getElementById('modeLocalBtn');
        expect(btn.disabled).toBe(true);
        expect(btn.title).toMatch(/Local execution is disabled/);
        expect(calls).toEqual(['hpc']);
    });

    it('does nothing when not on a node', () => {
        const calls = [];
        window.switchRunMode = (m) => calls.push(m);
        applyGuiNodeMode(false);
        expect(document.getElementById('modeLocalBtn').disabled).toBe(false);
        expect(calls).toEqual([]);
    });

    it('tolerates a missing switchRunMode', () => {
        expect(() => applyGuiNodeMode(true)).not.toThrow();
    });
});
