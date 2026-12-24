// While a project or preset is restoring, a write without input/change would be
// absorbed into the snapshot and show as saved.
import { describe, it, expect, beforeEach, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { loadScript } from './helpers/loadScript.js';

loadScript('save_state.js');
loadScript('project_loader.js');

const html = fs.readFileSync(path.resolve(__dirname, '../templates/index.html'), 'utf8');
const between = (from, to) => html.slice(html.indexOf(from), html.indexOf(to));
const inline = (from, to) => window.eval(between(from, to));
inline('async function loadExistingConfig', 'function _openFirstTopLevelCard');
inline('function switchTab(', 'function _setUtilityStatus');
inline('function clearValidationOutput', 'function toggleValidationLog');
inline('function applyMissingToRunner', 'async function loadReportsList');
inline('function applyTFSelection', 'async function checkSystemStatus');
inline('function handleFastsurferLongitudinalToggle', '// Derives partition/time/mem');

const $ = (id) => document.getElementById(id);
const reply = (data) => ({ ok: true, json: async () => data });

// The load finishes: would the field show as saved?
const counted = () => {
    saveState.commitUnlessStale(() => false);
    return [...saveState.changed('project')];
};
const startLoad = () => { window.activeProjectLoadToken++; saveState.suspend(); };
// A reply that arrives only after another load has started (and maybe finished).
const lateFetch = (data, finished) => vi.fn(async () => {
    startLoad();
    if (finished) saveState.commitUnlessStale(() => false);
    return reply(data);
});

beforeEach(() => {
    document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
    saveState.init({ hasProject: () => true, hpcPending: () => false, onProjectDirty: () => {} });
    saveState.clear();   // loading
    Object.assign(window, {
        activeProjectLoadToken: 1,
        lastProjectId: 'p1', currentContainerPath: '',
        globalMachineSettings: { effective: { default_jobs: 7, default_tmp_folder: '/t' } },
        showStatus: vi.fn(), fetch: vi.fn(async () => reply({})),
        isStaleProjectLoad: (t) => Number.isInteger(t) && t !== window.activeProjectLoadToken,
        scheduleRunnerPreflightRefresh: () => {}, scheduleCheckPreflightRefresh: () => {},
        applyVersionedOutputPaths: () => {}, updateQsireconUI: () => {},
        updateContainerDownloadBtnVisibility: () => {},
        beginRunnerOptionsLoad: vi.fn(), endRunnerOptionsLoad: () => {},
        checkAppVersionRequestId: 0, _openFirstTopLevelCard: () => {}, updateCohortDatasetDisplay: () => {},
        inferCurrentPipelineAppName: () => '', _revealAppSpecificOptionsSection: () => {}, _setUtilityStatus: () => {},
    });
});

const refused = () => expect(showStatus).toHaveBeenCalledWith(expect.stringMatching(/loading/i), true);
const useDocker = () => {
    $('container_engine').value = 'docker';
    $('container_docker_repo').value = 'a/b';
    const tag = $('container_docker_tag');
    tag.replaceChildren(new Option('saved', 'saved'));
};

describe('refused while loading', () => {
    it('Apply to Runner Form, but not the restore itself', () => {
        expect(applyMachineSettingsToRunnerForm()).toBe(false);
        expect($('tmp_folder').value).toBe('');
        refused();
        expect(applyMachineSettingsToRunnerForm({ silent: true, fillOnlyEmpty: true })).toBe(true);
        expect($('tmp_folder').value).toBe('/t');
    });

    it('Fetch Tags', async () => {
        useDocker();
        await fetchDockerRepoTags();
        expect(fetch).not.toHaveBeenCalled();
        expect($('container_docker_tag').value).toBe('saved');
        refused();
    });

    it('Scan and Load Options, but not the restore itself', async () => {
        useDocker();
        $('container_folder').value = '/c';
        await scanContainers();
        await fetchAppOptions();
        expect(fetch).not.toHaveBeenCalled();
        refused();
        await scanContainers(1, { silent: true });
        expect(fetch).toHaveBeenCalled();
    });

    it('Download', async () => {
        $('container_folder').value = '/c';
        $('container_select').replaceChildren(new Option('x.sif', 'x.sif'));
        await downloadSelectedContainer();
        expect(fetch).not.toHaveBeenCalled();
        refused();
    });

    it('Download, when a load starts during the rescan', async () => {
        saveState.commitUnlessStale(() => false);   // the first load has finished
        $('container_folder').value = '/c';
        populateContainerSelects([
            { name: 'fmriprep/fmriprep_1.0.sif', local: false },
            { name: 'fmriprep/fmriprep_2.0.sif', local: false },
        ]);
        $('container_select').value = 'fmriprep/fmriprep_1.0.sif';
        const btn = document.createElement('button');
        btn.id = 'containerDownloadBtn';
        $('container_select').after(btn);
        window.fetch = vi.fn(async (url) => reply(
            String(url).startsWith('/fetch_container_status') ? { status: 'completed' } : { job_id: 'j' },
        ));
        // The new project's load restores its own container while the rescan runs.
        const realScan = window.scanContainers;
        const scan = vi.fn(async () => {
            startLoad();
            $('container_select').value = 'fmriprep/fmriprep_2.0.sif';
            return true;
        });
        window.scanContainers = scan;
        vi.stubGlobal('setTimeout', (fn) => { fn(); return 0; });
        try {
            await downloadSelectedContainer();
        } finally {
            vi.unstubAllGlobals();
            window.scanContainers = realScan;
        }
        expect(scan).toHaveBeenCalled();
        expect($('container_select').value).toBe('fmriprep/fmriprep_2.0.sif');
        expect(btn.disabled).toBe(false);
        expect(btn.innerHTML).toBe('Download');
        refused();
    });

    it('Load Config, the button and a picked file', async () => {
        await loadExistingConfig();
        await loadConfigDetails('c.json');
        expect(fetch).not.toHaveBeenCalled();
        refused();
    });

    it.each(['loadRemoteStudies', 'loadGlobalSettings'])('the %s button', (name) => {
        window[name] = vi.fn();
        const onclick = document.querySelector(`[onclick*="${name}("]`).getAttribute('onclick');
        window.eval(onclick);
        expect(window[name]).not.toHaveBeenCalled();
        saveState.commitUnlessStale(() => false);
        window.eval(onclick);
        expect(window[name]).toHaveBeenCalled();
    });
});

describe.each([['still running', false], ['finished', true]])('a reply after a new load (%s)', (_, finished) => {
    beforeEach(() => saveState.commitUnlessStale(() => false));

    it('tags are dropped, and no placeholder value is left', async () => {
        useDocker();
        window.fetch = lateFetch({ tags: ['9'] }, finished);
        await fetchDockerRepoTags();
        expect($('container_docker_tag').value).toBe('');
        expect($('container_docker_tag').options.length).toBe(0);
        refused();
    });

    it('a container scan is dropped', async () => {
        $('container_folder').value = '/c';
        window.fetch = lateFetch({ containers: [{ name: 'x.sif', local: true }] }, finished);
        expect(await scanContainers()).toBe(false);
        expect($('container_select').options.length).toBe(0);
    });

    it('app options are dropped', async () => {
        useDocker();
        Object.assign(window, { currentOptionHelpCache: null, currentProjectPipelines: {}, currentPipelineId: '' });
        window._isOptionHelpCacheUsable = () => false;
        window._renderDynamicOptionsFromHelpData = vi.fn();
        window.fetch = lateFetch({ sections: [] }, finished);
        await fetchAppOptions();
        expect(_renderDynamicOptionsFromHelpData).not.toHaveBeenCalled();
        // control: with no new load, the same reply is rendered
        saveState.commitUnlessStale(() => false);
        window.fetch = vi.fn(async () => reply({ sections: [] }));
        await fetchAppOptions();
        expect(_renderDynamicOptionsFromHelpData).toHaveBeenCalled();
    });

    it('a config is dropped', async () => {
        window.ensureProjectPipelineState = vi.fn();
        window.fetch = lateFetch({ config: {} }, finished);
        await loadConfigDetails('c.json');
        expect(ensureProjectPipelineState).not.toHaveBeenCalled();
        refused();
    });
});

describe('writes without an event stay counted', () => {
    it('opening Check Output fills its fields', () => {
        $('pipeline_auto_versioning').checked = false;
        $('bids_folder').value = '/b';
        switchTab('checkTab');
        expect(counted()).toContain('validation_bids_folder');
    });

    it('but opening it without changing anything is not an edit', () => {
        switchTab('checkTab');
        expect(counted()).toEqual([]);
    });

    it('Reset on Check Output', () => {
        $('validation_verbose').checked = true;
        clearValidationOutput();
        expect(counted()).toEqual(['validation_verbose']);
    });

    it('a pipeline scan that drops the chosen pipeline', async () => {
        $('validation_bids_folder').value = '/b';
        $('validation_derivatives_folder').value = '/d';
        $('validation_pipeline').replaceChildren(new Option('old', 'old'));
        Object.assign(window, {
            validationScanInProgress: false, setValidationScanButtonBusy: () => {}, _setUtilityStatus: () => {},
            fetch: vi.fn(async () => reply({ pipelines: ['new'] })),
        });
        await scanValidationPipelines();
        expect(counted()).toContain('validation_pipeline');
    });

    it('TemplateFlow spaces', () => {
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.className = 'tf-sel';
        box.value = 'MNI';
        box.checked = true;
        $('tfModal').appendChild(box);
        applyTFSelection();
        expect(counted()).toContain('custom_args');
    });

    it.each([
        ['fastsurfer_longitudinal', 'fastsurfer_bids', 'handleFastsurferLongitudinalToggle'],
        ['freesurfer_bids_longitudinal', 'freesurfer_bids', 'handleFreesurferBidsLongitudinalToggle'],
    ])('%s retargets the compute preset', (box, preset, handler) => {
        window.applyHpcPreset = () => {};
        $('hpc_preset').replaceChildren(new Option('auto', 'auto'), new Option(preset, preset));
        $(box).checked = true;
        window[handler]();
        expect(counted()).toContain('hpc_preset');
    });
});

describe("a project's own TemplateFlow folder", () => {
    const fill = (saved, options) => {
        window.globalMachineSettings = { effective: { default_templateflow_dir: '/machine/tf' } };
        $('templateflow_dir').value = saved;
        applyMachineSettingsToRunnerForm(options);
        return $('templateflow_dir').value;
    };
    const restore = { silent: true, fillOnlyEmpty: true };

    it('survives the restore', () => expect(fill('/project/tf', restore)).toBe('/project/tf'));
    it('is filled when empty', () => expect(fill('', restore)).toBe('/machine/tf'));
    it('is replaced by the button', () => {
        saveState.commitUnlessStale(() => false);
        expect(fill('/project/tf')).toBe('/machine/tf');
    });
});

// A project without a setting gets the machine default on screen; the file does not have it.
describe('defaults the load fills in count as unsaved', () => {
    const effective = {
        default_tmp_folder: '/m/tmp', default_templateflow_dir: '/m/tf',
        default_apptainer_container: '/m/c/app.sif', default_docker_repo: 'm/repo',
    };
    const load = (engine, saved = {}) => {
        window.globalMachineSettings = { effective: { ...effective, resolved_container_engine: engine } };
        $('container_engine').value = engine;
        window.currentContainerPath = saved.container || '';
        for (const id of ['tmp_folder', 'templateflow_dir', 'container_folder']) $(id).value = saved[id] || '';
        applyMachineSettingsToRunnerForm({ silent: true, fillOnlyEmpty: true });
        return counted().sort();
    };

    it('apptainer', () => {
        expect(load('apptainer')).toEqual(['container_folder', 'container_select', 'templateflow_dir', 'tmp_folder']);
    });
    it('docker, without the apptainer fields', () => {
        $('container_docker_repo').value = '';
        const got = load('docker');
        expect(got).toContain('container_docker_repo');
        expect(got).not.toContain('container_folder');
    });
    it('saved settings stay Saved', () => {
        const saved = { tmp_folder: '/p/tmp', templateflow_dir: '/p/tf', container_folder: '/p', container: '/p/x.sif' };
        expect(load('apptainer', saved)).toEqual([]);
    });
});
