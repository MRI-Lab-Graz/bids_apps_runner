/**
 * Cohort panel: multi-subject SLURM array job submission via the
 * annex-slurm workflow (scripts/submit_bids_cohort.sh /
 * scripts/hpc_datalad_runner.py), driven through the /cohort/* routes in
 * gui/gui_cohort_routes.py.
 *
 * Extracted from the inline <script> in templates/index.html -- this was
 * the whole trailing subsystem of that file, self-contained (only reads
 * globals already established as cross-file-visible: lastProjectId,
 * currentPipelineId, logHPC, escapeHtml, _requireSavedProjectForHpc). Same
 * plain classic <script src="...">, global-scope pattern as
 * static/js/project_loader.js and static/js/readiness_panel.js.
 */

let _cohortJobId = null;
let _cohortPollTimer = null;
let _cohortLastLogLen = 0;

function toggleCohortPanel() {
    const body = document.getElementById('cohortPanelBody');
    const icon = document.getElementById('cohortPanelIcon');
    const open = body.style.display !== 'none';
    body.style.display = open ? 'none' : 'block';
    icon.style.transform = open ? '' : 'rotate(180deg)';
}

let _cohortStorageSyncCheck = { checking: false, error: null, canReclaim: false };
// Which override the currently-shown checkbox corresponds to -- 'incomplete'
// (a registered checker ran and found missing items, but the operator knows
// why, e.g. excluded/artefact subjects) or 'unsupported' (no checker at all
// for this pipeline_app_name). Determines which force_* flag
// cleanupCohortLocalStorage() sends, and is null when the checkbox isn't
// shown (nothing to override, or sync itself isn't ok -- sync has no
// override).
let _cohortStorageOverrideKind = null;

function _renderMissingItemsList(missingItems, max) {
    const shown = missingItems.slice(0, max);
    let html = shown.map(m => `<div>- ${escapeHtml(summarizeMissingItem(m))}</div>`).join('');
    if (missingItems.length > max) {
        html += `<div>... and ${missingItems.length - max} more</div>`;
    }
    return html;
}

// project/pipeline the panel's current content belongs to
let _cohortStorageKey = null;
const _cohortStorageKeyNow = () => `${lastProjectId}/${currentPipelineId || ''}`;

// Called on every project/pipeline switch (project_loader.js): a result shown
// for another one must not keep offering "Clean up HPC data".
function resetCohortStorageIfSwitched() {
    window.step5Flow?.refresh();   // badges follow the switch too
    if (_cohortStorageKey === null || _cohortStorageKey === _cohortStorageKeyNow()) return;
    _cohortStorageKey = null;
    _cohortStorageOverrideKind = null;
    for (const id of ['cohortStoragePanel', 'cohortCleanupStorageBtn', 'cohortStorageForceUnverifiedWrap']) {
        document.getElementById(id).style.display = 'none';
    }
    document.getElementById('cohortStorageForceUnverified').checked = false;
}

async function checkCohortStorageSync() {
    const panel = document.getElementById('cohortStoragePanel');
    const badge = document.getElementById('cohortStorageBadge');
    const detail = document.getElementById('cohortStorageDetail');
    const cleanupBtn = document.getElementById('cohortCleanupStorageBtn');
    const forceWrap = document.getElementById('cohortStorageForceUnverifiedWrap');
    const forceCheckbox = document.getElementById('cohortStorageForceUnverified');
    const forceLabel = document.getElementById('cohortStorageForceUnverifiedLabel');
    if (!panel || !lastProjectId) { if (panel) panel.style.display = 'none'; return; }

    panel.style.display = 'block';
    panel.className = 'alert alert-secondary py-2 px-3 small mb-3';
    _cohortStorageSyncCheck.checking = true;
    badge.className = 'badge bg-secondary';
    badge.textContent = 'Checking...';
    detail.innerHTML = '';
    cleanupBtn.style.display = 'none';
    forceWrap.style.display = 'none';
    forceCheckbox.checked = false;
    _cohortStorageOverrideKind = null;
    const key = _cohortStorageKey = _cohortStorageKeyNow();

    const maxConcurrent = document.getElementById('cohort_max_concurrent').value || 50;
    const params = new URLSearchParams({
        project_id: lastProjectId,
        pipeline_id: currentPipelineId || '',
        max_concurrent: maxConcurrent,
    });

    let data;
    try {
        const resp = await fetch(`/cohort/check_storage_sync?${params}`);
        data = await resp.json();
    } catch (err) {
        if (key !== _cohortStorageKeyNow()) return;
        _cohortStorageSyncCheck = { checking: false, error: 'Request failed: ' + err, canReclaim: false };
        badge.className = 'badge bg-danger';
        badge.textContent = 'Error';
        detail.textContent = _cohortStorageSyncCheck.error;
        return;
    }

    if (key !== _cohortStorageKeyNow()) return;   // switched while waiting
    _cohortStorageSyncCheck.checking = false;
    _cohortStorageSyncCheck.canReclaim = !!data.can_reclaim;
    _cohortStorageSyncCheck.completeness = data.completeness || null;

    if (!data.output_cloned) {
        panel.className = 'alert alert-secondary py-2 px-3 small mb-3';
        badge.className = 'badge bg-secondary';
        badge.textContent = 'Not cloned';
        detail.textContent = 'Output dataset not cloned yet -- nothing to reclaim.';
        return;
    }

    if (data.can_reclaim) {
        const pipelineName = data.completeness && data.completeness.pipeline;
        panel.className = 'alert alert-success py-2 px-3 small mb-3';
        badge.className = 'badge bg-success';
        badge.textContent = 'Fully synced & complete';
        detail.textContent = pipelineName
            ? `Input/output clones are synced and pipeline '${pipelineName}' output is complete -- safe to reclaim.`
            : 'Input/output clones can be safely reclaimed.';
        cleanupBtn.style.display = 'inline-flex';
        return;
    }

    const sync = data.output_sync || {};
    if (!sync.ok) {
        panel.className = 'alert alert-warning py-2 px-3 small mb-3';
        badge.className = 'badge bg-warning text-dark';
        badge.textContent = 'Not synced';
        detail.textContent = `Output clone has ${sync.uncommitted || 0} uncommitted path(s), `
            + `${sync.unpushed || 0} unpushed commit(s)`
            + (sync.error ? ` -- ${sync.error}` : '')
            + '. Cannot reclaim until fully synced.';
        return;
    }

    // Synced, but the pipeline-specific completeness check (run only once
    // sync passes) didn't come back clean. Both cases below are
    // overridable -- unlike the sync check above, there's a legitimate
    // "I know why this is expected" story for incomplete/unverifiable
    // pipeline output (known-bad subjects, a custom app with no checker).
    const completeness = data.completeness || {};
    panel.className = 'alert alert-warning py-2 px-3 small mb-3';
    badge.className = 'badge bg-warning text-dark';

    if (completeness.supported) {
        badge.textContent = 'Incomplete output';
        const missing = completeness.missing_items || [];
        detail.innerHTML = `Output clone is synced, but '${completeness.pipeline}' is missing `
            + `${missing.length} item(s):`
            + _renderMissingItemsList(missing, 5);
        forceLabel.textContent = "I understand this pipeline's output is incomplete and want to "
            + 'remove the local HPC copy anyway';
        _cohortStorageOverrideKind = 'incomplete';
    } else {
        badge.textContent = 'Unverified';
        detail.textContent = completeness.error
            || `No automated completeness checker is available for pipeline '${completeness.pipeline}'.`;
        forceLabel.textContent = "I've manually verified this pipeline's output is complete";
        _cohortStorageOverrideKind = 'unsupported';
    }
    forceWrap.style.display = 'block';
    forceCheckbox.onchange = () => {
        cleanupBtn.style.display = forceCheckbox.checked ? 'inline-flex' : 'none';
    };
}

async function cleanupCohortLocalStorage() {
    const forceCheckbox = document.getElementById('cohortStorageForceUnverified');
    const forceChecked = !!(forceCheckbox && forceCheckbox.checked);
    const forceIncompleteOutput = forceChecked && _cohortStorageOverrideKind === 'incomplete';
    const forceUnverified = forceChecked && _cohortStorageOverrideKind === 'unsupported';

    let confirmMsg = 'Reclaim local HPC disk for this dataset?\n\n'
        + 'This runs `datalad drop` on BOTH the input clone and output clone '
        + '(git-annex refuses if it cannot confirm content is safe elsewhere -- '
        + 'this is not a raw delete, and repo metadata stays intact for a fast '
        + 're-fetch later).';
    if (forceIncompleteOutput) {
        const completeness = _cohortStorageSyncCheck.completeness || {};
        const missingCount = (completeness.missing_items || []).length;
        confirmMsg += `\n\nWARNING: pipeline output is INCOMPLETE (${missingCount} missing `
            + `item(s) for '${completeness.pipeline}'). This only deletes the LOCAL COPY on `
            + 'the HPC -- the data already synced to the datalad server is NOT affected and '
            + 'stays there.\n\nProceed with removing the incomplete local copy?';
    } else if (forceUnverified) {
        confirmMsg += '\n\nWARNING: output completeness for this pipeline could NOT be '
            + 'automatically verified -- you are proceeding on your own manual check. This '
            + 'only deletes the LOCAL COPY on the HPC -- the data already synced to the '
            + 'datalad server is NOT affected and stays there.';
    }
    confirmMsg += '\n\nContinue?';
    if (!confirm(confirmMsg)) return;

    const cleanupBtn = document.getElementById('cohortCleanupStorageBtn');
    cleanupBtn.disabled = true;
    const maxConcurrent = document.getElementById('cohort_max_concurrent').value || 50;
    try {
        const resp = await fetch('/cohort/cleanup_local_storage', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                project_id: lastProjectId,
                pipeline_id: currentPipelineId || '',
                max_concurrent: maxConcurrent,
                force_unverified: forceUnverified,
                force_incomplete_output: forceIncompleteOutput,
            }),
        });
        const data = await resp.json();
        logHPC(data.ok ? 'Reclaimed local input/output clone storage.' : (data.error || 'Failed to reclaim local storage.'), !data.ok);
    } catch (err) {
        logHPC('Request failed: ' + err, true);
    } finally {
        cleanupBtn.disabled = false;
        checkCohortStorageSync();
    }
}

function _basenameOf(path) {
    const trimmed = (path || '').replace(/\/+$/, '');
    const parts = trimmed.split('/');
    return parts[parts.length - 1] || '';
}

function updateCohortDatasetDisplay(bidsFolderOverride) {
    const display = document.getElementById('cohortDatasetIdDisplay');
    if (!display) return;
    const bidsFolder = bidsFolderOverride !== undefined
        ? bidsFolderOverride
        : (document.getElementById('bids_folder')?.value || '');
    display.value = bidsFolder ? _basenameOf(bidsFolder) : '(load a project with a BIDS Dataset Folder set)';
}

async function previewCohortConfig() {
    const pre = document.getElementById('cohortConfigPreview');
    if (!_requireSavedProjectForHpc('previewing the cohort config')) return;

    const maxConcurrent = document.getElementById('cohort_max_concurrent').value || 50;
    const batchSize = document.getElementById('cohort_batch_size').value || 10;
    const params = new URLSearchParams({
        project_id: lastProjectId,
        pipeline_id: currentPipelineId || '',
        max_concurrent: maxConcurrent,
        batch_size: batchSize,
    });

    try {
        const resp = await fetch(`/cohort/preview_config?${params}`);
        const data = await resp.json();
        if (!resp.ok || data.error) {
            pre.style.display = 'block';
            pre.textContent = 'Error: ' + (data.error || 'Failed to derive config.');
            return;
        }
        pre.style.display = 'block';
        pre.textContent = JSON.stringify(data.config, null, 2);
    } catch (err) {
        pre.style.display = 'block';
        pre.textContent = 'Request failed: ' + err.message;
    }
}

function _cohortSetBusy(busy, command) {
    ['cohortSetupBtn','cohortSubmitBtn','cohortStatusBtn','cohortSubmitSubregionsBtn'].forEach(id => {
        document.getElementById(id).disabled = busy;
    });
    document.getElementById('cohortCancelBtn').style.display = busy ? 'inline-flex' : 'none';
    const badge = document.getElementById('cohortBadge');
    const msg   = document.getElementById('cohortStatusMsg');
    document.getElementById('cohortStatusBadge').style.display = 'block';
    if (busy) {
        badge.className = 'badge bg-warning text-dark';
        badge.textContent = 'running';
        msg.textContent   = command;
        window.step5Flow?.jobStarted(command, { dryRun: !!document.getElementById('cohortDryRun')?.checked });
    }
}

function _cohortSetDone(status, command) {
    ['cohortSetupBtn','cohortSubmitBtn','cohortStatusBtn','cohortSubmitSubregionsBtn'].forEach(id => {
        document.getElementById(id).disabled = false;
    });
    if (typeof updateSubregionSegmentationSubmitAvailability === 'function') {
        updateSubregionSegmentationSubmitAvailability();
    }
    // Re-apply the pilot gate: the loop above just re-enabled Submit.
    if (window.pilotPanel) window.pilotPanel.updateSubmitGate();
    document.getElementById('cohortCancelBtn').style.display = 'none';
    const badge = document.getElementById('cohortBadge');
    const msg   = document.getElementById('cohortStatusMsg');
    badge.className = status === 'completed'
        ? 'badge bg-success' : status === 'cancelled'
        ? 'badge bg-secondary' : 'badge bg-danger';
    badge.textContent = status;
    msg.textContent   = `${command} finished`;
    window.step5Flow?.jobDone(status);
    // Now, not at the next poll; also discards an answer requested mid-job.
    window.stepBar?.panels?.cohort?.refresh();
}

async function runCohort(command) {
    if (!_requireSavedProjectForHpc(`running cohort ${command}`)) return;
    if (command === 'submit-subregions'
            && typeof isSubregionSegmentationReady === 'function'
            && !isSubregionSegmentationReady()) {
        updateSubregionSegmentationSubmitAvailability();
        logHPC('Enable subregion segmentation and select at least one structure before submitting it.', true);
        return;
    }

    const dryRun = document.getElementById('cohortDryRun').checked;
    // Pre-existing checkbox that was never actually wired to a request --
    // submit_bids_cohort.sh has supported --resume all along, the GUI just
    // never sent it.
    const resumeEl = document.getElementById('cohortResume');
    const resume = !!(resumeEl && resumeEl.checked);
    const maxConcurrent = document.getElementById('cohort_max_concurrent').value || 50;
    const batchSize = document.getElementById('cohort_batch_size').value || 10;
    // Pilot runs go through the pilot gate panel (static/js/pilot_panel.js),
    // which posts /cohort/run itself with the chosen pilot_subject.

    _cohortLastLogLen = 0;
    _cohortSetBusy(true, command);
    logHPC(`Starting cohort ${command}${dryRun ? ' (dry-run)' : ''}${resume ? ' (resume)' : ''}…`);

    let resp;
    try {
        resp = await fetch('/cohort/run', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                command,
                project_id: lastProjectId,
                pipeline_id: currentPipelineId || '',
                dry_run: dryRun,
                resume,
                max_concurrent: maxConcurrent,
                batch_size: batchSize,
            }),
        });
    } catch (err) {
        logHPC(`Network error: ${err}`, true);
        _cohortSetDone('failed', command);
        return;
    }

    let data;
    try {
        data = await resp.json();
    } catch (err) {
        logHPC(`Unreadable server reply (HTTP ${resp.status}): ${err}`, true);
        _cohortSetDone('failed', command);
        return;
    }
    if (!resp.ok || data.error) {
        logHPC(data.error || 'Unknown error', true);
        _cohortSetDone('failed', command);
        return;
    }

    cohortTrackJob(data.job_id, command);
}

function cohortJobActive() { return _cohortPollTimer !== null; }

// Start polling a job started by runCohort or by the pilot gate panel.
function cohortTrackJob(jobId, command) {
    _cohortJobId = jobId;
    if (_cohortPollTimer) clearInterval(_cohortPollTimer);
    _cohortLastLogLen = 0;
    _cohortSetBusy(true, command);
    logHPC(`Job started: ${_cohortJobId}`);
    _cohortPollTimer = setInterval(() => _cohortPoll(command), 1500);
    if (window.pilotPanel) window.pilotPanel.updateSubmitGate();
}

async function _cohortPoll(command) {
    if (!_cohortJobId) return;
    let data;
    try {
        const r = await fetch(`/cohort/job_status?job_id=${_cohortJobId}`);
        data = await r.json();
    } catch { return; }

    const log = data.log_tail || '';
    if (log.length > _cohortLastLogLen) {
        const newText = log.slice(_cohortLastLogLen);
        const out = document.getElementById('hpcLogOutput');
        out.textContent += newText;
        out.scrollTop = out.scrollHeight;
        _cohortLastLogLen = log.length;
    }

    if (data.status === 'completed' || data.status === 'failed' || data.status === 'cancelled') {
        clearInterval(_cohortPollTimer);
        _cohortPollTimer = null;
        _cohortSetDone(data.status, command);
        logHPC(`Cohort ${command} ${data.status}` + (data.returncode != null ? ` (exit ${data.returncode})` : ''));
    }
}

async function cancelCohort() {
    if (!_cohortJobId) return;
    await fetch('/cohort/cancel', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ job_id: _cohortJobId }),
    });
    if (_cohortPollTimer) { clearInterval(_cohortPollTimer); _cohortPollTimer = null; }
    _cohortSetDone('cancelled', 'cancel');
    logHPC('Cohort job cancelled');
}
