"""scripts/annex_cohort_finish.sh -- the cohort finish step on annex-slurm.

Replaces `datalad slurm-finish` + incremental_datalad_save.sh + the
`git status`-based "anything uncommitted?" check, all of which compare index
against worktree and hang on repos with git-annex keys-DB drift (dataset 134,
docs/superpowers/specs/2026-09-09-annex-slurm-design.md).

The contract it enforces: after it exits 0, no regular (unannexed) file is
left under any listed subject. "Done" is a re-scan of the filesystem, not the
finish tool's exit code.

Hermetic: annex-slurm-finish is replaced by a stub that records its argv and
turns each given path into a symlink, which is what the real tool leaves
behind. No git-annex, no network.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
FINISH = SCRIPTS / "annex_cohort_finish.sh"
LIB = SCRIPTS / "lib_annex_paths.sh"

STUB = """#!/usr/bin/env bash
# args: -m MESSAGE PATH...
echo "$*" >> "$CALLS"
[[ "$STUB_MODE" == "noop" ]] && exit 0
shift 2
for p in "$@"; do
    [[ "$STUB_FAIL_ON" == *"$p"* ]] && exit 1
    if [[ ! -L "$p" ]]; then rm -f -- "$p"; ln -s .git/annex/objects/st/ub/KEY/KEY "$p"; fi
    blob=$(printf '%s' "$(readlink -- "$p")" | git hash-object -w --stdin)
    git update-index --add --cacheinfo "120000,$blob,$p"
done
parent=$(git rev-parse -q --verify HEAD || true)
c=$(git commit-tree "$(git write-tree)" ${parent:+-p $parent} -m stub)
git update-ref HEAD "$c"
"""


@pytest.fixture
def ds(tmp_path):
    root = tmp_path / "derivatives"
    root.mkdir()
    # a real (empty) repo: "already committed" for a plain symlink is decided
    # from the index (git ls-files), the one place the filesystem cannot answer
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


def _commit_all(root):
    """Put everything now in the worktree into HEAD (an already-finished state)."""
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "done"],
                   cwd=root, check=True)


def _touch(root, *rels):
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")


@pytest.fixture
def run(tmp_path, ds):
    calls = tmp_path / "calls.log"
    stub = tmp_path / "annex-slurm-finish"
    stub.write_text(STUB)
    stub.chmod(0o755)

    def _run(*args, subjects=("sub-01",), env=None, in_allocation=True):
        lst = tmp_path / "subjects.txt"
        lst.write_text("".join(f"{s}\n" for s in subjects))
        full_env = {
            **os.environ,
            "ANNEX_SLURM_FINISH": str(stub),
            "CALLS": str(calls),
            "STUB_MODE": "",
            "STUB_FAIL_ON": "",
        }
        full_env.pop("SLURM_JOB_ID", None)
        full_env.pop("SLURM_JOBID", None)
        if in_allocation:
            full_env["SLURM_JOB_ID"] = "1"
        full_env.update(env or {})
        proc = subprocess.run(
            ["bash", str(FINISH), "-d", str(ds), "-s", str(lst), "-m", "msg", *args],
            capture_output=True,
            text=True,
            env=full_env,
        )
        logged = calls.read_text().splitlines() if calls.exists() else []
        return proc, logged

    return _run


# ── lib_annex_paths.sh ──────────────────────────────────────────────────────


def _entries(ds, *names):
    out = subprocess.run(
        ["bash", "-c", f'source "{LIB}"; annex_entries_for_names "$1" "${{@:2}}"', "_", str(ds), *names],
        capture_output=True,
        text=True,
    )
    return sorted(out.stdout.split())


def test_entries_match_exact_dot_and_underscore_siblings_only(ds):
    # FreeSurfer-longitudinal layout puts these side by side at the root.
    for name in (
        "sub-01", "sub-01.html", "sub-01_ses-1", "sub-01_ses-1.long.sub-01",
        "sub-010", "sub-010.html", "sub-02",
    ):
        (ds / name).mkdir() if "." not in name or "long" in name else (ds / name).write_text("x")
    assert _entries(ds, "sub-01") == [
        "sub-01", "sub-01.html", "sub-01_ses-1", "sub-01_ses-1.long.sub-01",
    ]


def test_entries_include_fmriprep_freesurfer_subdir_exact_name_only(ds):
    # fMRIPrep writes recon-all output to sourcedata/freesurfer/sub-X, not to a
    # root-level sub-X* entry; QSIRecon reads it back from the server, so the
    # unlock (before reruns) and the commit must both see it.
    (ds / "sub-01").mkdir()
    for name in ("sub-01", "sub-010", "sub-02"):
        (ds / "sourcedata" / "freesurfer" / name).mkdir(parents=True)
    assert _entries(ds, "sub-01") == ["sourcedata/freesurfer/sub-01", "sub-01"]


def test_entries_for_name_with_only_freesurfer_output_are_found(ds):
    (ds / "sourcedata" / "freesurfer" / "sub-01").mkdir(parents=True)
    assert _entries(ds, "sub-01") == ["sourcedata/freesurfer/sub-01"]


def test_entries_include_nested_derivatives_dataset_subject_outputs(ds):
    # QSIRecon writes its results to derivatives/qsirecon-<spec>/sub-X/..., not to
    # a root-level sub-X (2026-11-27: only 14 shallow files were committed and
    # 8.6 GB of connectomes/SIFT2 weights stayed on the HPC clone). Same exact /
    # .* / _* rule as the root, so sub-01 does not swallow sub-010.
    nested = ds / "derivatives" / "qsirecon-MRtrix3_fork-SS3T_act-HSVS"
    for name in ("sub-01", "sub-010", "sub-02"):
        (nested / name).mkdir(parents=True)
    (nested / "sub-01_ses-1.html").write_text("x")
    (nested / "sub-010_ses-1.html").write_text("x")
    (ds / "sub-01").mkdir()
    assert _entries(ds, "sub-01") == [
        "derivatives/qsirecon-MRtrix3_fork-SS3T_act-HSVS/sub-01",
        "derivatives/qsirecon-MRtrix3_fork-SS3T_act-HSVS/sub-01_ses-1.html",
        "sub-01",
    ]


def test_finish_commits_nested_derivatives_output_of_a_subject(run, ds):
    nested = "derivatives/qsirecon-X/sub-01/ses-1/dwi"
    _touch(ds, "sub-01/anat/a.nii.gz", f"{nested}/sub-01_connectivity.mat",
           "derivatives/qsirecon-X/sub-02/ses-1/dwi/other.mat")
    proc, calls = run()
    assert proc.returncode == 0, proc.stderr
    joined = " ".join(calls)
    assert f"{nested}/sub-01_connectivity.mat" in joined
    assert "sub-02" not in joined


def test_finish_commits_freesurfer_output_of_a_subject(run, ds):
    _touch(ds, "sub-01/anat/a.nii.gz", "sourcedata/freesurfer/sub-01/surf/lh.white",
           "sourcedata/freesurfer/sub-02/surf/lh.white")
    proc, calls = run()
    assert proc.returncode == 0, proc.stderr
    joined = " ".join(calls)
    assert "sourcedata/freesurfer/sub-01/surf/lh.white" in joined
    assert "sub-02" not in joined
    assert not (ds / "sourcedata/freesurfer/sub-01/surf/lh.white").is_file() or (
        ds / "sourcedata/freesurfer/sub-01/surf/lh.white"
    ).is_symlink()


def test_finish_commits_plain_symlinks_but_not_annex_links_or_tracked_ones(run, ds):
    # recon-all's surf/lh.pial -> lh.pial.T1 is a plain symlink: the finish tool
    # must be handed it (it is not in git yet), or the server never gets it.
    # Annex links are already committed content; a plain symlink already in HEAD
    # must not be handed over again (the re-scan has to come out clean).
    surf = "sourcedata/freesurfer/sub-01/surf"
    _touch(ds, f"{surf}/lh.pial.T1", "sub-01/a.txt")
    os.symlink("lh.white.preaparc.H", ds / surf / "lh.white.H")
    os.symlink("../../.git/annex/objects/aa/bb/KEY/KEY", ds / "sub-01" / "annexed.nii.gz")
    _commit_all(ds)  # lh.white.H and annexed.nii.gz are already committed ...
    os.symlink("lh.pial.T1", ds / surf / "lh.pial")  # ... lh.pial is new

    proc, calls = run()
    assert proc.returncode == 0, proc.stderr
    handed = " ".join(calls).split()
    assert f"{surf}/lh.pial" in handed
    assert f"{surf}/lh.white.H" not in handed
    assert "sub-01/annexed.nii.gz" not in handed


def test_annex_link_in_the_index_but_not_in_head_is_still_committed(run, ds):
    # 2026-11-27, fMRIPrep 065: the finish tool died mid-run (stale NFS handle)
    # AFTER setkey/fromkey had turned all 396 files into annex links and staged
    # them in the index, but BEFORE the commit. A re-run that asks the index
    # ("tracked?") or the filesystem ("regular file?") sees nothing to do, hands
    # over only the stragglers, and reports success: the commit would silently
    # lack those 396 files. "Committed" has to mean "in HEAD".
    (ds / "sub-01").mkdir()
    os.symlink(".git/annex/objects/aa/bb/KEY/KEY", ds / "sub-01" / "half.nii.gz")
    subprocess.run(["git", "add", "sub-01/half.nii.gz"], cwd=ds, check=True)  # staged, not committed

    proc, calls = run()

    assert proc.returncode == 0, proc.stderr
    assert "sub-01/half.nii.gz" in " ".join(calls).split()


def _root_entries(ds):
    out = subprocess.run(
        ["bash", "-c", f'source "{LIB}"; annex_root_entries "$1"', "_", str(ds)],
        capture_output=True,
        text=True,
    )
    return sorted(out.stdout.split())


def test_root_entries_are_regular_files_and_annexed_symlinks_only(ds):
    # 134's root really holds `fsaverage -> /usr/local/freesurfer/...`:
    # a symlink OUT of the dataset, not annexed content. It must never be
    # offered for unlocking or committing.
    (ds / "dataset_description.json").write_text("x")
    (ds / ".gitattributes").write_text("x")
    os.symlink(".git/annex/objects/ab/cd/SHA256E-s1--ff.txt/SHA256E-s1--ff.txt", ds / "group_report.txt")
    os.symlink("/usr/local/freesurfer/8.2.0/subjects/fsaverage", ds / "fsaverage")
    (ds / "sub-01").mkdir()

    assert _root_entries(ds) == ["dataset_description.json", "group_report.txt"]


def test_root_entries_include_files_of_nested_derivatives_datasets(ds):
    # derivatives/qsirecon-<spec>/ is a dataset of its own: its
    # dataset_description.json sits next to the subject dirs, one level down.
    nested = ds / "derivatives" / "qsirecon-X"
    (nested / "sub-01").mkdir(parents=True)
    (nested / "dataset_description.json").write_text("x")
    (nested / ".bidsignore").write_text("x")  # hidden regular file: stays out, like at the root
    (ds / "dataset_description.json").write_text("x")

    assert _root_entries(ds) == ["dataset_description.json", "derivatives/qsirecon-X/dataset_description.json"]


def test_root_entries_include_annexed_dotfile_symlinks_only(ds):
    # 2026-10-23: .bidsignore was an annexed (locked, read-only) symlink in
    # many output datasets; skipping every dotfile left it locked, so each
    # fMRIPrep/MRIQC task died with `PermissionError: /output/.bidsignore`
    # after ~1h of work. Annexed dotfiles must be unlocked like any root
    # file; plain git-tracked dotfiles and dot-directories must not.
    os.symlink(".git/annex/objects/GM/gX/MD5E-s104--ab/MD5E-s104--ab", ds / ".bidsignore")
    (ds / ".gitattributes").write_text("x")
    (ds / ".datalad").mkdir()
    os.symlink("/somewhere/else", ds / ".elsewhere")
    (ds / "dataset_description.json").write_text("x")

    assert _root_entries(ds) == [".bidsignore", "dataset_description.json"]


def test_entries_for_a_name_with_no_output_is_empty(ds):
    assert _entries(ds, "sub-99") == []


# ── what gets committed ─────────────────────────────────────────────────────


def test_commits_regular_files_of_each_listed_subject_one_call_each(run, ds):
    _touch(ds, "sub-01/a.txt", "sub-01/anat/b.txt", "sub-02/c.txt", "sub-03/never_listed.txt")

    proc, calls = run(subjects=("sub-01", "sub-02"))

    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 2
    assert calls[0].startswith("-m msg: sub-01 ")
    assert calls[1].startswith("-m msg: sub-02 ")
    assert "sub-01/a.txt" in calls[0] and "sub-01/anat/b.txt" in calls[0]
    assert "sub-02/c.txt" in calls[1]
    assert (ds / "sub-03/never_listed.txt").is_file() and not (ds / "sub-03/never_listed.txt").is_symlink()


def test_already_annexed_symlinks_are_left_alone(run, ds):
    (ds / "sub-01").mkdir()
    os.symlink(".git/annex/objects/aa/bb/KEY/KEY", ds / "sub-01/old.txt")
    _commit_all(ds)
    _touch(ds, "sub-01/new.txt")

    proc, calls = run()

    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 1
    assert "old.txt" not in calls[0] and "sub-01/new.txt" in calls[0]


def test_subject_with_only_annexed_files_makes_no_call(run, ds):
    (ds / "sub-01").mkdir()
    os.symlink(".git/annex/objects/aa/bb/KEY/KEY", ds / "sub-01/old.txt")
    _commit_all(ds)

    proc, calls = run()

    assert proc.returncode == 0
    assert calls == []


def test_subject_without_any_output_is_skipped_not_failed(run):
    proc, calls = run(subjects=("sub-404",))
    assert proc.returncode == 0
    assert calls == []
    assert "sub-404" in proc.stdout + proc.stderr


def test_a_subject_is_committed_in_chunks(run, ds):
    _touch(ds, *(f"sub-01/f{i}.txt" for i in range(5)))

    proc, calls = run("--chunk", "2")

    assert proc.returncode == 0, proc.stderr
    assert len(calls) == 3
    assert sum(c.count("sub-01/f") for c in calls) == 5


def test_root_files_and_extra_paths_are_committed_but_hidden_files_are_not(run, ds):
    _touch(ds, "sub-01/a.txt", "dataset_description.json", ".gitattributes",
           "results/vol.csv", ".slurm_logs/ds1/slurm-1_0.out")

    proc, calls = run("--root-files", "--extra", "results", "--extra", ".slurm_logs/ds1")

    assert proc.returncode == 0, proc.stderr
    joined = "\n".join(calls)
    assert "dataset_description.json" in joined
    assert "results/vol.csv" in joined
    assert ".slurm_logs/ds1/slurm-1_0.out" in joined
    assert ".gitattributes" not in joined


# ── the contract: done = nothing left unannexed ─────────────────────────────


def test_fails_loudly_when_files_remain_after_the_finish_tool_exits_zero(run, ds):
    _touch(ds, "sub-01/a.txt")

    proc, _ = run(env={"STUB_MODE": "noop"})

    assert proc.returncode != 0
    assert "sub-01/a.txt" in proc.stderr


def test_one_failing_subject_does_not_stop_the_others_but_fails_the_run(run, ds):
    _touch(ds, "sub-01/a.txt", "sub-02/b.txt")

    proc, calls = run(subjects=("sub-01", "sub-02"), env={"STUB_FAIL_ON": "sub-01/a.txt"})

    assert proc.returncode != 0
    assert len(calls) == 2, "sub-02 must still be attempted"
    assert (ds / "sub-02/b.txt").is_symlink()
    assert "sub-01" in proc.stderr


# ── safety ──────────────────────────────────────────────────────────────────


def test_refuses_on_a_bare_login_node(run, ds, tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "sbatch").write_text("#!/bin/sh\nexit 0\n")
    (fake_bin / "sbatch").chmod(0o755)
    _touch(ds, "sub-01/a.txt")

    proc, calls = run(env={"PATH": f"{fake_bin}:{os.environ['PATH']}"}, in_allocation=False)

    assert proc.returncode != 0
    assert "login node" in proc.stderr
    assert calls == []


def test_dry_run_touches_nothing_and_needs_no_allocation(run, ds, tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "sbatch").write_text("#!/bin/sh\nexit 0\n")
    (fake_bin / "sbatch").chmod(0o755)
    _touch(ds, "sub-01/a.txt")

    proc, calls = run("--dry-run", env={"PATH": f"{fake_bin}:{os.environ['PATH']}"}, in_allocation=False)

    assert proc.returncode == 0, proc.stderr
    assert calls == []
    assert not (ds / "sub-01/a.txt").is_symlink()
    assert "sub-01/a.txt" in proc.stdout


def test_requires_a_dataset_that_looks_like_a_repo(run, ds):
    shutil.rmtree(ds / ".git")
    proc, _ = run()
    assert proc.returncode != 0
    assert "Not a git" in proc.stderr


@pytest.mark.parametrize("flags, expected_rc", [((), 0), (("--flag-missing",), 3)])
def test_listed_subject_without_output_is_reported_only_when_asked(run, ds, flags, expected_rc):
    """Opt-in: finish jobs generated before this flag run under `set -e` and
    would stop their batch chain on a new exit code."""
    _touch(ds, "sub-01/a.txt")
    proc, calls = run(*flags, subjects=("sub-01", "sub-02"))
    assert proc.returncode == expected_rc, proc.stderr
    assert (ds / "sub-01" / "a.txt").is_symlink()  # the others are still committed
    assert "sub-02: no output found" in proc.stderr
