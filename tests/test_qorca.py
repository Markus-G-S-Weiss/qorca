"""Tests for qorca: settings, PAL and %maxcore in the input, resources, the written job scripts, and those scripts run
by bash with a stub ORCA, as Slurm and PBS run them."""
import importlib.machinery
import importlib.util
import os
import pathlib
import re
import signal
import stat
import subprocess
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("qorca", os.path.join(HERE, "..", "qorca"))
spec = importlib.util.spec_from_loader("qorca", loader)
qorca = importlib.util.module_from_spec(spec)
loader.exec_module(qorca)

# an ORCA that refuses a call without its full path, lists what it finds in its folder and writes ORCA's files
STUB_ORCA = """#!/bin/bash
case "$0" in /*) ;; *) echo "ORCA has to be called with full pathname" >&2; exit 4;; esac
input=$1; base=${input%.*}
[ -f "$input" ] || { echo "input $input missing" >&2; exit 3; }
echo "stub ORCA on $input in $PWD, $OMP_NUM_THREADS thread(s), STUB_ENV=$STUB_ENV"
ls > listing.txt
grep -q FAIL "$input" && { echo "SCF NOT CONVERGED" >&2; exit 1; }
grep -q SLOW "$input" && { echo partial > "$base.gbw"; sleep 3; }
echo orbitals > "$base.gbw"
echo geometry > "${base}_opt.xyz"
echo properties > "${base}_property.txt"
echo density > "$base.densities"
echo temporary > "$base.tmp"
echo "****ORCA TERMINATED NORMALLY****"
"""
SCHEDULERS = ("slurm", "pbs")
NO_CONF = os.path.join(HERE, "no-conf-here")  # a script folder without a qorca.conf


class Base(type(pathlib.Path())):
    """The test folder, and the scheduler its config names."""

    scheduler = "slurm"


def write(path, text=""):
    os.makedirs(os.path.dirname(str(path)), exist_ok=True)
    with open(str(path), "w") as handle:
        handle.write(text)
    return str(path)


def executable(path, text):
    write(path, text)
    os.chmod(str(path), os.stat(str(path)).st_mode | stat.S_IEXEC)
    return str(path)


def read(path):
    with open(str(path)) as handle:
        return handle.read()


def submit(*argv):
    """qorca as from the command line, without a qorca.conf beside the script."""
    return qorca.main([str(arg) for arg in argv], script_dir=NO_CONF)


def flags(*argv):
    """The parsed command line of 'qorca [flags] x.inp'."""
    return qorca.parse_arguments(list(argv) + ["x.inp"])


def orca_input(base, name, text="! HF def2-SVP\n* xyz 0 1\nHe 0 0 0\n*\n"):
    return write(os.path.join(str(base), "run", name + ".inp"), text)


@pytest.fixture(params=SCHEDULERS)
def setup(request, tmp_path, monkeypatch):
    """An empty config home, a stub ORCA as build 'stub', scratch in the test folder; the scheduler is the
    parameter."""
    orca = executable(tmp_path / "bin" / "orca", STUB_ORCA)
    write(tmp_path / "config" / "qorca" / "config",
          "[qorca]\nversion = stub\nscheduler = %s\npartition = batch\npartitions = batch:8:40G\n"
          "mem_per_cpu = 4000\nscratch = %s/scratch/$JOB_ID\n"
          "[build stub]\norca = %s\nmodules = mpi/4.1\nexport STUB_ENV = set\nlabel = stub build 1\n"
          % (request.param, tmp_path, orca))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in list(os.environ):
        if key.startswith("QORCA_") or key in ("CLUSTER_NAME", "SLURM_CLUSTER_NAME"):
            monkeypatch.delenv(key)
    base = Base(str(tmp_path))
    base.scheduler = request.param
    return base


def job_id(scheduler):
    return "4242" if scheduler == "slurm" else "4242.server"


def scratch(base, name):
    return os.path.join(str(base), "scratch", job_id(base.scheduler), name)


def script(base, name, folder="run"):
    return os.path.join(str(base), folder, name + (".slurm" if base.scheduler == "slurm" else ".pbs"))


def start(script_path, scheduler, extra=None):
    """Start a written job script with bash as the scheduler would: Slurm writes its output to a new --output
    file, PBS sends it nowhere."""
    text = read(script_path)
    extra = dict(extra or {})
    if scheduler == "slurm":
        env = dict(os.environ, SLURM_JOB_ID="4242", **extra)
        log = re.search(r"^#SBATCH --output=(.*)$", text, re.M).group(1)
        log = log.replace("%x", "job").replace("%A", "4242").replace("%a", env.get("SLURM_ARRAY_TASK_ID", "0"))
        os.makedirs(os.path.dirname(log), exist_ok=True)
        out = open(log, "w")
    else:
        env = dict(os.environ, PBS_JOBID="4242.server", **extra)
        out = subprocess.DEVNULL
    return subprocess.Popen(["bash", script_path], stdout=out, stderr=subprocess.STDOUT, env=env,
                            cwd=os.path.dirname(script_path), start_new_session=True)


def run_job(script_path, scheduler, extra=None):
    return start(script_path, scheduler, extra).wait(timeout=60)


def stop_job(script_path, scheduler, wait_for):
    """Start a job script and, once wait_for exists, send TERM to every process of the job, as the scheduler does
    at the time limit."""
    job = start(script_path, scheduler)
    deadline = time.time() + 20
    while not os.path.exists(wait_for) and time.time() < deadline:
        time.sleep(0.05)
    time.sleep(0.2)
    os.killpg(job.pid, signal.SIGTERM)
    return job.wait(timeout=30)


def task(base, number):
    return {"SLURM_ARRAY_TASK_ID" if base.scheduler == "slurm" else "PBS_ARRAYID": str(number)}


# --- settings ---------------------------------------------------------------


def test_host_sections_and_builds_per_host(tmp_path):
    conf = write(tmp_path / "c" / "qorca.conf",
                 "[host alpha]\npartition = short\n[qorca]\npartition = long\n[host login*]\npartition = batch\n"
                 "[build 6.1.1]\norca = ~/orca\n[build 6.1.1 alpha]\nmodules = mpi/4\n"
                 "[build 5.0.4 login*]\norca = /o5\n")
    folder = str(tmp_path / "c")
    settings, builds, sources = qorca.load_settings(flags(), folder, environ={}, hostname="login1.example.org")
    assert settings["partition"] == "batch" and sources == [conf]
    assert builds == {"6.1.1": {"orca": "~/orca"}, "5.0.4": {"orca": "/o5"}}
    settings, builds, _ = qorca.load_settings(flags(), folder, environ={}, hostname="alpha")
    assert settings["partition"] == "short"  # a host section wins also when it stands before [qorca]
    assert builds == {"6.1.1": {"orca": "~/orca", "modules": "mpi/4"}}
    for variable in ("CLUSTER_NAME", "SLURM_CLUSTER_NAME"):
        settings, _, _ = qorca.load_settings(flags(), folder, environ={variable: "alpha"}, hostname="node07")
        assert settings["partition"] == "short", variable
    settings, _, _ = qorca.load_settings(flags(), folder, environ={}, hostname="node07")
    assert settings["partition"] == "long"
    build = qorca.handle_version_settings({"version": "6.1.1"}, builds)
    assert build.orca == os.path.expanduser("~/orca") and build.label == "6.1.1" and build.modules == ["mpi/4"]


def test_unknown_keys_sections_and_builds_are_refused(tmp_path):
    conf = write(tmp_path / "c" / "qorca.conf", "[qorca]\nqueue = batch\n")
    with pytest.raises(qorca.SubmissionError, match="unknown keys queue"):
        qorca.load_settings(flags(), str(tmp_path / "c"), environ={}, hostname="login1")
    write(conf, "[hosts login*]\npartition = batch\n")
    with pytest.raises(qorca.SubmissionError, match=r"\[hosts login\*\] is neither"):
        qorca.load_settings(flags(), str(tmp_path / "c"), environ={}, hostname="login1")
    with pytest.raises(qorca.SubmissionError, match="unknown key: exe"):
        qorca.handle_version_settings({"version": "x"}, {"x": {"exe": "/orca"}})
    with pytest.raises(qorca.SubmissionError, match="'export 2FAST' names no environment variable"):
        qorca.handle_version_settings({"version": "x"}, {"x": {"export 2FAST": "1"}})
    with pytest.raises(qorca.SubmissionError, match="Available versions: 6.1.1"):
        qorca.handle_version_settings({"version": "7"}, {"6.1.1": {}})
    assert qorca.handle_version_settings({"version": "default"}, {}).orca == "orca"
    write(conf, "[qorca]\npartition batch\n")
    with pytest.raises(qorca.SubmissionError, match="cannot read"):
        qorca.load_settings(flags(), str(tmp_path / "c"), environ={}, hostname="login1")


def test_flags_win_over_the_environment_and_files(setup, monkeypatch):
    monkeypatch.setenv("QORCA_CPUS", "2")
    monkeypatch.setenv("QORCA_EXCLUDE", "n01")
    settings, _, _ = qorca.load_settings(flags(), NO_CONF)
    assert settings["cpus"] == "2" and settings["partition"] == "batch" and settings["exclude"] == "n01"
    settings, _, _ = qorca.load_settings(flags("-c", "3", "-x", "n02"), NO_CONF)
    assert settings["cpus"] == "3" and settings["exclude"] == "n01,n02"


def test_environment_variables_of_a_build_are_exported_in_order(tmp_path):
    """A build's 'export NAME = VALUE' lines, and what a [build NAME PATTERN] section adds or changes on a host."""
    write(tmp_path / "c" / "qorca.conf",
          "[build 6.1.1]\norca = /sw/orca\nexport MPI_HOME = /sw/mpi\nexport PATH = $MPI_HOME/bin:$PATH\n"
          "[build 6.1.1 alpha*]\nexport LD_LIBRARY_PATH = \"/sw/gcc/lib64:$LD_LIBRARY_PATH\"\nexport MPI_HOME = /a/mpi\n")
    record = str(tmp_path / "t.err")
    job = qorca.Job(script=str(tmp_path / "t.slurm"), name="t", record=record, log=record, input=str(tmp_path / "t.inp"),
                    resources=qorca.Resources(processes=2, threads=1, mem_per_cpu=None), array=None)

    def exports(environ, hostname):
        settings, builds, _ = qorca.load_settings(flags(), str(tmp_path / "c"), environ=environ, hostname=hostname)
        build = qorca.handle_version_settings({"version": "6.1.1"}, builds)
        qorca.generate_job_script(job, flags(), settings, build, qorca.Slurm())
        return [line for line in read(job.script).splitlines() if line.startswith("export ")]

    assert exports({}, "login1") == ['export MPI_HOME="/sw/mpi"', 'export PATH="$MPI_HOME/bin:$PATH"',
                                     "export OMP_NUM_THREADS=1"]
    assert exports({"CLUSTER_NAME": "alpha"}, "node07")[:3] == [
        'export MPI_HOME="/a/mpi"', 'export PATH="$MPI_HOME/bin:$PATH"',
        'export LD_LIBRARY_PATH="/sw/gcc/lib64:$LD_LIBRARY_PATH"']


def test_the_example_config_holds_only_known_keys():
    settings, builds = qorca.read_config_file(os.path.join(HERE, "..", "qorca.conf.example"), ["login1"])
    assert settings and set(settings) <= set(qorca.DEFAULTS)
    assert builds
    for name in builds:
        qorca.handle_version_settings({"version": name}, builds)


def test_walltime_and_memory():
    """PBS takes HH:MM:SS; the wall time is given as Slurm reads it."""
    for text, walltime in (("30", "0:30:00"), ("30:15", "0:30:15"), ("48:00:00", "48:00:00"), ("1-12", "36:00:00"),
                           ("1-12:30", "36:30:00"), ("2-00:00:00", "48:00:00")):
        assert qorca.Pbs.walltime(text) == walltime, text
    assert qorca.to_mb("4000") == 4000 and qorca.to_mb("4G") == 4096 and qorca.to_mb("4", unit="G") == 4096
    for call, text in ((qorca.Pbs.walltime, "two days"), (qorca.to_mb, "lots")):
        with pytest.raises(qorca.SubmissionError):
            call(text)


# --- PAL and %maxcore in the input ------------------------------------------


def test_handle_pal():
    block = "! HF\n%pal\n   nprocs 4\nend\n"
    assert qorca.handle_pal({"parallel": ""}, block) == (4, block)  # without -p the input's own PAL counts
    assert qorca.handle_pal({"parallel": "16"}, block) == (16, "! HF\n%pal\n   nprocs 16\nend\n")
    one_line = "%PAL NProcs 8 nprocs_group 2 END\n! HF\n"
    assert qorca.handle_pal({"parallel": ""}, one_line) == (8, one_line)
    assert qorca.handle_pal({"parallel": "12"}, one_line) == (12, "%PAL NProcs 12 nprocs_group 2 END\n! HF\n")
    keyword = "  ! B3LYP def2-SVP PAL4 Opt\n* xyz 0 1\n"
    assert qorca.handle_pal({"parallel": ""}, keyword) == (4, keyword)
    assert qorca.handle_pal({"parallel": "8"}, keyword) == (8, "  ! B3LYP def2-SVP PAL8 Opt\n* xyz 0 1\n")
    both = "! HF PAL2\n%pal nprocs 2 end\n! Opt pal2\n"
    assert qorca.handle_pal({"parallel": "6"}, both) == (6, "! HF PAL6\n%pal nprocs 6 end\n! Opt pal6\n")
    none = "! HF\n* xyz 0 1\nHe 0 0 0\n*"
    assert qorca.handle_pal({"parallel": ""}, none) == (1, none)
    assert qorca.handle_pal({"parallel": "2"}, none) == (2, none + "\n%pal\n   nprocs 2\nend\n")
    with pytest.raises(qorca.SubmissionError):
        qorca.handle_pal({"parallel": "0"}, none)


def test_handle_maxcore():
    with_it = "! HF\n%MaxCore 2000\n"
    assert qorca.handle_maxcore(flags(), with_it) == (2000, with_it)  # without -m the input's own %maxcore counts
    assert qorca.handle_maxcore(flags("-m", "4"), with_it) == (3072, "! HF\n%MaxCore 3072\n")  # 75 % of 4 GB
    assert qorca.handle_maxcore(flags("-m", "3000M"), with_it) == (2250, "! HF\n%MaxCore 2250\n")
    without = "! HF\n"
    assert qorca.handle_maxcore(flags(), without) == (None, without)
    assert qorca.handle_maxcore(flags("-m", "4"), without) == (3072, "! HF\n\n%maxcore 3072\n")


def test_pal_and_maxcore_are_written_into_the_input(setup, capsys):
    path = orca_input(setup, "water", "! HF PAL2\n%maxcore 1000\n")
    assert submit("-d", "-p", "4", "-m", "4", path) == 0
    assert read(path) == "! HF PAL4\n%maxcore 3072\n"  # 75 % of 4 GB
    assert "Input file '%s' overwritten: PAL 4, %%maxcore 3072 MB." % path in capsys.readouterr().err
    assert "processes 4, CPUs per process 1" in read(script(setup, "water"))
    assert submit("-d", "--pal", "4", "-m", "3000M", path) == 0
    assert read(path) == "! HF PAL4\n%maxcore 2250\n"


def test_without_flags_the_input_rules_and_stays_as_it_is(setup, capsys):
    path = orca_input(setup, "water", "! HF\n%pal nprocs 8 end\n%maxcore 3000\n")
    assert submit("-d", path) == 0
    assert read(path) == "! HF\n%pal nprocs 8 end\n%maxcore 3000\n"
    assert "overwritten" not in capsys.readouterr().err
    text = read(script(setup, "water"))
    assert ("--ntasks=8" in text) if setup.scheduler == "slurm" else ("nodes=1:ppn=8" in text)
    bare = orca_input(setup, "bare")
    assert submit("-d", bare) == 0 and "processes 1, CPUs per process 1" in read(script(setup, "bare"))


def test_tasks_must_match_pal_unless_forced(setup, capsys):
    path = orca_input(setup, "water", "! HF PAL2\n")
    assert submit("-d", "-p", "4", "--tasks", "2", path) == 2
    assert "Number of tasks (2) does not match PAL value (4)." in capsys.readouterr().err
    assert read(path) == "! HF PAL2\n"  # a failed check leaves the input as it was
    assert submit("-d", "-p", "4", "--tasks", "2", "-F", path) == 0
    assert "processes 2," in read(script(setup, "water")) and read(path) == "! HF PAL4\n"


def test_orca_memory_is_checked_against_the_job(setup, capsys):
    path = orca_input(setup, "water", "! HF PAL4\n")
    assert submit("-d", "-m", "8", path) == 2  # 4 x 6144 MB of ORCA in a job of 4 x 4000 MB
    assert "Total ORCA memory (24576 MB) exceeds the job's memory (16000 MB)" in capsys.readouterr().err
    assert read(path) == "! HF PAL4\n"
    assert submit("-d", "-m", "8", "-M", "8G", path) == 0
    assert "Warning" not in capsys.readouterr().err  # exactly 75 %
    assert submit("-d", "-m", "5", path) == 0  # 4 x 3840 of 16000 MB
    assert "exceeds 75% of the job's memory" in capsys.readouterr().err
    own = orca_input(setup, "own", "! HF PAL4\n%maxcore 5000\n")
    assert submit("-d", own) == 2


def test_resources_against_a_node_of_the_partition(setup, capsys, monkeypatch):
    path = orca_input(setup, "water")
    assert submit("-d", "-p", "16", path) == 2
    assert "Partition batch has 8 cores per node, 16 asked." in capsys.readouterr().err
    assert submit("-d", "-p", "16", "-F", path) == 0
    assert submit("-d", "-p", "8", "-M", "6G", path) == 2
    assert "40960 MB per node" in capsys.readouterr().err
    assert submit("-d", "-p", "0", path) == 2
    monkeypatch.setenv("QORCA_PARTITIONS", "batch:many")
    assert submit("-d", path) == 2
    assert "is not NAME:CORES or NAME:CORES:MEMORY" in capsys.readouterr().err


# --- the written scripts ----------------------------------------------------


def test_slurm_lines(setup, monkeypatch):
    monkeypatch.setenv("QORCA_SCHEDULER", "slurm")
    monkeypatch.setenv("QORCA_EXCLUDE", "n01")
    path = orca_input(setup, "water")
    assert submit("-d", "-p", "4", "-c", "2", "-M", "2G", "-t", "1-12", "-x", "n02", "-N", "n03", "-n", "job",
                  "-e", "job.log", path) == 0
    run = os.path.dirname(path)
    text = read(os.path.join(run, "job.slurm"))
    for line in ("#SBATCH --job-name=job", "#SBATCH --output=%s/job.log" % run, "#SBATCH --error=%s/job.log" % run,
                 "#SBATCH --partition=batch", "#SBATCH --nodes=1", "#SBATCH --ntasks=4", "#SBATCH --cpus-per-task=2",
                 "#SBATCH --mem-per-cpu=2048", "#SBATCH --time=1-12", "#SBATCH --nodelist=n03",
                 "#SBATCH --exclude=n01,n02", "JOB_ID=$SLURM_JOB_ID", "module purge", "module load mpi/4.1",
                 'export STUB_ENV="set"', "export OMP_NUM_THREADS=2",
                 'for file in "$INPUT" *.xyz *.pot *.gbw *.hess; do',
                 "    for file in *.xyz *.pot *.gbw *.out *.hess *txt; do"):
        assert line in text, line
    assert subprocess.call(["bash", "-n", os.path.join(run, "job.slurm")]) == 0


def test_pbs_lines(setup, monkeypatch):
    monkeypatch.setenv("QORCA_SCHEDULER", "pbs")
    path = orca_input(setup, "water")
    assert submit("-d", "-p", "4", "-c", "2", "-M", "2G", "-t", "2-00:00:00", "-N", "n03", path) == 0
    run = os.path.dirname(path)
    text = read(os.path.join(run, "water.pbs"))
    for line in ("#PBS -N water", "#PBS -q batch", "#PBS -l nodes=n03:ppn=8", "#PBS -l pmem=4096mb",
                 "#PBS -l walltime=48:00:00", "#PBS -o /dev/null", "exec > %s/water.err 2>&1" % run,
                 "JOB_ID=$PBS_JOBID"):
        assert line in text, line
    assert subprocess.call(["bash", "-n", os.path.join(run, "water.pbs")]) == 0
    assert submit("-d", "-x", "n01", path) == 2  # PBS cannot exclude nodes


def test_the_job_script_is_plain(setup):
    """Line by line, with one function: the copy-back, which the time limit's trap needs as well. What a
    submission sets stands where it is used, not in variables apart from it."""
    path = orca_input(setup, "water")
    assert submit("-d", path) == 0
    text = read(script(setup, "water"))
    assert re.findall(r"^(\w+)\(\) \{", text, re.M) == ["copy_back"]
    assert "ORCA=$(command -v %s)" % (setup / "bin" / "orca") in text
    assert 'SCRATCH_DIR="%s/scratch/$JOB_ID/$NAME"' % setup in text


def test_flags_of_the_earlier_qorca_are_all_taken(setup):
    path = orca_input(setup, "water")
    assert submit(path, "--pal", "2", "--tasks", "2", "--cpus", "1", "--mem-per-cpu", "4000", "--maxcore", "2",
                  "--time", "1:00:00", "--partition", "batch", "--name", "old", "--output", "old.out", "--error",
                  "old.err", "--scratch", str(setup / "s"), "--dryrun", "--save-scratch", "--node", "n1", "--force",
                  "--version", "stub", "--save-all", "--save-slurm") == 0
    text = read(script(setup, "old"))
    assert "OUTPUT=old.out" in text and "    for file in *; do" in text
    assert "rmdir" not in text  # --save-scratch: no line that removes the scratch directory


# --- jobs run by bash -------------------------------------------------------


def test_job_runs_in_scratch_and_copies_back_what_copy_back_names(setup):
    path = orca_input(setup, "water")
    run = os.path.dirname(path)
    for name in ("water.xyz", "start.gbw", "notes.md"):
        write(os.path.join(run, name), "given\n")
    assert submit("-d", path) == 0
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    out, err = read(os.path.join(run, "water.out")), read(os.path.join(run, "water.err"))
    assert "stub ORCA on water.inp in %s, 1 thread(s), STUB_ENV=set" % scratch(setup, "water") in out
    assert "ORCA TERMINATED NORMALLY" in out
    assert read(os.path.join(run, "listing.txt")).split() == ["listing.txt", "start.gbw", "water.inp", "water.xyz"]
    scheduler = "Slurm" if setup.scheduler == "slurm" else "PBS"
    for text in ("=== qorca %s: %s job %s on " % (qorca.VERSION, scheduler, job_id(setup.scheduler)),
                 "Directory: %s\n" % run, "Scratch:   %s\n" % scratch(setup, "water"),
                 "Resources: partition batch, processes 1, CPUs per process 1, memory per CPU 4000 MB, "
                 "wall time default\n",
                 "Build:     stub (stub build 1)\n", "Program:   %s, sha256 " % (setup / "bin" / "orca"),
                 "exit code 0", "Copied back: water.gbw", "Copied back: water_opt.xyz",
                 "Copied back: water_property.txt"):
        assert text in err, text
    assert re.search(r"^Program:   \S+, sha256 [0-9a-f]{64}$", err, re.M)
    if os.access("/usr/bin/time", os.X_OK):
        assert re.search(r"Memory:    peak \d+ MB", err)
    assert "Copied back: water.xyz" not in err and "Copied back: start.gbw" not in err  # unchanged inputs
    files = set(os.listdir(run))
    assert {"water.gbw", "water_opt.xyz", "water_property.txt"} <= files
    assert not {"water.densities", "water.tmp"} & files  # copy_back does not name them
    assert not os.path.exists(os.path.dirname(scratch(setup, "water")))  # exit code 0: the job's scratch removed


def test_save_all_copies_back_every_file(setup):
    path = orca_input(setup, "water")
    assert submit("-d", "-f", path) == 0
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    assert {"water.densities", "water.tmp", "water.gbw"} <= set(os.listdir(os.path.dirname(path)))


def test_save_scratch_keeps_the_scratch_directory(setup):
    path = orca_input(setup, "water")
    assert submit("-d", "--save-scratch", path) == 0
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    assert os.path.isfile(os.path.join(scratch(setup, "water"), "water.densities"))


def test_failure_keeps_the_scratch_and_still_copies_back(setup):
    path = orca_input(setup, "bad", "! HF\n# FAIL\n")
    assert submit("-d", path) == 0
    assert run_job(script(setup, "bad"), setup.scheduler) == 1
    err = read(os.path.join(os.path.dirname(path), "bad.err"))
    for text in ("SCF NOT CONVERGED", "exit code 1", "Copied back: listing.txt", "Scratch directory kept:"):
        assert text in err, text
    assert os.path.isfile(os.path.join(scratch(setup, "bad"), "bad.inp"))


def test_a_rerun_replaces_the_earlier_run(setup):
    """Without --keep-attempts nothing is moved: the new run writes over the output, the record and the files."""
    path = orca_input(setup, "water")
    run = os.path.dirname(path)
    assert submit("-d", path) == 0
    assert "attempt" not in read(script(setup, "water")) and "RECORD" not in read(script(setup, "water"))
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    write(os.path.join(run, "water.gbw"), "orbitals of the first run, edited\n")
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    assert not [name for name in os.listdir(run) if name.startswith("attempt-")]
    assert read(os.path.join(run, "water.gbw")) == "orbitals\n"
    assert read(os.path.join(run, "water.err")).count("=== qorca") == 1


def test_keep_attempts_moves_the_earlier_run_into_a_folder_of_its_own(setup):
    """The earlier run is known by its output file; what goes are its output, its record and the files that record
    lists as copied back, after the new run has taken its copies of those it reads."""
    path = orca_input(setup, "water")
    run = os.path.dirname(path)
    for name in ("geom.xyz", "water_freq.inp"):  # a start file and a neighbour: not files of the earlier run
        write(os.path.join(run, name), "given\n")
    assert submit("-d", "-a", path) == 0
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    assert not [name for name in os.listdir(run) if name.startswith("attempt-")]  # a first run: nothing to keep
    assert not os.path.exists(os.path.join(run, "water.err.new"))
    first = read(os.path.join(run, "water.err"))
    write(os.path.join(run, "water.gbw"), "orbitals of the first run, edited\n")
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    aside = [os.path.join(run, name) for name in os.listdir(run) if name.startswith("attempt-water-")]
    assert len(aside) == 1
    assert sorted(os.listdir(aside[0])) == ["listing.txt", "water.err", "water.gbw", "water.out", "water_opt.xyz",
                                            "water_property.txt"]
    assert read(os.path.join(aside[0], "water.err")) == first
    assert read(os.path.join(aside[0], "water.gbw")) == "orbitals of the first run, edited\n"
    assert read(os.path.join(run, "water.err")).count("=== qorca") == 1  # a record of this run alone
    assert "water.gbw" in read(os.path.join(run, "listing.txt")).split()  # the rerun had the earlier orbitals
    assert read(os.path.join(run, "water.gbw")) == "orbitals\n"
    assert {"geom.xyz", "water_freq.inp", "water.inp", "water.out", "water_opt.xyz"} <= set(os.listdir(run))
    os.rename(os.path.join(run, "water.out"), os.path.join(run, "elsewhere.out"))
    assert run_job(script(setup, "water"), setup.scheduler) == 0  # no output file: no earlier run to keep
    assert len([name for name in os.listdir(run) if name.startswith("attempt-")]) == 1


def test_keep_attempts_in_an_array_keeps_each_input_apart(setup):
    paths = [orca_input(setup, name) for name in ("a", "b")]
    run = os.path.dirname(paths[0])
    listing = write(os.path.join(run, "inputs.txt"), "a.inp\nb.inp\n")
    assert submit("-d", "-a", "--list", listing, "--batch", "2") == 0
    for _ in range(2):
        assert run_job(script(setup, "inputs"), setup.scheduler, task(setup, 0)) == 0
    aside = sorted(name for name in os.listdir(run) if name.startswith("attempt-"))
    assert len(aside) == 2 and aside[0].startswith("attempt-a-") and aside[1].startswith("attempt-b-")
    assert {"a.out", "a.err", "a.gbw"} <= set(os.listdir(os.path.join(run, aside[0])))
    assert read(os.path.join(run, "a.err")).count("=== qorca") == 1 and not os.path.exists(os.path.join(run, "a.err.new"))


def test_a_job_stopped_at_its_time_limit_copies_back_and_keeps_the_scratch(setup):
    path = orca_input(setup, "slow", "! HF\n# SLOW\n")
    assert submit("-d", path) == 0
    code = stop_job(script(setup, "slow"), setup.scheduler, os.path.join(scratch(setup, "slow"), "slow.gbw"))
    assert code == 143
    err = read(os.path.join(os.path.dirname(path), "slow.err"))
    assert re.search(r"^Stopped:   .*, scratch directory kept$", err, re.M) and "Copied back: slow.gbw" in err
    assert read(os.path.join(os.path.dirname(path), "slow.gbw")) == "partial\n"
    assert os.path.isdir(scratch(setup, "slow"))


def test_a_scratch_directory_that_is_there_already_is_not_used(setup):
    kept = write(os.path.join(scratch(setup, "water"), "mine.txt"), "not the job's\n")
    path = orca_input(setup, "water")
    assert submit("-d", path) == 0
    assert run_job(script(setup, "water"), setup.scheduler) == 1
    err = read(os.path.join(os.path.dirname(path), "water.err"))
    assert "Error: Failed to create scratch directory %s\n" % scratch(setup, "water") in err
    assert read(kept) == "not the job's\n" and os.listdir(scratch(setup, "water")) == ["mine.txt"]
    assert not os.path.exists(os.path.join(os.path.dirname(path), "water.out"))


def test_without_gnu_time_the_job_still_runs(setup, monkeypatch):
    monkeypatch.setenv("QORCA_TIME_COMMAND", "/nonexistent/time")
    path = orca_input(setup, "water")
    assert submit("-d", path) == 0
    assert run_job(script(setup, "water"), setup.scheduler) == 0
    assert "Memory:" not in read(os.path.join(os.path.dirname(path), "water.err"))


def test_an_orca_that_is_not_there_is_named(setup, monkeypatch):
    write(setup / "config" / "qorca" / "config", "[build gone]\norca = /nonexistent/orca\n")
    monkeypatch.setenv("QORCA_SCHEDULER", setup.scheduler)
    monkeypatch.setenv("QORCA_SCRATCH", str(setup / "scratch" / "$JOB_ID"))
    path = orca_input(setup, "water")
    assert submit("-d", "-v", "gone", path) == 0
    assert run_job(script(setup, "water"), setup.scheduler) == 1
    assert "Error: ORCA not found: /nonexistent/orca" in read(os.path.join(os.path.dirname(path), "water.err"))
    assert not os.path.exists(scratch(setup, "water"))  # stopped before anything was made


def test_array_task_runs_its_batch_of_inputs(setup):
    paths = [orca_input(setup, name, "! HF PAL2\n") for name in ("a", "b", "c")]
    run = os.path.dirname(paths[0])
    listing = write(os.path.join(run, "inputs.txt"), "a.inp\nb.inp  # the second\n\nc.inp\n")
    assert submit("-d", "--list", listing, "--batch", "2", "--throttle", "1") == 0
    text = read(script(setup, "inputs"))
    assert ("#SBATCH --array=0-1%1" in text) if setup.scheduler == "slurm" else ("#PBS -t 0-1%1" in text)
    assert read(os.path.join(run, "inputs.tasks")) == "".join(path + "\n" for path in paths)
    assert subprocess.call(["bash", "-n", script(setup, "inputs")]) == 0
    assert run_job(script(setup, "inputs"), setup.scheduler, task(setup, 1)) == 0
    assert os.path.isfile(os.path.join(run, "c.gbw")) and not os.path.exists(os.path.join(run, "a.gbw"))
    assert "=== qorca" in read(os.path.join(run, "c.err")) and "Copied back: c.gbw" in read(os.path.join(run, "c.err"))
    logs = os.listdir(os.path.join(run, "inputs-logs"))
    assert len(logs) == 1 and "c: exit code 0" in read(os.path.join(run, "inputs-logs", logs[0]))


def test_array_failure_does_not_stop_the_batch_and_the_array_needs_one_pal(setup, capsys):
    orca_input(setup, "a", "! HF PAL2\n# FAIL\n")
    orca_input(setup, "b", "! HF PAL2\n")
    run = os.path.join(str(setup), "run")
    listing = write(os.path.join(run, "inputs.txt"), "a.inp\nb.inp\n")
    assert submit("-d", "--list", listing, "--batch", "2") == 0
    assert run_job(script(setup, "inputs"), setup.scheduler, task(setup, 0)) == 1
    logs = os.listdir(os.path.join(run, "inputs-logs"))
    log = read(os.path.join(run, "inputs-logs", logs[0]))
    assert "a: exit code 1" in log and "b: exit code 0" in log and os.path.isfile(os.path.join(run, "b.gbw"))
    orca_input(setup, "b", "! HF PAL4\n")
    assert submit("-d", "--list", listing) == 2
    assert "need the same tasks x CPUs per task; found 2 x 1, 4 x 1" in capsys.readouterr().err
    assert submit("-d", "--list", listing, "-p", "4") == 0


def test_array_split_at_array_max(setup, monkeypatch):
    monkeypatch.setenv("QORCA_ARRAY_MAX", "2")
    names = ["c%d" % number for number in range(5)]
    for name in names:
        orca_input(setup, name)
    listing = write(os.path.join(str(setup), "run", "list.txt"), "".join(name + ".inp\n" for name in names))
    assert submit("-d", "--list", listing, "--batch", "2") == 0
    suffix = ".slurm" if setup.scheduler == "slurm" else ".pbs"
    written = sorted(name for name in os.listdir(os.path.join(str(setup), "run")) if name.endswith(suffix))
    assert written == ["list-p1" + suffix, "list-p2" + suffix]
    second = read(os.path.join(str(setup), "run", "list-p2" + suffix))
    assert " + 2) * 2 + 1))" in second and ("--array=0-0" in second or "-t 0-0" in second)  # offset 2, batch 2
    assert run_job(os.path.join(str(setup), "run", "list-p2" + suffix), setup.scheduler, task(setup, 0)) == 0
    assert os.path.isfile(os.path.join(str(setup), "run", "c4.gbw"))  # the fifth input: task 2 of the list


# --- submitting -------------------------------------------------------------


def test_submit_removes_the_script_unless_kept(setup, monkeypatch, capsys):
    if setup.scheduler == "slurm":
        monkeypatch.setenv("QORCA_SBATCH", executable(setup / "sbatch", "#!/bin/bash\necho Submitted batch job 777\n"))
    else:
        monkeypatch.setenv("QORCA_QSUB", executable(setup / "qsub", "#!/bin/bash\necho 777.server\n"))
    path = orca_input(setup, "water")
    assert submit(path) == 0 and not os.path.exists(script(setup, "water"))
    assert "Submitted job 777" in capsys.readouterr().out
    assert submit("-k", path) == 0 and os.path.exists(script(setup, "water"))
    assert submit("--save-slurm", path) == 0 and submit("--save-pbs", path) == 0


def test_errors_exit_2(setup, capsys, monkeypatch):
    assert submit("-d", str(setup / "nothing.inp")) == 2
    assert "does not exist" in capsys.readouterr().err
    path = orca_input(setup, "water")
    assert submit("-d", "-v", "missing", path) == 2
    assert "ORCA version 'missing' is not a [build missing]" in capsys.readouterr().err
    monkeypatch.setenv("QORCA_SBATCH", "/nonexistent/sbatch")
    monkeypatch.setenv("QORCA_QSUB", "/nonexistent/qsub")
    assert submit(path) == 2
    assert "not found" in capsys.readouterr().err
    monkeypatch.setenv("QORCA_SCHEDULER", "lsf")
    assert submit("-d", path) == 2


def test_flags_that_do_not_fit_the_inputs_are_refused(setup, capsys):
    path, other = orca_input(setup, "water"), orca_input(setup, "other")
    listing = write(setup / "run" / "l.txt", "water.inp\n")
    for argv in (["-d"], ["-d", "--list", listing, path], ["-d", "-o", "x.out", path, other],
                 ["-d", "-n", "both", path, other]):
        with pytest.raises(SystemExit) as stop:
            submit(*argv)
        assert stop.value.code == 2, argv
    assert "--name names one job" in capsys.readouterr().err


def test_show_config_prints_the_settings_in_force(setup, capsys):
    assert submit("--show-config", "-p", "6") == 0
    out = capsys.readouterr().out
    assert re.search(r"^parallel +6$", out, re.M) and "[build stub]" in out and "config files: " in out
