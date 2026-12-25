import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const html = fs.readFileSync(path.resolve(__dirname, '../templates/index.html'), 'utf8');
const doc = new DOMParser().parseFromString(html, 'text/html');

describe('the machine settings drawer', () => {
    const drawer = doc.getElementById('machineDrawer');

    it('holds every machine field', () => {
        const fields = [...doc.querySelectorAll('[id^="machine_settings_"]')];
        expect(fields.length).toBeGreaterThan(10);
        expect(fields.filter((el) => !drawer?.contains(el)).map((el) => el.id)).toEqual([]);
    });

    it('is outside the tab panels and keeps the page usable', () => {
        expect(drawer.closest('.tab-panel')).toBeNull();
        expect(drawer.getAttribute('data-bs-scroll')).toBe('true');
        expect(drawer.getAttribute('data-bs-backdrop')).toBe('false');
        expect(doc.getElementById('machineSettingsToggleBtn')).toBeNull();
    });

    it('leaves room below the last button for the floating Save button', () => {
        expect(drawer.querySelector('.offcanvas-body').style.paddingBottom).toBe('8rem');
    });

    it('the folder browser opens above it', () => {
        const z = Number(html.match(/#browseModal\s*\{[^}]*z-index:\s*(\d+)/)[1]);
        expect(z).toBeGreaterThan(1045);
    });
});
