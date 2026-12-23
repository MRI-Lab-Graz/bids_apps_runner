# Slice 2c: cohort Setup checks and a lasting "setup done" (design)

Part of `2026-12-17-gui-workflow-redesign-design.md` (field findings 1a, 1c).
Size: small. Scope chosen by the user: Setup only. Base: `main` at `9ab41ad`.

## Intent
Setup writes into a shared study repository on the DataLad server. It should
find a bad server or repo state *before* writing anything, say so plainly, and
the page should still know tomorrow whether Setup succeeded.

## Goals
1. **Exit status tells the truth.** `cmd_setup` returns 0 even when datasets
   fail, so today's GUI Setup badge turns green on a failed Setup. It must
   exit non-zero when any dataset failed. (Bug, found while designing.)
2. **Server precheck**, per dataset, one SSH call before anything is created:
   - DataLad on the server (through `datalad.remote_bin`) can really create a
     dataset.
   - The study repo, when it exists, is on a branch other than `derivatives`,
     is not detached, has nothing staged and no `index.lock`. Only ref and
     index commands (`symbolic-ref`, `diff-index --cached`), never
     `git status`.
   - A failure skips that dataset, names the reason and the fix, and writes
     nothing on the server's study or output paths.
3. **Lasting marker.** A successful Setup of a dataset writes
   `<output clone>/.git/prism_setup_done` (date, output URL). Setup removes it
   when it starts on that dataset. It disappears with the clone.
4. **Badge.** `/cohort/readiness` gains a non-blocking check `setup_done`
   (marker present and its URL matches the config). The Setup badge is green
   from it; a job running or failed in this session takes precedence.

## Non-goals
Failure-cause table in Status (later slice, from real logs); blocking Submit on
the marker; installing or upgrading anything on the server.

## Approaches
- **Precheck location.** In `submit_bids_cohort.sh setup` (chosen by the user:
  command line and GUI both get it) vs. a GUI readiness check (polls SSH every
  20 s, and the command line is unprotected).
- **DataLad check.** A throwaway `datalad create` in a `mktemp -d` on the
  server, removed on exit (chosen: tests the thing that fails, needs no version
  number) vs. a minimum version in `cluster.json` (a number we do not know, and
  it can pass while create still fails).
- **"Setup done".** A marker written by Setup (chosen) vs. inferring from the
  clone existing (a directory is not a contract) vs. a GUI-side file (misses
  command-line runs).

## My calls (flag if wrong)
1. The probe writes one temporary directory in the server's `/tmp`. It is the
   only write outside the study's own dataset.
2. Submit is **not** blocked without the marker: cohorts set up before this
   change have none, and the pilot gate already guards Submit. Run Setup again
   (it is idempotent) to get the badge.
3. Dry run checks nothing on the server and writes no marker.

## Constraints
Repo rules (TDD, nothing heavy on the login node, coverage 80%). Study-agnostic:
no study ids or paths in code. The precheck script is tested by running it
against real temporary git repos with a stand-in `datalad` on `PATH`.

## Left to the builder
Function and file layout (a `scripts/lib_setup_check.sh` is expected), message
wording, the `CHECK_TABLE` entry for `setup_done`.
