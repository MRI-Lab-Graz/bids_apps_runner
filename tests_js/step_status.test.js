import { describe, it, expect, beforeEach, vi } from 'vitest';
import { loadScript } from './helpers/loadScript.js';

beforeEach(() => {
    loadScript('step_status.js');
});

const ok = (id, extra = {}) => ({ id, label: id, ok: true, blocking: true, ...extra });
const bad = (id, extra = {}) => ({ id, label: id, ok: false, blocking: true, ...extra });
const step = (res, n) => res.steps.find((s) => s.id === n);
const src = (source, checks, okFlag = true) => ({ source, ok: okFlag, checks });

describe('mergeChecks', () => {
    it('all blocking checks ok => step green', () => {
        const r = mergeChecks([src('serverLocal', [ok('project'), ok('bids_folder'), ok('output_folder')])]);
        expect(step(r, 2).state).toBe('green');
        expect(step(r, 1).state).toBe('green');
    });

    it('one blocking failure => red; non-blocking failure => still green', () => {
        const r = mergeChecks([src('serverLocal', [ok('project'), bad('bids_folder'), ok('output_folder')])]);
        expect(step(r, 2).state).toBe('red');
        const r2 = mergeChecks([src('serverLocal', [ok('project'), bad('templateflow_dir', { blocking: false }), ok('bids_folder')])]);
        expect(step(r2, 2).state).toBe('green');
    });

    it('no project => step1 red, steps 2-5 grey even if their checks are ok', () => {
        const r = mergeChecks([src('serverLocal', [bad('project'), ok('bids_folder'), ok('options'), ok('hpc_mem'), ok('datalad_compute')])]);
        expect(step(r, 1).state).toBe('red');
        [2, 3, 4, 5].forEach((n) => expect(step(r, n).state).toBe('grey'));
    });

    it('source ok:false => steps it feeds grey, never green', () => {
        const r = mergeChecks([
            src('serverLocal', [], false),
            src('clientRunner', [ok('project'), ok('bids')]),
        ]);
        expect(step(r, 2).state).toBe('grey');
        expect(step(r, 3).state).toBe('grey');
    });

    it('pending and state:unknown checks behave as unknown (grey)', () => {
        const r = mergeChecks([src('clientRunner', [ok('project'), ok('options', { pending: true }), ok('bids', { state: 'unknown' })])]);
        expect(step(r, 3).state).toBe('grey');
        expect(step(r, 2).state).toBe('grey');
    });

    it('server result wins on overlap', () => {
        const r = mergeChecks([
            src('clientRunner', [ok('project'), ok('bids')]),
            src('serverLocal', [ok('project'), bad('bids_folder')]),
        ]);
        expect(step(r, 2).state).toBe('red');
        expect(step(r, 2).checks.length).toBe(1);
        expect(step(r, 2).checks[0].canonicalId).toBe('bids');
        expect(step(r, 2).checks[0].from).toBe('serverLocal');
    });

    it('client check alone cannot make a step green when the server source failed', () => {
        const r = mergeChecks([
            src('clientRunner', [ok('project'), ok('bids'), ok('output'), ok('container')]),
            src('serverLocal', [], false),
        ]);
        expect(step(r, 2).state).toBe('grey');
    });

    it('unmapped id lands in the source default step, stays blocking, and warns once', () => {
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        const r = mergeChecks([src('serverCohort', [ok('project'), bad('mystery_check')])]);
        mergeChecks([src('serverCohort', [ok('project'), bad('mystery_check')])]);
        const c = step(r, 5).checks.find((x) => x.id === 'mystery_check');
        expect(c.blocking).toBe(true);
        expect(c.unknown).toBe(false);
        expect(step(r, 5).state).toBe('red');
        expect(warn).toHaveBeenCalledTimes(1);
        warn.mockRestore();
    });

    it('empty sources => every step grey', () => {
        const r = mergeChecks([]);
        expect(r.steps.length).toBe(5);
        r.steps.forEach((s) => expect(s.state).toBe('grey'));
    });
});
