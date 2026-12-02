# Isolated experiment launcher

Run Codex tasks using your ChatGPT subscription, in a fresh workspace with restricted file access. Supply a `task.md` and an `experiment.json`; the launcher checks isolation, monitors usage and saves outputs. Your normal Codex memory and settings stay unchanged.

Start with one agent below, or use the [LLM debate for scientific decision making example](examples/p5-fcc/README.md) for two advocates, an exchange and a judge.

**Requirements:** Apple Silicon macOS, Python 3.11+, macOS Command Line Tools and a compatible native Codex CLI signed in with ChatGPT. This is experimental tooling, tested with CLI 0.172.0. [Setup details](references/workflow.md#requirements).

Windows, Linux and Intel Macs are not supported by this launcher. See [platform support and enforcement](references/isolation.md#platform-and-enforcement).

## Quick start

### 1. Download the launcher

```bash
git clone https://github.com/nayara-focs/isolated-experiment.git
cd isolated-experiment
```

### 2. Create your task files

```bash
mkdir -p ~/Projects/experiment-specs/first-task
cp -n examples/single-task/task.md examples/single-task/experiment.json \
  ~/Projects/experiment-specs/first-task/
```

Open those two files in your editor:

| File | What to change |
| --- | --- |
| `task.md` | Write your question, instructions and output filenames. The sample saves `outputs/report.md`. |
| `experiment.json` | Set the name, destination, model, reasoning, web access and usage limits. List supporting files in `inputs`. |

Review the example model and budget before launching. Input paths are relative to `experiment.json`.

**`destination` is the parent folder; `name` is the new run folder.** With the template settings, the launcher creates `~/Projects/experiment-runs/first-task-001/`. Do not create that run folder yourself. Keep your task files separate from it.

### 3. Preview, prepare, then launch

The path ending in `experiment.json` points to the **settings file to read**, created in step 2. Preparation reads that file and creates a separate run folder using its `destination` and `name` values. With this template, that new folder is `~/Projects/experiment-runs/first-task-001/`.

```bash
# Preview only: creates nothing and makes no model calls.
python3 scripts/prepare.py --preview ~/Projects/experiment-specs/first-task/experiment.json

# Read the settings file; create the run at destination/name and check isolation.
# Still no model calls.
python3 scripts/prepare.py ~/Projects/experiment-specs/first-task/experiment.json

# Optional: repeat the local checks and display their evidence. No model calls.
python3 scripts/check.py ~/Projects/experiment-specs/first-task/experiment.json

# After preparation reports configured_not_started, start the task.
python3 scripts/run.py --run-live ~/Projects/experiment-specs/first-task/experiment.json
```
Only the last command uses your subscription allowance. Leave task files and settings unchanged after preparation. For another attempt, choose a fresh `name`; existing runs are preserved.

Preparation shows the isolation results and saves `audit/validation.md`. The optional check prints the settings and evidence paths too. It requires a fresh, unchanged single task; [check details and limits](references/monitoring.md#optional-visible-check).

### 4. Read the output

For this single agent example:

```text
~/Projects/experiment-runs/first-task-001/
├── workspace/
│   ├── inputs/                 Copied task and selected files
│   └── outputs/report.md       The requested report, if produced
├── audit/run_report.json       Completion status and recorded usage
└── control/                    Private runtime state
```

Check the run report for failures or partial work. The [three agent example](examples/p5-fcc/README.md) instead collects reports in `results/` and technical records in `run_details/`.

## How isolation works

- **Fresh context:** the launcher does not import your existing chats or session history. Personal memory and unrelated integrations are disabled for the experiment.
- **Restricted files:** local tools can access the workspace and necessary system files. Other projects, stored chats and participants' private workspaces are blocked. Only selected inputs and designated reports are copied in.
- **Optional web:** `web: true` allows public hosted search, including public repositories. It does not grant access to your local folders or personal connectors.

**Scope:** These checks verify the tested local access restrictions and exposed startup settings. They cannot inspect or certify hidden context supplied by the hosted service.

Token targets are **soft**, may be exceeded and do not measure subscription billing. [Isolation details](references/isolation.md) · [Usage monitoring](references/monitoring.md).

## Repository layout

```text
isolated-experiment/
├── README.md                   Start here
├── SKILL.md                    Instructions for an assistant using the launcher
├── scripts/                    Preparation, execution and monitoring code
├── examples/
│   ├── single-task/            Small task.md and experiment.json to copy
│   └── p5-fcc/                 Two advocates and a judge, with one launch
├── references/                 Detailed guides
└── tests/                      Offline checks with synthetic inputs
```

Experiment outputs and account state belong outside this source repository.

## Further guides

[Single task workflow](references/workflow.md) · [Three agent workflow](references/coordinator.md) · [Development and tests](AGENTS.md)
