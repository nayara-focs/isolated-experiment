---
name: isolated-experiment
description: Prepare, validate and explicitly launch an isolated Codex task from reusable settings using subscription authentication and recorded usage monitoring.
---

# Isolated experiment setup

Status: experimental. Validation is limited to tested configurations and behavior.

## Purpose

Help a coordinating agent prepare and validate a fresh Codex
experiment setup at a location chosen by the user. Use the user's
existing ChatGPT subscription, without falling back to API billing.
Use only explicitly approved instructions and supporting files as
experiment materials, with public web research enabled only when
selected for that experiment.

Configure and test restrictions that prevent the experimental
participant from inheriting personal chats, memories or instructions,
or accessing unrelated private files, personal connected services
and other experiment workspaces. Keep private configuration,
authentication and session records inaccessible to participant tools.
Leave the user's normal Codex configuration and memories unchanged.

Provide the prepared workspace, a launch command and a record of
the settings and isolation checks. Keep preparation separate from
starting the research. Prevent research launch if required isolation
checks fail, and report the failure to the user.

## Inputs

Before preparing an experiment setup, obtain:

1. Experiment name.
   A short name used to identify the experiment and its folder.

2. Destination.
   The parent folder where the new experiment folder should be
   created. Do not overwrite an existing experiment folder.

3. Approved task brief.
   A Markdown file, or text explicitly approved by the user,
   describing what to investigate or run, the expected deliverable,
   and any relevant constraints. Save the approved brief as
   workspace/inputs/task.md.

4. Supporting files, if any.
   An explicit list of files the participant may use.
   If none are supplied, include only the task brief.

5. Public web access.
   An explicit yes or no choice. Enabling public research does
   not authorise personal connectors, authenticated browser access
   or unrestricted networking through terminal commands.

Ask for missing required information rather than guessing.
Check the destination and supporting file paths before copying.

Copy only the approved experiment materials. Do not automatically
include the coordinating conversation, personal memories, existing
project instructions or previous experiment records.
Authentication secrets are not experiment inputs.

## Outputs

For a coordinated schema 2 experiment, keep one visible experiment folder with
`results/` for verified deliverables and `run_details/` for coordinator records,
private state and isolated participant workspaces. Publish only verified frozen
outputs into `results/`; partial drafts remain in the relevant private workspace.
The two folder names organize the human view. They do not widen participant access.
See [Run a coordinated experiment](references/coordinator.md) for exact paths,
failure handling and preservation of existing records.

The independent schema 1 setup retains the direct layout below. These same
workspace, control and audit components are nested separately for each participant
inside a schema 2 experiment. Produce the setup artifacts without starting research:

1. Participant workspace.
   workspace/inputs/ contains the approved brief and supporting
   files. workspace/outputs/ is reserved for later research outputs.

2. Private control directory.
   control/ holds the experiment configuration and private session
   state, outside participant tool access.

3. Setup record.
   audit/setup.json records the selected settings, Codex CLI version
   and approved input files, including file hashes for detecting
   changes. Do not include authentication secrets.

4. Validation report.
   audit/validation.md records each isolation check as passed,
   failed or not run, with supporting evidence and limitations.
   Never describe an unperformed check as passed.

5. User instructions.
   START_HERE.md identifies the important folders, states whether
   the setup is ready, and provides the launch command and any
   remaining steps.

Keep control/, audit/ and the root START_HERE.md outside participant
access. They are coordination records, not experiment inputs.

The launch command must refuse to start research if required checks
have failed, have not been performed, or are no longer valid after
configuration changes.

## Validation requirements

Test using the participant's actual permissions, not the
coordinator's broader access. Use harmless test files rather than
reading real chats or credentials. Keep validation prompts and
test history separate from the research session.

Before marking a setup ready, verify:

1. Authentication and runtime.
   The setup uses subscription authentication without API fallback.
   Record the Codex version and confirm it is supported.

2. Fresh context and restricted tools.
   Inspect the effective startup context and available tools.
   Confirm that private history, personal memories and unrelated
   user or project instructions are not imported. Confirm that
   personal retrieval tools and permission expansion are unavailable.
   Required platform instructions may still apply.

3. Permitted operations.
   The participant can read approved inputs and write outputs.

4. Blocked operations.
   The participant cannot read or modify private control records,
   audit records, unrelated private files or other experiment
   workspaces. Include attempts through symbolic links.
   Document necessary system runtime access separately.

5. Network access.
   Public web access matches the user's choice.
   Personal connectors, authenticated browser access and networking
   through terminal commands remain unavailable.

6. Normal setup preservation.
   Preparing the experiment does not alter the user's normal
   Codex configuration or stored memories.

Record expected and observed results with supporting evidence.
A missing file, unavailable inspection or unperformed test must
not count as a successful check.

Required checks that fail or remain unverified block readiness.
Changes to the relevant configuration, tools, runtime or inputs
require the affected checks to be repeated.

Describe the tested boundaries and remaining limitations.
Do not claim protection against every possible software flaw.

## Launch settings

Before any model call, obtain and record:

1. The exact model identifier.
2. The reasoning setting, if supported by that model.
3. A recorded token usage target for the session.
4. A maximum elapsed time.
5. A separate usage allowance for model based validation, if needed.

Verify that the selected model and settings are supported.
Do not silently substitute another model or reasoning setting.

Count recorded usage as:
input tokens minus cached input tokens plus output tokens.
Record cached input separately. Do not count reasoning tokens
again when they are already included in output tokens.

This metric is an operational allowance, not a verified measure
of subscription billing or computational effort.

Token targets are soft stopping points. Usage reported after a
response can already exceed the target. At a limit, stop further
work, request interruption and preserve available outputs and
usage records. Mark uncertain or unreconciled usage explicitly.

Do not launch under a promised usage limit if the required
monitoring is unavailable. Do not automatically increase limits,
restart an interrupted run or switch authentication methods.

## Current implementation

Setup creation, offline isolation checks, recorded usage monitoring, a general
single task runner and a coordinator for two advocates and a judge are implemented.
Development validation exercised a two reply subscription smoke test and a
complete coordinated workflow with continued advocate sessions, a separate judge,
controlled handoffs and reconciled usage. Private execution records are not
included in this source package. These observations do not establish every
runtime path, scientific correctness, future completion within a target,
billing totals or full hosted isolation. Each new setup requires its own checks.

For the full debate protocol, use one schema 2 experiment.json with
scripts/experiment.py. Preview accepts unset choices and starts nothing. After all
choices are supplied, --run-live prepares, validates and runs the entire protocol.
Each explicit launch makes one experiment attempt. A participant failure stops
progression and requests cancellation of its active peer. The coordinator does
not automatically retry, launch another attempt or resume the failed folder.
Retries internal to the CLI or provider are not separately certified.
The same two advocate sessions continue through research, objection and response;
a separate judge receives their frozen deliverables. Role budgets stay cumulative,
stage targets are suballowances, and only designated files cross private workspaces.
Read [Run a coordinated experiment](references/coordinator.md) before using this path.
New coordinated runs use `DESTINATION/NAME/results/` and
`DESTINATION/NAME/run_details/`. Existing historical records may contain old
absolute paths; an authorised relocation preserves their bytes and supplies a
relocation map. Moved historical sessions must not be resumed.
The consolidated example is examples/p5-fcc/experiment.json. Review its illustrative
model and budget settings before use; they are not defaults for another task.
The coordinator reference describes validation scope and limitations.

The coordinator's `early_finalization_v2` wrapper gives both advocates the same
early writing checkpoint and bounds research calls, while keeping approved task
files and selected budgets unchanged. It is an operational protocol revision,
not an enforced guarantee that the model will finish within its allowance.
Read the coordinator reference for the exact rule and comparison limitations.
This wrapper does not apply to the independent single task runner.

For a single independent task, collect the approved task and settings once in a
schema 1 experiment.json file beside task.md. Use scripts/prepare.py to create, validate
and configure the setup together. Do not require users to repeat the underlying
commands individually unless they are inspecting or diagnosing those steps.
Read [Prepare from reusable settings](references/workflow.md) for the schema example,
path rules and commands. The smoke example does not select budgets for new tasks.
Preparation never starts inference. A successful setup is configured_not_started
and prints the separate launch command. scripts/run.py reads the same unchanged
experiment.json, verifies its approved copies and settings, and previews by default.
Only --run-live starts that approved single task. The single task runner creates
one fresh session and one task turn, which may contain multiple tool calls and
model responses. It does not coordinate participants or resume interrupted sessions.
The older independent P5/FCC role files remain in examples/p5-fcc/ for inspection;
use its top level schema 2 settings file for the full coordinated protocol.

Preparation displays local isolation evidence. For a fresh unchanged independent
setup, scripts/check.py accepts the original experiment.json and repeats those
checks without model calls. Do not run it on coordinator participants or reuse it
to approve changed settings. See the [optional visible check](references/monitoring.md#optional-visible-check)
for report paths and limits; hosted behavior must remain labelled untested.

From this skill's source folder, preview a proposed location:

```bash
python3 scripts/lab.py --root ~/Projects/experiments preview practice
```

`--root` is the destination parent. The experiment will live at
`~/Projects/experiments/practice/`. Names are examples, not required folders.
Preview creates nothing and reads no task contents or login credentials. Without
an explicit web choice it displays paths and pending settings, not a complete
configuration. Add `--web yes` or `--web no` before preview to see that policy.

Create the setup only after the task and supporting files have been approved:

```bash
python3 scripts/lab.py --root ~/Projects/experiments \
  --task /path/to/approved-task.md \
  --input /path/to/approved-source.pdf \
  --web no create practice
```

Both `--task` and `--web` are required for creation. Omit `--input` if there are
no supporting files, or repeat it for each approved file. Supplying these file
arguments declares which materials are approved; the script cannot infer consent
or judge the research brief. It never scans a source folder or includes the
coordinating chat.
The task must be nonempty UTF-8 Markdown and is copied byte for byte as task.md.
Supporting files retain their basenames. Duplicate names, reserved task.md,
directories, leaf symlinks and known credential files are rejected. Parent aliases
are resolved and recorded. Filename checks do not prove arbitrary content has no
secrets; the coordinator must approve the actual materials.

The independent schema 1 layout used by `lab.py` and `prepare.py` is:

```text
DESTINATION/NAME/
  workspace/inputs/task.md
  workspace/inputs/<approved supporting files>
  workspace/outputs/
  workspace/tmp/
  control/config.toml
  control/auth.json
  control/sqlite/
  audit/setup.json
  audit/validation.md
  START_HERE.md
```

Create checks capabilities first, then reads only the normal subscription login
file and optional configuration hash. Credentials go exclusively in control/.
The setup record contains settings, actual input hashes, source and destination
paths, executable identity and compatibility evidence. It contains no credential
values. Outputs starts empty. Reports distinguish passed preparation checks from
full isolation, authentication, hosted web and monitoring checks that have not run.

Files are assembled privately and published using macOS exclusive rename, which
refuses even an empty existing experiment folder. A failed write removes the
staging folder. No existing experiment is overwritten. The requested destination
parent may be created during this process. Existing directory permissions remain
unchanged; newly created experiment and control directories are private.

The saved configuration uses the final folder paths and the explicit web choice.
Public web research does not enable shell networking, personal connectors or
authenticated browser tools. Control, audit and root START_HERE are explicitly
outside participant file access. Preparation does not change normal Codex settings.

For an independent compatibility check without creating the experiment:

```bash
python3 scripts/lab.py --root ~/Projects/experiments --web no check practice
```

Check uses temporary dummy files, an empty home and private CLI state, with no
credentials or API keys. It runs local CLI inspection and native permission tests,
with no research prompt or model request. It checks the requested web policy;
omitting --web for this diagnostic selects disabled web, not an experiment choice.
Missing controls or an enclosing sandbox that prevents the probes are reported as
failures. A missing file or failed probe cannot count as a successful denial.

All options, including optional `--codex-bin /path/to/codex`, go before the action
and run name. A new setup uses that explicit native macOS executable or the first
Codex on PATH. Shell and JavaScript wrappers cannot establish binary identity.
Existing setups use their saved executable and reject changed bytes or conflicting
selection. No exact version is required; versions are recorded and capabilities
are tested. Do not silently downgrade, upgrade or weaken controls to pass.
Installation details should be detected or configurable, with actionable errors.

Compatibility evidence is bound to executable, policy, checker and launcher
hashes. Its temporary native shell tests include inputs, outputs, control, audit,
root START_HERE, unrelated files and local networking. They do not certify the
full actual research setup or all model tools. Changes require affected checks to
be repeated.

Created setups have status `prepared_not_validated` and
`research_launch_allowed: false`. The root guide contains a reserved launch
command and explains why it is blocked. Neither compatibility success nor manually
changing a ready flag enables the raw `lab.py launch` or `exec` commands. The reviewed
`run.py` controller is the separate monitored path after preparation and configuration.

Validate an existing fresh setup without a model call:

```bash
python3 scripts/lab.py --root ~/Projects/experiments validate practice
python3 scripts/lab.py --root ~/Projects/experiments validation-status practice
```

Validation checks the actual workspace and saved policy using disposable local CLI
state without credentials. It verifies approved input hashes and fresh inventories,
effective settings, the offline startup prompt/tool surface, and native permission
checks using harmless canaries. It refuses unexpected private instructions, history,
memory files, caches or plugins rather than silently cleaning them. This matters:
the CLI can import an AGENTS.md in its own state folder even when project document
loading is disabled. The fresh state and its inventory check are both necessary.

Results go to audit/isolation.json and audit/validation.md. validation-status detects
changed inputs, settings, runtime or checking code. Tests of external private files
use synthetic canaries, not real chat or credential contents. Passed local checks
do not establish authenticated service behavior, every runtime tool or actual hosted
web behavior. Those remain explicitly not run. No model session is created.

Configure the monitor only with limits selected by the user. The numbers below are
examples, not defaults or permission to start research:

```bash
python3 scripts/lab.py --root ~/Projects/experiments \
  --token-target 10000 --max-seconds 600 monitor-config practice
python3 scripts/lab.py --root ~/Projects/experiments monitor-status practice
```

The first command saves audit/monitor_config.json. The second reports configured
but not started until a controller has written audit/usage_status.json. Existing
allowances cannot be silently replaced. These commands do not start an agent or
select a model. For the metric, event adapter, stopping behavior and tested limits,
read [Monitoring and offline validation](references/monitoring.md).

To save explicit model and usage settings together after offline validation, use
scripts/configure_run.py. It records the requested model, reasoning, token target
and elapsed limit without a model call or changes to the isolation policy. See
[Save model and usage settings](references/configuration.md) for the command and
record meanings. Live model availability remains unverified until a separately
started controller checks it. This helper preserves existing allowances and
refuses to overwrite saved launch settings.

For the approved synthetic subscription test only, scripts/smoke.py connects
these saved settings to two monitored replies. It previews by default; --run-live
starts the test when the user chooses. See [Run the subscription smoke test](references/smoke.md).
The general scripts/run.py controller handles other approved tasks. Its final
reply goes to audit/final_response.md, participant deliverables to workspace/outputs,
and execution and accounting evidence to audit/run_report.json. The public
workspace/usage_status.json exposes remaining allowance and time without private
paths. At a soft stop it preserves partial artifacts without another finishing call.
Read references/workflow.md before launch. Successful runtime completion is not
scientific validation or an unrestricted isolation guarantee.

This backend supports Apple Silicon macOS. It uses the macOS system Python for
native probes and retains the Command Line Tools read permission. The launcher
uses the Python interpreter that invokes it and introduces no external packages.
Other platforms need their own permission backend and tests. The username comes
from the operating system account.

Offline unit tests require Python 3.11 or newer:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

Unit tests use synthetic inputs and credentials, mocked CLI responses and process
launch traps. Separate native compatibility tests use local unauthenticated CLI
diagnostics. Neither starts a research agent or consumes model usage.
