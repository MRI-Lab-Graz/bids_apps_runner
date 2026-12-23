import { describe, it, expect, beforeEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

loadScript('project_loader.js');

describe('a project restore that throws before it starts', () => {
    beforeEach(() => {
        document.body.innerHTML = '';   // form fields missing: filling the form throws
        window.saveState = { suspend: vi.fn(), clear: vi.fn(), commitUnlessStale: vi.fn() };
        Object.assign(window, {
            activeProjectLoadToken: 0,
            currentPipelineId: '',
            isStaleProjectLoad: () => false,
            normalizePipelineEntry: () => ({}),
            getCurrentPipelineName: () => '',
            ensureProjectPipelineState: () => ({ pipelines: {}, activePipeline: 'default' }),
            cloneJson: (v) => v,
            syncCurrentProjectConfigWithPipelines: () => {},
            setNavbarProjectName: () => {},
            setProjectDirty: () => {},
            setProjectLoadInProgress: () => {},
            setTerminalProjectContextMessage: () => {},
            updateHpcConfigDetails: () => {},
            renderPipelinePresetSelector: () => {},
        });
    });

    it('still takes a snapshot on a preset switch', async () => {
        await expect(window.applyPipelineEntryToRunnerForm({})).rejects.toThrow();
        expect(window.saveState.commitUnlessStale).toHaveBeenCalled();
    });

    it('still takes a snapshot on a project load', async () => {
        await expect(window.applyProjectData({ id: 'p', config: {} })).rejects.toThrow();
        expect(window.saveState.commitUnlessStale).toHaveBeenCalled();
    });
});
