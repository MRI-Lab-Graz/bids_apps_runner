import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(__dirname, '..');
const jsDir = path.join(root, 'static/js');
const jsFiles = fs.readdirSync(jsDir).filter((f) => f.endsWith('.js'))
    .map((f) => path.join(jsDir, f));
const sources = [...jsFiles, path.join(root, 'templates/index.html')]
    .map((f) => fs.readFileSync(f, 'utf8'));

describe('schedule*Refresh calls', () => {
    it('every called schedule*Refresh function is defined somewhere', () => {
        const called = new Set();
        for (const f of jsFiles) {
            const code = fs.readFileSync(f, 'utf8').replace(/^\s*\/\/.*$/gm, '');
            for (const m of code.matchAll(/(?<![.\w])(schedule\w+Refresh)\(/g)) {
                if (!/function\s+$/.test(code.slice(Math.max(0, m.index - 12), m.index))) called.add(m[1]);
            }
        }
        const undef = [...called].filter((name) => !sources.some((s) =>
            new RegExp(`function\\s+${name}\\b|\\b${name}\\s*=`).test(s)));
        expect(undef).toEqual([]);
    });
});
