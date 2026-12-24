import { describe, it, expect, beforeEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('project_loader.js');

const reply = (ok, data) => ({ ok, status: ok ? 200 : 404, json: async () => data });
const project = { id: 'p1', name: 'P', config: {} };

describe('choosing a project opens Run App', () => {
    beforeEach(() => {
        document.body.innerHTML = '<input id="loadProjectPath" value="/x/project.json"><button id="tabRunnerBtn"></button>';
        Object.assign(window, {
            projectLoadInProgress: false, lastProjectId: '',
            confirmDiscardUnsavedChanges: () => true, showStatus: vi.fn(), switchTab: vi.fn(),
            applyProjectData: vi.fn(async () => {}), loadRecentProjects: vi.fn(async () => {}),
        });
    });
    const opened = () => expect(switchTab).toHaveBeenCalledWith('runnerTab', document.getElementById('tabRunnerBtn'));

    it.each([
        ['from the list', () => loadProjectAndSwitch('p1')],
        ['from a file', () => loadProjectFromPath()],
    ])('%s', async (_, load) => {
        window.fetch = vi.fn(async () => reply(true, project));
        await load();
        opened();
    });

    it.each([
        ['from the list', () => loadProjectAndSwitch('p1')],
        ['from a file', () => loadProjectFromPath()],
    ])('but stays put when loading fails %s', async (_, load) => {
        window.fetch = vi.fn(async () => reply(false, { error: 'no' }));
        await load();
        expect(switchTab).not.toHaveBeenCalled();
    });
});
