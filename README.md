# qorca

[![License: GPL v3](https://img.shields.io/badge/License-GPL%20v3-blue.svg)](LICENSE)
[![GitHub top language](https://img.shields.io/github/languages/top/Markus-G-S-Weiss/qorca.svg)]()

*Created by Markus G. S. Weiss on 2024-10-24.*
*Last updated: 2026-12-04*

A Python tool for submitting ORCA quantum chemistry calculations to Slurm or PBS (Torque), with the cluster's
settings in a config file.

## Features

- PAL detection and adjustment: `-p` sets PAL in the input, without it the input's own PAL is the job's
- `%maxcore` from `-m`, of which ORCA gets 75 %, and a check of ORCA's memory against the job's
- Flexible resource allocation (processes, CPUs per process, memory per CPU), checked against a node of the partition
- Settings per cluster and ORCA builds in a config file; Slurm or PBS (Torque), chosen per machine
- The run in a scratch directory: the input and its companion files go in, the results come back
- `<name>.out` with ORCA's output, `<name>.err` with the job's record: host, scratch, resources, build, program
  and its SHA-256, times, exit code, peak memory, files copied back
- A new run of an input replaces the files of the earlier one; with `--keep-attempts` the earlier run goes into
  `attempt-<name>-<date>/` first
- When the job is stopped at its time limit or cancelled, the output files are copied back first; the scratch
  directory is removed only after exit code 0
- A plain job script, written line by line
- Job arrays over a list of inputs, several inputs per task, throttling
- Dry-run capability; Python 3.6 or newer, no dependencies

## Installation

```bash
git clone https://github.com/Markus-G-S-Weiss/qorca.git
chmod +x qorca/qorca
```

### Configuration

The settings and their defaults are the tables at the top of the script. A config file sets them per machine, and
an ORCA build per `[build NAME]` section. `qorca.conf.example` describes every key:

```bash
cp qorca/qorca.conf.example qorca/qorca.conf                                      # for everyone using this copy
mkdir -p ~/.config/qorca && cp qorca/qorca.conf.example ~/.config/qorca/config    # or for yourself
```

```ini
[qorca]
version = 6.1.1

[host login*]
partition = batch
partitions = batch:64:256G
mem_per_cpu = 4000
walltime = 2-00:00:00
scratch = /scratch/$USER/qorca-$JOB_ID

[build 6.1.1]
orca = /path/to/orca_6_1_1/orca
modules = gcc/13.2.0 openmpi/5.0.3
label = ORCA 6.1.1

[build 5.0.4 login2*]
orca = /path/to/orca_5_0_4/orca
modules = gcc/9.5.0 openmpi/4.1.5
```

For each machine, set:
- **Scheduler**: `slurm` or `pbs`
- **Partition and limits**: the default partition (PBS: queue), wall time and memory per CPU; `partitions` lists
  `NAME:CORES` or `NAME:CORES:MEMORY` of a node, and a request above it is refused
- **Scratch**: where a job computes; `$USER` and `$JOB_ID` are the job's
- **Files**: `copy_in`, the files of the input's folder that go into the scratch directory with the input, and
  `copy_back`, the files that come back
- **Builds**: the ORCA program, the modules that bring its MPI, a label for the record, and any environment
  variables it needs, one `export NAME = VALUE` line each

A `[host PATTERN]` section applies on the machines whose name matches the glob: the host name, `$CLUSTER_NAME`, or
inside a Slurm job the cluster's name. `[build NAME PATTERN]` is a build, or what differs in it, on those machines,
so one file can serve several clusters.

A flag wins over `QORCA_<KEY>` in the environment, which wins over `~/.config/qorca/config`, which wins over
`qorca.conf` beside the script. `qorca --show-config` prints what a run would use.

### Setting up for a group

Clone the repository into the group's folder and write the group's `qorca.conf` beside the script. Git ignores that
file, so an update is `git pull` and leaves it alone. To keep the file under version control, hold it in a
repository of the group's own and link it beside the script.

## Usage

```
qorca [options] input_file [input_file ...]
qorca [options] --list FILE
```

Each input is its own job; `--list` runs the inputs of a file as one job array.

### Options

- `-p, --pal NUM`: Number of MPI processes: the PAL value, set in the ORCA input (default: the input's PAL, else 1)
- `--tasks NUM`: Number of tasks to allocate (default: matches PAL value)
- `-c, --cpus NUM`: CPUs per process (default: 1)
- `-M, --mem-per-cpu MEM`: Memory per CPU, in MB or e.g. `4G`
- `-m, --maxcore MEM`: Set `%maxcore` in the ORCA input: memory per core in GB, or e.g. `3000M`, of which 75 % is
  given to ORCA
- `-t, --time TIME`: Wall time in Slurm format: `30` (minutes), `12:00:00`, `2-00:00:00`
- `-q, --partition PART`: Partition, or PBS queue
- `-v, --version VER`: ORCA build from the config
- `-d, --dryrun`: Create the job script without submitting it
- `--save-scratch`: Preserve the scratch directory

**Many Inputs**
- `--list FILE`: Inputs, one per line, as one job array; writes `FILE.slurm` (or `.pbs`), `FILE.tasks` and
  `FILE-logs/`. The inputs of one array need the same PAL.
- `--batch NUM`: Inputs per array task, run one after another (default: 1)
- `--throttle NUM`: Array tasks running at once

**Less Common Options**
- `-n, --name NAME`: Custom job name
- `-o, --output FILE`: Custom output file
- `-e, --error FILE`: Custom file for the job's record
- `-s, --scratch DIR`: Custom scratch directory; each input gets `DIR/<name>`
- `-N, --node NODE`: Specific compute node
- `-x, --exclude NODES`: Exclude nodes (comma-separated, Slurm), added to the config's
- `-F, --force`: Proceed despite mismatches
- `-k, --save-script`: Keep the job script (also `--save-slurm`, `--save-pbs`)
- `-f, --save-all`: Copy all scratch files back
- `-a, --keep-attempts`: Keep an earlier run of the input, known by its output file: its output, its record and
  the files it copied back go into `attempt-<name>-<date>/` when the new run starts. Without it the new run
  replaces them.
- `--show-config`: Print the settings in force and the files read

### Memory and parallel settings

| Flag | Meaning | Scheduler | ORCA |
| --- | --- | --- | --- |
| `-p N` | MPI processes | tasks | PAL, written into the input |
| `-c N` | CPUs per process | CPUs per task | `OMP_NUM_THREADS` |
| `-M MEM` | memory per CPU the job holds | memory per CPU | |
| `-m MEM` | memory per core ORCA may use | | `%maxcore`, 75 % of it, written into the input |

A flag changes the input file in place and says so. Without `-p` and `-m` the input's own PAL and `%maxcore` are
read. ORCA's memory, `%maxcore` × PAL, must fit into the job's, tasks × CPUs per task × memory per CPU; above 75 % of
it qorca warns, as ORCA uses more than `%maxcore` at times.

### Examples

```bash
# Basic submission
qorca calculation.inp

# Specify 16 parallel processes with 2-day walltime
qorca calculation.inp --pal 16 -t 2-00:00:00

# 8 processes with 2 CPUs each (16 total CPUs)
qorca calculation.inp --pal 8 --cpus 2

# Custom memory allocation
qorca calculation.inp --pal 4 --mem-per-cpu 8000

# Test script generation without submitting
qorca calculation.inp --dryrun

# High-memory calculation with scratch preservation
qorca calculation.inp --maxcore 12 --mem-per-cpu 16000 --save-scratch

# One array over a list of inputs, 10 tasks at once
qorca --list inputs.txt -p 8 --throttle 10
```

**Note:** Total CPUs = Tasks × CPUs per Task

### Output

```
calculation.out         ORCA's output
calculation.err         the job's record and the scheduler's messages
calculation.gbw         and the other files copy_back names: *.xyz, *.pot, *.hess, *.out, *txt
attempt-calculation-<date>/   the earlier run of the input, with --keep-attempts
```

## Tests

```bash
python -m pytest -q tests
```

The tests run the written job scripts with bash against a stub ORCA, as Slurm and PBS run them.

## License

qorca is released under the GNU General Public License v3.0. See the [LICENSE](LICENSE) file for details.

## Authors

- **Markus G. S. Weiss**

  Primary developer and maintainer of qorca.

This project aims to simplify quantum chemistry workflow on HPC clusters and is continually improved with feedback from the computational chemistry community.

## Contact

For issues, suggestions, or contributions, please contact Markus G. S. Weiss or create issues or pull requests on the GitHub repository.
