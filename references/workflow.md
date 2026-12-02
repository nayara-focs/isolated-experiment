# Single task workflow

Run one agent using `task.md` and `experiment.json`. For download and copy commands,
start with the [README quick start](../README.md#quick-start).

## Requirements

Apple Silicon macOS, Python 3.11+, macOS Command Line Tools and a compatible native
Codex CLI. CLI 0.172.0 has been tested; other versions must pass compatibility checks.
No Python packages need installing.

Sign in to Codex with ChatGPT first. The launcher requires the file based login
at `~/.codex/auth.json`; keychain only authentication and executable wrappers are
unsupported. Keep credentials out of task files and source commits.

## 1. Edit your task and settings

Copy the [single task example](../examples/single-task/) into your own folder.
Describe the work and output filenames in `task.md`; edit `experiment.json`:

| Setting | Meaning |
| --- | --- |
| `schema_version` | Keep `1` for a single task. |
| `destination`, `name` | Parent directory and new run folder name. |
| `task`, `inputs` | Task file and supporting file paths; `inputs` may be empty. |
| `model`, `reasoning` | Exact model and reasoning selection. |
| `web` | Allow public hosted search with `true`. |
| `token_target`, `max_seconds` | Soft recorded token target and elapsed time limit. |
| `codex_bin` | Optional path to the native Codex executable. |

Paths resolve beside the settings file; `~` means your home folder.
Keep these source files outside `destination/name`, which the launcher creates.
Choose a fresh name for every attempt.

## 2. Preview and prepare

Run from the downloaded repository. **`/path/to/experiment.json` is the settings
file to read**, not the run folder to create.

```bash
# Inspect settings; create nothing.
python3 scripts/prepare.py --preview /path/to/experiment.json

# Create destination/name, check isolation and save settings.
python3 scripts/prepare.py /path/to/experiment.json
```

Neither command starts a model. Successful preparation prints
`configured_not_started`. Keep task, inputs and settings unchanged afterward.

To repeat the checks before launch, optionally run
`python3 scripts/check.py /path/to/experiment.json`.
It prints observed isolation results and settings paths, with no model calls.
See [check details](monitoring.md#optional-visible-check).

## 3. Launch

```bash
python3 scripts/run.py --run-live /path/to/experiment.json
```

This uses your subscription. Startup checks the exact model and configuration;
there is no API fallback or model substitution. A failed attempt is preserved,
not automatically restarted. Inspect its report before preparing another name.

## 4. Inspect the run

Inside `destination/name/`:

| Path | Contents |
| --- | --- |
| `workspace/outputs/` | Deliverables and partial drafts. |
| `audit/final_response.md` | Final reply, when received. |
| `audit/run_report.json` | Status, usage, limitations and failure reason. |
| `workspace/usage_status.json` | Remaining recorded tokens and time visible to the agent. |

Token limits are soft; interruption can leave uncertain usage. Check the work
itself, since successful execution does not establish scientific correctness.

[Isolation](isolation.md) · [Monitoring](monitoring.md) · [Three agent workflow](coordinator.md)
