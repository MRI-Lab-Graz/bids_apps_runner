/* Machine settings drawer: status line, form filling, and the server DataLad check.
   Sets the `globalMachineSettings` the inline <script> declares. */

function updateMachineSettingsStatus(message, isError = false) {
    const statusEl = document.getElementById('machine_settings_status');
    if (!statusEl) return;
    statusEl.className = isError ? 'small text-danger mt-2' : 'small text-muted mt-2';
    statusEl.textContent = message || '';
}

function populateMachineSettingsForm(data) {
    globalMachineSettings = data;
    const effective = (data && data.effective) || {};

    const machineEl = document.getElementById('machine_settings_machine_id');
    if (machineEl) machineEl.value = data.machine_id || '';

    const resolvedEngine = effective.resolved_container_engine || effective.preferred_container_engine || 'apptainer';
    const resolvedEl = document.getElementById('machine_settings_resolved_engine');
    if (resolvedEl) resolvedEl.value = resolvedEngine;

    document.getElementById('machine_settings_preferred_engine').value = effective.preferred_container_engine || 'auto';
    document.getElementById('machine_settings_allow_apptainer').checked = effective.allow_apptainer !== false;
    document.getElementById('machine_settings_allow_docker').checked = effective.allow_docker !== false;
    document.getElementById('machine_settings_apptainer_folder').value = effective.default_apptainer_folder || '';
    document.getElementById('machine_settings_apptainer_container').value = effective.default_apptainer_container || '';
    document.getElementById('machine_settings_default_tmp_folder').value = effective.default_tmp_folder || '';
    document.getElementById('machine_settings_default_templateflow_dir').value = effective.default_templateflow_dir || '';
    document.getElementById('machine_settings_docker_repo').value = effective.default_docker_repo || '';
    document.getElementById('machine_settings_docker_tag').value = effective.default_docker_tag || 'latest';
    document.getElementById('machine_settings_default_jobs').value = effective.default_jobs || 1;
    document.getElementById('machine_settings_server_datalad_bin').value = effective.server_datalad_bin || '';
    _clearServerDataladResult();

    const path = data.path || 'configs/global_settings.json';
    const osName = data.os || 'Unknown OS';
    if (data.autodetected) {
        updateMachineSettingsStatus(`Auto-detected defaults for ${osName}. Save once to persist in ${path}.`);
    } else {
        updateMachineSettingsStatus(`Settings file: ${path}`);
    }
}

function _clearServerDataladResult() {
    document.getElementById('serverDataladResult')?.replaceChildren();
}

// Server text only ever goes in through textContent.
function _showServerDatalad(text, ok, host = '') {
    const line = document.createElement('div');
    line.className = ok === undefined ? 'text-muted' : ok ? 'text-success' : 'text-danger';
    line.textContent = text;
    const nodes = [line];
    if (host) {
        const block = document.createElement('pre');
        block.className = 'border rounded p-2 mt-2 mb-0';
        block.textContent = [
            `ssh ${host}`,
            'python3 -m venv ~/datalad-venv',
            '~/datalad-venv/bin/pip install datalad git-annex',
            'echo "$HOME/datalad-venv/bin"   # put this line\'s output in the field',
        ].join('\n');
        nodes.push(block);
    }
    document.getElementById('serverDataladResult').replaceChildren(...nodes);
}

async function checkServerDatalad() {
    const field = document.getElementById('machine_settings_server_datalad_bin');
    const button = document.getElementById('serverDataladCheckBtn');
    const folder = field.value.trim();
    const stale = () => field.value.trim() !== folder;
    button.disabled = true;
    _showServerDatalad('Checking…');
    try {
        const resp = await fetch('/server_datalad/check', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ folder })
        });
        const data = await resp.json();
        if (stale()) return;
        if (data.ok) {
            _showServerDatalad(`Works: ${data.folder || "the server's own DataLad"} on ${data.host} (${data.source})`, true);
        } else {
            _showServerDatalad(data.error || data.message, false, data.host);
        }
    } catch (e) {
        if (!stale()) _showServerDatalad(`Check failed: ${e.message}`, false);
    } finally {
        button.disabled = false;
    }
}

document.addEventListener('input', (e) => {
    if (e.target.id === 'machine_settings_server_datalad_bin') _clearServerDataladResult();
});
