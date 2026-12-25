import { describe, it, expect, beforeEach, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { loadScript } from './helpers/loadScript.js';
import { executionParamsFixtureHtml } from './helpers/domFixture.js';

const clone = (v) => JSON.parse(JSON.stringify(v));
const $ = (id) => document.getElementById(id);

const FIXTURE = `
    <form id="runnerForm">
        ${executionParamsFixtureHtml()}
        <input id="validation_bids_folder"><input id="validation_derivatives_folder">
        <input id="validation_pipeline"><input id="validation_sessions">
        <input type="checkbox" id="validation_verbose"><input type="checkbox" id="validation_quiet">
        <input type="checkbox" id="validation_missing_only">
    </form>
    <div id="hpcRunPanel">
        <select id="hpc_preset">
            <option value="custom">custom</option><option value="freesurfer_bids">freesurfer_bids</option>
        </select>
        <input id="hpc_partition" value="hpc"><input id="hpc_time" value="06:00:00">
        <input id="hpc_mem" value="8G"><input id="hpc_cpus" value="2">
        <input id="hpc_sbatch_gres"><input id="hpc_job_name"><input id="hpc_output_pattern">
        <input id="hpc_error_pattern"><input id="hpc_notify_email">
        <textarea id="hpc_modules"></textarea><textarea id="hpc_environment">{}</textarea>
        <input type="checkbox" id="hpc_monitor_jobs" checked>
        <input id="cohort_max_concurrent" value="50"><input id="cohort_batch_size" value="10">
    </div>
    <input id="config_name" value="config.json"><input id="config_folder">
    <input id="machine_settings_docker_repo">
    <button id="runApp"></button>
`;

const type = (id, value) => { $(id).value = value; };
const posts = (url) => fetch.mock.calls.filter((c) => c[0] === url);
const sentConfig = () => JSON.parse(posts('/save_config')[0][1].body).config;
const statuses = () => showStatus.mock.calls.map((c) => c[0]);
const reply = (data, ok = true) => ({ ok, json: async () => data });
let answers;
let realMachinePayload;

beforeEach(() => {
    document.body.innerHTML = FIXTURE;
    answers = {
        '/save_config': (body) => reply({ message: 'Project saved', path: 'p.json', project: { config: clone(body.config) } }),
        '/global_settings': () => reply({ message: 'ok' }),
    };
    Object.assign(window, {
        fetch: vi.fn(async (url, opts) => answers[url](JSON.parse(opts.body))),
        lastProjectId: 'p1',
        activeProjectLoadToken: 0,
        currentProjectConfig: { hpc: { mem: '8G' } },
        currentProjectPipelines: {},
        currentPipelineId: 'default',
        loadedProjectMeta: null,
        lastSavedPath: '',
        lastProjectSavedAt: '',
        lastProjectSavePath: '',
        cloneJson: clone,
        ensureProjectPipelineState: () => ({ pipelines: {}, activePipeline: 'default' }),
        renderPipelinePresetSelector: () => {},
        syncCurrentProjectConfigWithPipelines: () => {},
        setProjectDirty: () => {},
        showStatus: vi.fn(),
        logHPC: vi.fn(),
        executeNow: vi.fn(),
        scheduleHpcPreflightRefresh: vi.fn(),
        ensureProjectLoadedForRun: () => true,
        ensureRunnerPreflightReady: () => true,
        isLocalTarget: () => false,
        _isHpcDirty: () => false,
        _validateHpcTimeFormat: (v) => /^\d\d:\d\d:\d\d$/.test(v),
        _validateHpcMemFormat: (v) => /^\d+G$/.test(v),
        _parseHpcEnvironmentInput: (text) => {
            try { return { ok: true, environment: JSON.parse(text || '{}') }; }
            catch { return { ok: false, error: 'Environment JSON is invalid' }; }
        },
        syncActivePipelineFromForm: vi.fn(() => ({ common: {}, app: {}, missingRequired: [], missingReconSpec: false })),
        updateMachineSettingsStatus: vi.fn(),
        applyMachineSettingsToRunnerForm: () => {},
        loadGlobalSettings: vi.fn(async () => {
            saveState.commit('machine', saveState.read('machine'));
            return true;
        }),
    });
    loadScript('save_state.js');
    loadScript('hpc_settings.js');
    loadScript('save_actions.js');
    realMachinePayload = window.getMachineSettingsPayloadFromForm;
    // The fixture has one machine field, so the real payload reader cannot run.
    window.getMachineSettingsPayloadFromForm = () => ({ default_docker_repo: $('machine_settings_docker_repo').value });
    saveState.init({
        hasProject: () => !!window.lastProjectId,
        hpcPending: () => !!window.lastProjectId && !isLocalTarget() && _isHpcDirty(),
        onProjectDirty: () => {},
    });
    saveState.commit('machine', saveState.read('machine'));
    saveState.commit('project', saveState.read('project'));
});

describe('saveAll: SLURM settings', () => {
    it('edited SLURM settings are posted', async () => {
        type('hpc_mem', '64G');
        await saveAll();
        expect(sentConfig().hpc.mem).toBe('64G');
        expect(saveState.count()).toBe(0);
        expect(scheduleHpcPreflightRefresh).toHaveBeenCalled();   // "Unsaved" badge and Discard
    });

    it('pending unsaved SLURM settings are posted without an edit', async () => {
        window._isHpcDirty = () => true;
        await saveAll();
        expect(sentConfig().hpc).toEqual(getHpcSettingsFromForm({ silent: true }));
    });

    it('untouched SLURM keeps the saved values', async () => {
        type('jobs', '4');
        await saveAll();
        expect(sentConfig().hpc).toEqual({ mem: '8G' });
    });

    it('malformed SLURM saves the rest and stays counted', async () => {
        type('hpc_mem', '32x');
        type('jobs', '4');
        await saveAll();
        expect(sentConfig().hpc).toEqual({ mem: '8G' });
        expect(saveState.count()).toBe(1);
        expect(statuses().at(-1)).toContain('Saved, except the SLURM settings: Memory');
    });

    it('broken environment JSON saves nothing', async () => {
        type('hpc_environment', '{');
        type('jobs', '4');
        expect(await handleSaveAndRun(false)).toBe(false);
        expect(posts('/save_config')).toHaveLength(0);
        expect(saveState.count()).toBe(2);
    });

    it('FreeSurfer preset sets the adapter before the sync', async () => {
        type('hpc_preset', 'freesurfer_bids');
        let seen;
        syncActivePipelineFromForm.mockImplementation(() => {
            seen = $('freesurfer_bids_longitudinal').checked;
            return { common: {}, app: {}, missingRequired: [], missingReconSpec: false };
        });
        await saveAll();
        expect(seen).toBe(true);
        expect(saveState.count()).toBe(0);
    });

    it('an HPC field edited with no project loaded is not shown as saved', async () => {
        window.lastProjectId = '';
        type('cohort_batch_size', '5');
        await saveAll();
        expect(posts('/save_config')).toHaveLength(1);
        expect(saveState.count()).toBe(1);
    });
});

describe('saveAll: what runs', () => {
    it('missing required options do not block Save but block Start', async () => {
        syncActivePipelineFromForm.mockReturnValue({ common: {}, app: {}, missingRequired: ['--x'], missingReconSpec: true });
        type('jobs', '4');
        await saveAll();
        expect(posts('/save_config')).toHaveLength(1);
        expect(await handleSaveAndRun(true)).toBe(false);
        expect(posts('/save_config')).toHaveLength(1);
        expect(executeNow).not.toHaveBeenCalled();
    });

    it('machine settings only when changed', async () => {
        type('jobs', '4');
        await saveAll();
        expect(posts('/global_settings')).toHaveLength(0);
        type('machine_settings_docker_repo', 'nipreps/x');
        await saveAll();
        expect(posts('/global_settings')).toHaveLength(1);
        expect(posts('/save_config')).toHaveLength(1);
        expect(statuses().at(-1)).toBe('Machine settings saved successfully.');
    });

    it('failed part stays counted and its message is not covered by the machine one', async () => {
        answers['/save_config'] = () => reply({ error: 'no' });
        type('jobs', '4');
        type('machine_settings_docker_repo', 'nipreps/x');
        await saveAll();
        expect(posts('/global_settings')).toHaveLength(1);
        expect(saveState.count()).toBe(1);
        expect(statuses()).toEqual(['no']);
    });

    it('a failed machine save stays counted', async () => {
        answers['/global_settings'] = () => reply({ error: 'disk' }, false);
        type('machine_settings_docker_repo', 'nipreps/x');
        expect(await saveMachineSettings()).toBe(false);
        expect(loadGlobalSettings).not.toHaveBeenCalled();
        expect(saveState.count()).toBe(1);
    });

    it('ignores a second click while saving', async () => {
        type('jobs', '4');
        await Promise.all([saveAll(), saveAll()]);
        expect(posts('/save_config')).toHaveLength(1);
    });

    it('response for a project left behind commits nothing', async () => {
        const save = answers['/save_config'];
        answers['/save_config'] = (body) => {
            window.activeProjectLoadToken += 1;
            window.lastProjectId = 'p2';
            return save(body);
        };
        type('jobs', '4');
        expect(await handleSaveAndRun(true)).toBe(true);
        expect(saveState.count()).toBe(1);
        expect(window.currentProjectConfig).toEqual({ hpc: { mem: '8G' } });
        expect(window.lastSavedPath).toBe('');
        expect(executeNow).not.toHaveBeenCalled();
        expect(statuses().at(-1)).toContain('Project saved');
    });
});

describe('a preset switch within the project while saving', () => {
    // The switch bumps the token; its restore fills the SLURM form from the cache.
    const restoreForm = () => {
        loadForm(window.currentProjectConfig);
        saveState.markChanged('preset');
    };
    const loadForm = (cfg) => { type('hpc_mem', cfg.hpc.mem); };
    const saveDuring = async (switchPreset) => {
        const save = answers['/save_config'];
        answers['/save_config'] = (body) => {
            window.activeProjectLoadToken += 1;
            switchPreset();
            return save(body);
        };
        type('hpc_mem', '64G');
        await saveAll();
    };
    beforeEach(() => { window.updateHpcConfigDetails = vi.fn(loadForm); });

    it('caches the written SLURM settings', async () => {
        await saveDuring(() => saveState.suspend());   // restore still in flight
        expect(window.currentProjectConfig.hpc.mem).toBe('64G');
    });

    it('reloads a form the finished restore filled from the old cache', async () => {
        await saveDuring(() => {
            saveState.suspend();
            restoreForm();
            saveState.commitUnlessStale(() => false);
        });
        expect($('hpc_mem').value).toBe('64G');
        expect([...saveState.changed('project')]).toEqual(['preset']);   // only the switch itself
    });

    it('leaves SLURM edits made after the switch, still unsaved', async () => {
        await saveDuring(() => {
            restoreForm();
            saveState.commitUnlessStale(() => false);
            type('hpc_mem', '16G');
        });
        expect($('hpc_mem').value).toBe('16G');
        expect(window.currentProjectConfig.hpc.mem).toBe('64G');
        expect(saveState.changed('project').has('hpc_mem')).toBe(true);
    });
});

describe('loadGlobalSettings without a project', () => {
    const html = fs.readFileSync(path.resolve(__dirname, '../templates/index.html'), 'utf8');
    const src = html.slice(html.indexOf('async function loadGlobalSettings'),
        html.indexOf('function ensureProjectLoadedForRun'));

    it('takes values the page fills itself into the baseline', async () => {
        window.eval(src);
        Object.assign(window, {
            lastProjectId: '',
            fetch: vi.fn(async () => reply({})),
            populateMachineSettingsForm: () => {},
            applyMachineSettingsToRunnerForm: () => { type('tmp_folder', '/filled'); },
            applyGuiNodeMode: () => {},
            applyExecutionTarget: () => {},
        });
        expect(await window.loadGlobalSettings()).toBe(true);
        expect(saveState.count()).toBe(0);
    });
});

describe('saveAll: saved SLURM keys without a form field', () => {
    beforeEach(() => {
        window.currentProjectConfig = { hpc: { mem: '8G', exclude_nodes: 'n1', modules: ['a'], environment: { A: '1' } } };
    });

    it('are kept, while emptied modules and environment are written empty', async () => {
        type('hpc_mem', '64G');
        type('hpc_modules', '');
        type('hpc_environment', '');
        await saveAll();
        expect(sentConfig().hpc).toMatchObject({ mem: '64G', exclude_nodes: 'n1', modules: [], environment: {} });
        expect(window.currentProjectConfig.hpc.exclude_nodes).toBe('n1');
    });
});

describe('saving while the project is still loading', () => {
    it('is refused for Save and for Save & Start', async () => {
        saveState.suspend();
        type('machine_settings_docker_repo', 'nipreps/x');
        await saveAll();
        expect(await handleSaveAndRun(true)).toBe(false);
        expect(fetch).not.toHaveBeenCalled();
        expect(executeNow).not.toHaveBeenCalled();
        expect(statuses().at(-1)).toContain('still loading');
    });
});

describe('getMachineSettingsPayloadFromForm', () => {
    const html = fs.readFileSync(path.resolve(__dirname, '../templates/index.html'), 'utf8');

    it('reads the real machine fields', () => {
        document.body.innerHTML = new DOMParser().parseFromString(html, 'text/html').body.innerHTML;
        type('machine_settings_apptainer_folder', ' /containers ');
        type('machine_settings_docker_tag', '');
        type('machine_settings_default_jobs', '4');
        type('machine_settings_server_datalad_bin', ' /srv/u/bin ');
        $('machine_settings_allow_docker').checked = true;
        const payload = realMachinePayload();
        expect(payload).toMatchObject({
            default_apptainer_folder: '/containers', default_docker_tag: 'latest',
            default_jobs: 4, allow_docker: true, server_datalad_bin: '/srv/u/bin',
        });
        expect(Object.keys(payload)).toHaveLength(11);
    });
});
