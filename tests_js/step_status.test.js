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
    it('pilot_done maps to step 5 with pilotRunBtn', () => {
        expect(CHECK_TABLE.pilot_done).toEqual({ step: 5, fieldId: 'pilotRunBtn' });
        const r = mergeChecks([src('serverCohort', [ok('project'), bad('pilot_done')])]);
        expect(step(r, 5).state).toBe('red');
        const r2 = mergeChecks([src('serverCohort', [ok('project'), ok('pilot_done')])]);
        expect(step(r2, 5).state).toBe('green');
    });

    it('a missing setup marker sits in step 5 without turning it red', () => {
        const r = mergeChecks([src('serverCohort', [ok('project'), bad('setup_done', { blocking: false })])]);
        expect(step(r, 5).checks.map((c) => [c.id, c.fieldId])).toEqual([['setup_done', 'cohortSetupBtn']]);
        expect(step(r, 5).state).toBe('green');
    });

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

    it('app_name_matches_output maps to step 2 and turns it red when not ok', () => {
        const r = mergeChecks([src('serverLocal', [ok('project'), ok('bids_folder'), bad('app_name_matches_output')])]);
        expect(step(r, 2).state).toBe('red');
        const r2 = mergeChecks([src('serverLocal', [ok('project'), ok('bids_folder'), ok('app_name_matches_output')])]);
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

    it('same-tier duplicate across two server sources keeps the worse (ok first, red second)', () => {
        const r = mergeChecks([
            src('serverLocal', [ok('project'), ok('bids_folder')]),
            src('serverCohort', [ok('project'), bad('bids_folder')]),
        ]);
        expect(step(r, 2).state).toBe('red');
    });

    it('same-tier duplicate across two server sources keeps the worse (red first, ok second)', () => {
        const r = mergeChecks([
            src('serverLocal', [ok('project'), bad('bids_folder')]),
            src('serverCohort', [ok('project'), ok('bids_folder')]),
        ]);
        expect(step(r, 2).state).toBe('red');
    });

    it('same-source duplicate keeps the worse', () => {
        const r = mergeChecks([src('serverLocal', [ok('project'), ok('bids_folder'), bad('bids_folder')])]);
        expect(step(r, 2).state).toBe('red');
        expect(step(r, 2).checks.length).toBe(1);
    });

    it('same-tier unknown beats ok', () => {
        const r = mergeChecks([
            src('serverLocal', [ok('project'), ok('bids_folder')]),
            src('serverCohort', [ok('project'), ok('bids_folder', { pending: true })]),
        ]);
        expect(step(r, 2).state).toBe('grey');
    });

    it('server ok copy overriding a NON-blocking client red copy goes green', () => {
        const r = mergeChecks([
            src('clientRunner', [ok('project'), bad('bids', { blocking: false })]),
            src('serverLocal', [ok('project'), ok('bids_folder')]),
        ]);
        expect(step(r, 2).state).toBe('green');
    });

    it.each([
        ['clientRunner', [1, 2, 3]],
        ['clientHpc', [1, 4]],
        ['serverLocal', [1, 2, 3, 4]],
        ['serverCohort', [1, 2, 3, 4, 5]],
        ['serverFs', [2]],
    ])('failing %s greys the steps it feeds', (source, feeds) => {
        const others = [src('serverFs', [ok('project'), ok('bids_exists'), ok('options'), ok('hpc_mem'), ok('datalad_compute')])];
        const r = mergeChecks([...others.filter((o) => o.source !== source), src(source, [], false)]);
        feeds.forEach((n) => expect(step(r, n).state).toBe('grey'));
    });

    it('a non-blocking unknown check does not affect state', () => {
        const r = mergeChecks([src('serverLocal', [ok('project'), ok('bids_folder'),
            ok('templateflow_dir', { blocking: false, pending: true })])]);
        expect(step(r, 2).state).toBe('green');
    });

    it('project check missing => steps 2-5 grey', () => {
        const r = mergeChecks([src('serverLocal', [ok('bids_folder'), ok('options')])]);
        [2, 3, 4, 5].forEach((n) => expect(step(r, n).state).toBe('grey'));
        expect(step(r, 1).state).toBe('grey');
    });

    it('project check unknown => steps 2-5 grey', () => {
        const r = mergeChecks([src('clientRunner', [ok('project', { pending: true }), ok('bids')])]);
        [1, 2, 3, 4, 5].forEach((n) => expect(step(r, n).state).toBe('grey'));
    });
    it('client blocking red + server ok => step stays red (green may never coexist with a blocking red)', () => {
        const r = mergeChecks([
            src('clientRunner', [ok('project'), bad('bids')]),
            src('serverLocal', [ok('project'), ok('bids_folder')]),
        ]);
        expect(step(r, 2).state).toBe('red');
        expect(step(r, 2).checks[0].from).toBe('clientRunner');
    });

    it('client unknown/pending + server ok => server wins', () => {
        const r = mergeChecks([
            src('clientRunner', [ok('project'), ok('bids', { pending: true })]),
            src('serverLocal', [ok('project'), ok('bids_folder')]),
        ]);
        expect(step(r, 2).state).toBe('green');
    });

    it('client ok + server red => red', () => {
        const r = mergeChecks([
            src('clientRunner', [ok('project'), ok('bids')]),
            src('serverLocal', [ok('project'), bad('bids_folder')]),
        ]);
        expect(step(r, 2).state).toBe('red');
    });

    it('notify_email points at the runner field #notify_email', () => {
        const r = mergeChecks([src('serverLocal', [ok('project'), bad('notify_email')])]);
        expect(step(r, 4).checks[0].fieldId).toBe('notify_email');
    });

    it('same-tier tie at equal badness: blocking red beats non-blocking red', () => {
        const r = mergeChecks([src('serverLocal', [
            ok('project'),
            bad('bids_folder', { blocking: false }),
            bad('bids_folder'),
        ])]);
        expect(step(r, 2).state).toBe('red');
        const r2 = mergeChecks([src('serverLocal', [
            ok('project'),
            bad('bids_folder'),
            bad('bids_folder', { blocking: false }),
        ])]);
        expect(step(r2, 2).state).toBe('red');
    });

    it('step 1 is never green without a project check, even if pipeline is ok', () => {
        const r = mergeChecks([src('clientRunner', [ok('pipeline')])]);
        expect(step(r, 1).state).toBe('grey');
        const r2 = mergeChecks([src('clientRunner', [bad('project'), ok('pipeline')])]);
        expect(step(r2, 1).state).toBe('red');
        const r3 = mergeChecks([src('clientRunner', [ok('project', { pending: true }), ok('pipeline')])]);
        expect(step(r3, 1).state).toBe('grey');
    });
});
