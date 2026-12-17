import { describe, it, expect, beforeEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('readiness_panel.js');

beforeEach(() => { document.body.innerHTML = '<div id="p"></div>'; });

describe('readiness panel onData/onError', () => {
    it('calls onData({ready, checks}) after a successful render, not onError', async () => {
        const checks = [{ id: 'x', label: 'X', ok: true, blocking: true }];
        window.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ ready: true, checks }) }));
        const onData = vi.fn(), onError = vi.fn(), onReady = vi.fn();
        await initReadinessPanel({ containerId: 'p', apiUrl: '/a', getParams: () => ({ project_id: 'X' }), onData, onError, onReady }).refresh();
        expect(onData).toHaveBeenCalledWith({ ready: true, checks }, { project_id: 'X' });
        expect(onError).not.toHaveBeenCalled();
        expect(onReady).toHaveBeenCalledWith(true);
    });

    it('calls onError, not onData, on HTTP failure and on fetch rejection', async () => {
        const onData = vi.fn(), onError = vi.fn(), onReady = vi.fn();
        const panel = initReadinessPanel({ containerId: 'p', apiUrl: '/a', getParams: () => ({ project_id: 'X' }), onData, onError, onReady });
        window.fetch = vi.fn(async () => ({ ok: false, status: 500, json: async () => ({ error: 'x' }) }));
        await panel.refresh();
        window.fetch = vi.fn(async () => { throw new Error('net'); });
        await panel.refresh();
        expect(onData).not.toHaveBeenCalled();
        expect(onError).toHaveBeenCalledTimes(2);
        expect(onError).toHaveBeenCalledWith({ project_id: 'X' });
        expect(onReady).toHaveBeenCalledWith(false);
    });
});
