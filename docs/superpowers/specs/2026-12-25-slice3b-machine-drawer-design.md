# Slice 3b: machine drawer and per-user server DataLad folder (design)

Date: 2026-12-25. Second third of slice 3 of
`2026-12-17-gui-workflow-redesign-design.md` (finding 4b).

## Intent

Machine settings sit inside the Projects tab, and the DataLad install used on
the server is set by hand in `configs/cluster.json`, pointing into one
person's home. Each user should be able to point at their own and see whether
it works before running setup.

## Goals

1. Machine settings open as a drawer from the header ("This machine"), from
   any tab. The block leaves the Projects tab.
2. A new field "DataLad folder on the server" (the `bin` directory), saved in
   the machine settings.
3. A "Check" button beside it: works / does not work, and if not, why and the
   commands to set it up by hand.
4. On a SLURM cluster, machine settings are the same on every node.

## Non-goals

- The app never installs, creates or changes anything on the server.
- No time scaling (3c), no other layout change.
- Terminal setup runs do not read the GUI setting; they use the study config
  or `cluster.json`, as today.

## Approaches

- **A (chosen by the user): the GUI's machine settings.** Settings are
  already per user, and there is no new file. Terminal runs do not see it.
- B: a small file in the home folder, read by GUI and script. Covers terminal
  runs, but is one more settings file.
- Writing it into `cluster.json`: rejected, one value for everyone who shares
  the checkout.

## Design

**Order of precedence:** study config `datalad.remote_bin`, then the user's
GUI setting, then `cluster.json`. The GUI hands its value to
`submit_bids_cohort.sh setup` as the environment variable
`PRISM_REMOTE_BIN`. It must survive the `srun` wrapper. Empty changes nothing.

**Accepted values:** empty, or an absolute path of letters, digits, `.`, `_`,
`-`, `/`. Anything else is refused on save, because the value ends up in a
remote command line.

**Check:** runs the existing `scripts/setup_precheck_remote.sh` over SSH, with
the typed value (saved or not), without a study path, from a compute node.
It creates and removes a throwaway dataset in the server's temp directory,
which setup already does. The script also gains one test: a given folder must
contain an executable `datalad`. Without it a wrong folder silently falls
back to the server's own DataLad and passes.

The server's address is the site's configured remote host (the one project
output URLs are built from), so no project needs to be loaded. With no server
configured, the button reports that. An empty field checks the folder setup
would fall back to (`cluster.json`, else the server's own).
*(Amended while planning: the first version took the address from the loaded
project, which turned out to be unnecessary.)*

**Instructions on failure:** the drawer shows the setup commands (the venv
and `pip install datalad git-annex`) as text to copy. Nothing runs them.

**Machine identity:** today settings are saved under the host name, so what
was saved on the login node is not seen by the GUI on a compute node. On a
SLURM host the key becomes `slurm`. If no `slurm` entry exists yet, existing
per-host entries are used as the starting values (later entries win), so
nothing has to be typed again. Hosts without SLURM keep the host name.

**Saving:** the drawer has its own Save button with the same unsaved count as
the existing one, which the drawer covers. Both run the same save.

## Known limit

"Per user" follows the data folder: several people running one shared
checkout that holds its own `projects/` also share these settings.

## Left to the builder

Where the Check route lives (a `gui/gui_*_routes.py` module), wording, and
moving the drawer's inline functions into `static/js/`.
