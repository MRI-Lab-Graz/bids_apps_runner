# Slice 3a: one Save button with an unsaved-changes count (design)

Date: 2026-12-23. First third of slice 3 of
`2026-12-17-gui-workflow-redesign-design.md` (3b: machine drawer and per-user
server environment; 3c: job time scaling with sessions).

## Intent and why

Settings are saved by several buttons and nothing says which edit is unsaved.
It also loses work: **Save Only** and **Apply** write the old SLURM settings
back and then mark the project saved, and cohort runs read the saved values.

## Goals

1. One Save button, always visible, with the number of unsaved fields.
2. It saves everything that is persisted: project (including SLURM settings)
   and machine settings.
3. Nothing is shown as saved unless it was written.
4. Field groups carry a scope tag: `machine`, `project`, `this run`.

## Non-goals

Machine drawer, server environment, time scaling, any backend change, saving
"this run" fields.

## Approaches

- **A. Compare each field with its value at load or last save (chosen).**
  "3 unsaved" means three fields; undoing an edit lowers the count. Dynamic
  fields need stable keys.
- B. Compare the whole configuration that would be written with the saved file.
  Closer to disk, but page defaults can show a fresh project as unsaved.
  Rejected.

## Design

### Counting (`static/js/save_state.js`, new)
- A snapshot of the tracked fields' values; the count is the number of fields
  that differ, including fields added or removed since the snapshot.
- Tracked: what `initializeProjectDirtyTracking` tracks today plus the machine
  settings fields, minus "this run" fields (pilot subject, run overrides) and
  fields that only pick or filter something (project path, new-project form,
  dialogs).
- Field key: element id; dynamic app options by their flag (and value, for
  checkbox lists).
- Snapshots are taken after a project load or pipeline switch has filled the
  form (with the existing stale-load guard), after machine settings are loaded,
  and after a successful save of that part.
- The count drives today's `projectDirty`, so the "discard changes?" question
  and the browser's leave-page warning keep working, now also for machine
  settings. Values the page sets itself do not count.

### Saving
One function, project first, then machine settings, each reported separately;
a failed part stays counted.

- Project: today's `handleSaveAndRun(false)` path, but with the SLURM settings
  read from the form, including the preset's FreeSurfer/FastSurfer adapter
  adjustment that `saveHPCSettings` does today. `saveHPCSettings` goes.
- SLURM fields unchanged or not shown (no SLURM): the saved values are kept.
  Exception, found while planning: on a SLURM host, settings on screen that
  were never saved (a new project's preset values) count as one unsaved item
  and are written; otherwise cohort submit stays blocked with nothing to save.
- SLURM fields changed but incomplete or malformed (no partition, `32x`): the
  rest is saved, the SLURM settings are not, the reason is shown and those
  fields stay counted.
- Environment JSON that cannot be parsed: nothing is saved.
- Missing required app options or recon spec no longer block Save (they still
  block running); the step badge shows them. (My call.)
- Machine settings are written only if a machine field changed, so an untouched
  page never creates a machine override.
- No project loaded: the project part behaves as today (standalone config file).

### Buttons
- New: Save in a bar that stays visible, `Save (3)`; `Saved` and inactive at 0.
- Removed: Save Loaded Project, Save for This Machine, Save Only, Save Settings
  to Project, step 2 Apply.
- Kept: Load Config, Discard Changes (SLURM), Apply to Runner Form, and the
  off-SLURM "Save & Start Runner", which uses the same save.

### Step 2
"Applied" becomes "saved": step 2 is red while any of its fields is unsaved
(`STEP2_FIELDS`). `step_apply.js` shrinks into `save_state.js`.

## Tests

Vitest: counting (edit, undo, dynamic option added or removed, "this run"
ignored); save includes edited SLURM settings; unchanged SLURM kept; malformed
SLURM keeps the rest and stays counted; broken JSON saves nothing; machine
posted only when changed; failed part stays counted; step 2 red while unsaved;
no removed button left in the markup.

## Left to the builder

Where exactly the bar sits, tag styling, message wording.

## Not verified

Behaviour in a real browser (as for 2b and 2c).
