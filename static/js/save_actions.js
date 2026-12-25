/* The one Save button: the project save, then the machine settings save.
   Reads and writes the shared project state the inline <script> declares. */

var saveAllRunning = false;

// A half-restored form must not be written over the saved settings.
function _refuseWhileLoading() {
    if (!saveState.loading()) return false;
    showStatus('The project is still loading. Save again in a moment.', true);
    return true;
}

async function saveAll() {
    if (saveAllRunning || _refuseWhileLoading()) return;
    saveAllRunning = true;
    try {
        if (saveState.projectDirty() || (!lastProjectId && !saveState.changed('machine').size)) {
            await handleSaveAndRun(false);
        }
        // Still dirty: the project message must not be covered by "saved".
        if (saveState.changed('machine').size) await saveMachineSettings({ quiet: saveState.projectDirty() });
    } finally {
        saveAllRunning = false;
    }
}

// A SLURM compute preset naming an adapter wins over its checkbox.
function _applyPresetAdapter(preset) {
    const boxes = {
        fastsurfer_bids: ['fastsurfer_longitudinal', true],
        fastsurfer: ['fastsurfer_longitudinal', false],
        freesurfer_bids: ['freesurfer_bids_longitudinal', true],
        freesurfer: ['freesurfer_bids_longitudinal', false],
    };
    const [id, checked] = boxes[preset] || [];
    const box = id && document.getElementById(id);
    if (box) box.checked = checked;
}

// A preset switch restores the SLURM form from the cache, which predates this write.
function _adoptWrittenHpc(hpc) {
    currentProjectConfig.hpc = cloneJson(hpc);
    // Edited since the switch: keep what is on screen, it stays counted.
    if ([...saveState.changed('project')].some(saveState.isHpcKey)) return;
    updateHpcConfigDetails(currentProjectConfig);
    saveState.rebase(saveState.isHpcKey);
}

async function handleSaveAndRun(shouldRun) {
    if (_refuseWhileLoading()) return false;
    if (shouldRun && !ensureProjectLoadedForRun('starting the runner')) {
        return false;
    }
    if (shouldRun && !ensureRunnerPreflightReady('start the runner')) {
        return false;
    }

    const slurmTouched = !!lastProjectId && (
        [...saveState.changed('project')].some(saveState.isHpcKey) || (!isLocalTarget() && _isHpcDirty())
    );
    let hpcSettings = null;
    let hpcError = '';
    if (slurmTouched) {
        const env = _parseHpcEnvironmentInput(document.getElementById('hpc_environment').value || '');
        if (!env.ok) {
            showStatus(env.error, true);
            return false;
        }
        hpcSettings = getHpcSettingsFromForm({ silent: true, onError: (m) => { hpcError = m; } });
        if (hpcSettings) _applyPresetAdapter(hpcSettings.preset);
    }

    const { common: activeCommon, app: activeApp, missingRequired, missingReconSpec } = syncActivePipelineFromForm();

    if (shouldRun && missingRequired.length > 0) {
        showStatus(`Please set required app option(s): ${missingRequired.join(', ')}`, true);
        return false;
    }
    if (shouldRun && missingReconSpec) {
        showStatus('Please select a Reconstruction Workflow (--recon-spec) for QSIRecon.', true);
        return false;
    }

    const config = {
        common: activeCommon,
        app: activeApp,
        validation: {
            bids_folder: document.getElementById('validation_bids_folder').value.trim(),
            derivatives_folder: document.getElementById('validation_derivatives_folder').value.trim(),
            pipeline: document.getElementById('validation_pipeline').value,
            sessions: document.getElementById('validation_sessions').value.trim(),
            verbose: document.getElementById('validation_verbose').checked,
            quiet: document.getElementById('validation_quiet').checked,
            list_missing: document.getElementById('validation_missing_only').checked
        }
    };

    if (lastProjectId) {
        config.pipelines = cloneJson(currentProjectPipelines) || {};
        config.active_pipeline = currentPipelineId || 'default';
        // /save_project merges by top-level key; hpc goes along so the
        // payload is self-consistent.
        // Saved keys without a form field (exclude_nodes) stay.
        config.hpc = { ...cloneJson(currentProjectConfig?.hpc || {}), ...hpcSettings };
    }

    const filename = document.getElementById('config_name').value || 'config.json';
    const config_folder = document.getElementById('config_folder').value.trim();

    const values = saveState.read('project');   // what this request sends
    const loadToken = activeProjectLoadToken;
    const projectId = lastProjectId;
    try {
        // If a project is loaded, save to project. Otherwise save as standalone config.
        const savePayload = { filename, config, config_folder };
        if (lastProjectId) {
            savePayload.project_id = lastProjectId;
        }

        const resp = await fetch('/save_config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(savePayload)
        });
        const resData = await resp.json();
        if (!resData.message) {
            showStatus(resData.error, true);
            return false;
        }
        // Another project or preset is on screen now: its state is not ours.
        if (loadToken !== activeProjectLoadToken) {
            const written = resData.project?.config?.hpc;
            if (hpcSettings && written && projectId === lastProjectId) _adoptWrittenHpc(written);
            showStatus(shouldRun ? `${resData.message}. Run not started: the form changed while saving.` : resData.message);
            return true;
        }
        lastSavedPath = resData.path;
        if (lastProjectId) {
            if (resData.project && resData.project.config) {
                currentProjectConfig = cloneJson(resData.project.config) || {};
                const refreshed = ensureProjectPipelineState(currentProjectConfig);
                currentProjectPipelines = refreshed.pipelines;
                currentPipelineId = refreshed.activePipeline;
                renderPipelinePresetSelector();
                syncCurrentProjectConfigWithPipelines();
            }
            lastProjectSavedAt = new Date().toISOString();
            lastProjectSavePath = resData.path || `projects/${lastProjectId}/project.json`;
            if (loadedProjectMeta && loadedProjectMeta.id === lastProjectId) {
                loadedProjectMeta.last_modified = lastProjectSavedAt;
            }
            setProjectDirty(false);
        }
        showStatus(resData.message);
        const _noOptsNotice = document.getElementById('no-saved-options-notice');
        if (_noOptsNotice) _noOptsNotice.remove();
        if (shouldRun) executeNow();
        else document.getElementById('runApp').style.display = 'inline-block';
        // SLURM values that were not sent stay counted.
        const keep = hpcSettings ? undefined : saveState.isHpcKey;
        saveState.commit('project', values, { keep });
        scheduleHpcPreflightRefresh();
        if (slurmTouched && !hpcSettings) showStatus(`Saved, except the SLURM settings: ${hpcError}`, true);
        return true;
    } catch (e) {
        showStatus("Failed to save config: " + e.message, true);
        return false;
    }
}

function getMachineSettingsPayloadFromForm() {
    return {
        preferred_container_engine: document.getElementById('machine_settings_preferred_engine').value,
        allow_apptainer: document.getElementById('machine_settings_allow_apptainer').checked,
        allow_docker: document.getElementById('machine_settings_allow_docker').checked,
        default_apptainer_folder: (document.getElementById('machine_settings_apptainer_folder').value || '').trim(),
        default_apptainer_container: (document.getElementById('machine_settings_apptainer_container').value || '').trim(),
        default_tmp_folder: (document.getElementById('machine_settings_default_tmp_folder').value || '').trim(),
        default_templateflow_dir: (document.getElementById('machine_settings_default_templateflow_dir').value || '').trim(),
        default_docker_repo: (document.getElementById('machine_settings_docker_repo').value || '').trim(),
        default_docker_tag: (document.getElementById('machine_settings_docker_tag').value || 'latest').trim() || 'latest',
        default_jobs: parseInt(document.getElementById('machine_settings_default_jobs').value, 10) || 1,
        server_datalad_bin: (document.getElementById('machine_settings_server_datalad_bin').value || '').trim(),
    };
}

async function saveMachineSettings({ quiet = false } = {}) {
    const settings = getMachineSettingsPayloadFromForm();
    try {
        const resp = await fetch('/global_settings', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ scope: 'machine', settings })
        });
        const data = await resp.json();

        if (!resp.ok) {
            updateMachineSettingsStatus(data.error || 'Failed to save machine settings.', true);
            showStatus(data.error || 'Failed to save machine settings.', true);
            return false;
        }

        const refreshed = await loadGlobalSettings();
        if (refreshed) {
            if (!quiet) showStatus('Machine settings saved successfully.');
            applyMachineSettingsToRunnerForm({ silent: true, fillOnlyEmpty: true });
        }
        return refreshed;
    } catch (e) {
        const msg = `Failed to save machine settings: ${e.message}`;
        updateMachineSettingsStatus(msg, true);
        showStatus(msg, true);
        return false;
    }
}
