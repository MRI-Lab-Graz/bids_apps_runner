// Paths that change persisted fields without an input/change event.
import { describe, it, expect, beforeEach, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { loadScript } from './helpers/loadScript.js';

loadScript('project_loader.js');
loadScript('bids_source_mode.js');

const html = fs.readFileSync(path.resolve(__dirname, '../templates/index.html'), 'utf8');
const between = (from, to) => html.slice(html.indexOf(from), html.indexOf(to));
const reply = (data) => ({ ok: true, json: async () => data });

beforeEach(() => {
    document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
    window.saveState = { refresh: vi.fn(), edited: vi.fn() };
    Object.assign(window, {
        _bidsSourceMode: 'local', _remoteStudiesLoaded: true,
        showStatus: () => {}, isStaleProjectLoad: () => false, activeProjectLoadToken: 0,
        scheduleRunnerPreflightRefresh: () => {}, scheduleCheckPreflightRefresh: () => {},
        applyVersionedOutputPaths: () => {},
    });
});

describe('saveState is told', () => {
    it('after switching the BIDS source', () => {
        switchBidsSourceMode('local', true);
        expect(saveState.refresh).toHaveBeenCalled();
        expect(saveState.edited).toHaveBeenCalledWith(document.getElementById('bids_folder'));
    });

    it('but a restore syncing the toggle is not an edit', () => {
        switchBidsSourceMode('local');
        expect(saveState.edited).not.toHaveBeenCalled();
    });

    it('after scanning containers, also when the scan finds nothing', async () => {
        document.getElementById('container_folder').value = '/c';
        window.fetch = vi.fn(async () => reply({ containers: [] }));
        await scanContainers();
        expect(saveState.refresh).toHaveBeenCalled();
    });

    it('after fetching docker tags', async () => {
        document.getElementById('container_docker_repo').value = 'a/b';
        window.fetch = vi.fn(async () => reply({ tags: ['1'] }));
        await fetchDockerRepoTags();
        expect(saveState.refresh).toHaveBeenCalled();
    });

    it('after loading app options, also when that fails', async () => {
        document.getElementById('container_engine').value = 'docker';
        document.getElementById('container_docker_repo').value = 'a/b';
        const tag = document.getElementById('container_docker_tag');
        tag.add(new Option('1', '1'));
        tag.value = '1';
        document.getElementById('bids_folder').value = '';
        Object.assign(window, {
            beginRunnerOptionsLoad: () => {}, endRunnerOptionsLoad: () => {},
            _revealAppSpecificOptionsSection: () => {}, _isOptionHelpCacheUsable: () => false,
            fetch: vi.fn(async () => { throw new Error('down'); }),
        });
        await fetchAppOptions();
        expect(saveState.refresh).toHaveBeenCalled();
    });

    it('after auto paths rewrite the output folder', () => {
        window.eval(between('function applyVersionedOutputPaths', 'function escapeHtml'));
        Object.assign(window, {
            _normalizePathForJoin: (v) => v, _joinPathParts: (p) => p.filter(Boolean).join('/'),
            inferCurrentPipelineAppName: () => 'app', updateVersionedOutputControls: () => {},
        });
        document.getElementById('pipeline_auto_versioning').checked = true;
        document.getElementById('pipeline_output_root').value = '/d';
        expect(window.applyVersionedOutputPaths()).toBe(true);
        expect(saveState.refresh).toHaveBeenCalled();
    });

    it('after the study picker fills the dataset folder', () => {
        window.eval(between('function updateRemoteCloneDirPreview', 'function autoFillDerivativesRootFromClone'));
        Object.assign(window, {
            remoteCloneDirFor: () => '/clones/s', updateCohortDatasetDisplay: () => {},
            autoFillDerivativesRootFromClone: () => {},
        });
        window.updateRemoteCloneDirPreview();
        expect(saveState.refresh).toHaveBeenCalled();
    });

    it('when a clone finishes and fills the dataset folder', async () => {
        vi.useFakeTimers();
        window.eval('var _remoteDatasetPollTimer = null;\n'
            + between('function pollRemoteDatasetStatus', '</script>\n{% endblock %}').split('</script>')[0]);
        Object.assign(window, {
            updateCohortDatasetDisplay: () => {},
            fetch: vi.fn(async () => reply({ status: 'completed' })),
        });
        window.pollRemoteDatasetStatus('1', '/clones/s');
        await vi.advanceTimersByTimeAsync(2000);
        vi.useRealTimers();
        expect(document.getElementById('bids_folder').value).toBe('/clones/s');
        expect(saveState.edited).toHaveBeenCalledWith(document.getElementById('bids_folder'));
    });
});
