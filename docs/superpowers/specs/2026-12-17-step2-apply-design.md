# Step 2 "Apply" button — short design

## Intent
Step 2 (Container & Tools) turned green as soon as the form held a container
that exists on disk. The user never confirmed it, and nothing marked the choice
as accepted. Green should mean "chosen and applied", not "the form happens to
hold a valid value".

## Goals / non-goals
- Goal: an **Apply** button in the Container & Tools section. Step 2 cannot be
  green while its fields differ from what was last applied.
- Goal: the pattern is reusable for later steps, but only where a choice needs
  approving (decided with the user, 2026-12-17: not every step).
- Non-goal: a per-step partial save; the single Save with dirty counter stays
  in slice 3. Non-goal: Apply on steps 3-5 now.
- Anti-goal: a loaded, already-saved project starting amber. It starts applied.

## Approaches
1. Apply on every step: simple and uniform, but several buttons, the very
   clutter the hostile assessment criticised. Rejected by the user.
2. **Apply only where a choice needs approving, starting with step 2. (chosen)**

Implementation options for what Apply does:
- A. Snapshot only (client-side flag, no save): cheap, but a reload loses it
  and the server filesystem checks keep reading the old saved file.
- B. **Apply = existing project save + snapshot (chosen, my call).** Reuses
  `handleSaveAndRun(false)`, so the server `/run_readiness/fs` checks see the
  applied values and green is honest. Cost: Apply saves the whole project
  config, not just step 2 fields. Slice 3 replaces this with the single Save.

## Design
- New `static/js/step_apply.js` (+ `tests_js/step_apply.test.js`):
  - `STEP2_FIELDS`: container_folder, container_engine, container_app_select,
    container_select, fs_license_file.
  - `readStep2Values()`, `markApplied()` (snapshot current values),
    `isStep2Applied()` (current equals snapshot; true when no snapshot has
    been taken for a loaded project).
  - `applyStep2()`: awaits the project save; only on success calls
    `markApplied()` then `stepBar.refresh()`. On failure shows the error and
    stays unapplied.
- Project load / pipeline switch calls `markApplied()` after the form is
  populated, so saved projects start applied.
- `step_status.js` `mergeChecks`: a new client source flag `step2Pending`
  turns step 2 amber ("changes not applied") whenever it is true, and step 2
  is never green while pending. Field `input`/`change` events on the step 2
  fields re-evaluate it.
- Button in `templates/index.html` at the bottom of the Container & Tools
  card, disabled when nothing is pending, plus the amber pill style.

## Left to the builder
Exact amber styling, wording of the pending note, and which event hooks on the
step 2 fields (reuse the step bar's existing client-refresh listener).

## Tests
JS: snapshot equals current → applied; edit field → pending; apply success →
applied; save failure → stays pending; project load starts applied; step 2
never green while pending. Python: none (no backend change).

Deviation: no amber state exists; pending is a blocking red `step2_applied` client check with a failNote. Any successful save (not only the Apply button) counts as applying.
