import { describe, it, expect, beforeEach, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { loadScript } from './helpers/loadScript.js';

const html = fs.readFileSync(path.resolve(__dirname, '../templates/index.html'), 'utf8');
const drawer = new DOMParser().parseFromString(html, 'text/html').getElementById('machineDrawer').outerHTML;

const $ = (id) => document.getElementById(id);
const reply = (data, ok = true) => ({ ok, json: async () => data });
const type = (value) => {
    $('machine_settings_server_datalad_bin').value = value;
    $('machine_settings_server_datalad_bin').dispatchEvent(new Event('input', { bubbles: true }));
};
const result = () => $('serverDataladResult');
const button = () => $('serverDataladCheckBtn');
const good = { ok: true, folder: '/srv/u/bin', source: 'yours', host: 'data.example', message: 'DataLad works on data.example' };
const bad = { ...good, ok: false, message: 'datalad: not found' };

loadScript('save_state.js');
loadScript('machine_settings.js');

beforeEach(() => {
    document.body.innerHTML = drawer;
    window.fetch = vi.fn(async () => reply(good));
});

describe('the DataLad folder field', () => {
    it('is labelled and has the example placeholder', () => {
        const field = $('machine_settings_server_datalad_bin');
        expect(document.querySelector(`label[for="${field.id}"]`).textContent).toBe('DataLad folder on the server');
        expect(field.placeholder).toBe('/home/you/datalad-venv/bin');
    });

    it('is filled from the effective settings, and a reload clears the result', async () => {
        await checkServerDatalad();
        populateMachineSettingsForm({ effective: { server_datalad_bin: '/srv/u/bin' } });
        expect($('machine_settings_server_datalad_bin').value).toBe('/srv/u/bin');
        expect(result().textContent).toBe('');
    });

    it('counts a typed value as unsaved', () => {
        saveState.commit('machine', saveState.read('machine'));
        type('/srv/u/bin');
        expect([...saveState.changed('machine')]).toEqual(['machine_settings_server_datalad_bin']);
    });
});

describe('checkServerDatalad', () => {
    it('posts the trimmed folder and reports success', async () => {
        type('  /srv/u/bin ');
        await checkServerDatalad();
        const [url, opts] = fetch.mock.calls[0];
        expect(url).toBe('/server_datalad/check');
        expect(opts.method).toBe('POST');
        expect(JSON.parse(opts.body)).toEqual({ folder: '/srv/u/bin' });
        expect(result().textContent).toBe('Works: /srv/u/bin on data.example (yours)');
        expect(button().disabled).toBe(false);
    });

    it('names the server\'s own DataLad when there is no folder', async () => {
        fetch.mockResolvedValue(reply({ ...good, folder: '', source: 'server' }));
        await checkServerDatalad();
        expect(result().textContent).toBe("Works: the server's own DataLad on data.example (server)");
    });

    it('is disabled and says so while checking', async () => {
        const done = checkServerDatalad();
        expect(button().disabled).toBe(true);
        expect(result().textContent).toBe('Checking…');
        await done;
    });

    it('shows the message and the install block on failure', async () => {
        fetch.mockResolvedValue(reply(bad));
        await checkServerDatalad();
        expect(result().textContent).toContain('datalad: not found');
        expect(result().querySelector('pre').textContent).toBe([
            'ssh data.example',
            'python3 -m venv ~/datalad-venv',
            '~/datalad-venv/bin/pip install datalad git-annex',
            'echo "$HOME/datalad-venv/bin"   # put this line\'s output in the field',
        ].join('\n'));
    });

    it('shows no block without a host', async () => {
        fetch.mockResolvedValue(reply({ ...bad, host: '' }));
        await checkServerDatalad();
        expect(result().querySelector('pre')).toBeNull();
    });

    it('shows the error of a refused request', async () => {
        fetch.mockResolvedValue(reply({ error: 'Not a folder path' }, false));
        await checkServerDatalad();
        expect(result().textContent).toBe('Not a folder path');
    });

    it('reports a fetch error and re-enables the button', async () => {
        fetch.mockRejectedValue(new Error('offline'));
        await checkServerDatalad();
        expect(result().textContent).toBe('Check failed: offline');
        expect(button().disabled).toBe(false);
    });

    it('shows markup in the message as text', async () => {
        fetch.mockResolvedValue(reply({ ...bad, message: '<img src=x>' }));
        await checkServerDatalad();
        expect(result().textContent).toContain('<img src=x>');
        expect(result().querySelector('img')).toBeNull();
    });

    it('editing the field clears the result', async () => {
        await checkServerDatalad();
        type('/other');
        expect(result().textContent).toBe('');
    });

    it('drops a reply for a value no longer in the field', async () => {
        type('/srv/u/bin');
        const done = checkServerDatalad();
        type('/other');
        await done;
        expect(result().textContent).toBe('');
        expect(button().disabled).toBe(false);
    });
});
