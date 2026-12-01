# Prepare from reusable settings

This page describes one independent task using schema 1 settings. For the full
protocol with two continuing advocates and a separate judge, use one schema 2
settings file and scripts/experiment.py. See [Run a coordinated experiment](coordinator.md).
That coordinator can prepare, validate and run all stages with one explicit launch.
New schema 2 experiments present verified outputs in `results/` and keep their
coordinator records and participant setups in `run_details/`. The independent
schema 1 workflow on this page retains its direct `workspace/`, `audit/` and
`control/` layout. A schema 2 participant has that same internal layout beneath
its own directory in `run_details/participants/`.
Its `early_finalization_v2` research checkpoint and staged writing instructions
apply to the coordinator only. They do not add a web call limit or a quantitative
writing checkpoint to the independent task workflow described here.

Keep task.md and experiment.json together wherever you prefer. The launcher copies
only the task and explicitly listed supporting files into the new workspace.
You do not need to place the task inside the destination folder yourself. Keep
these source files outside the new experiment folder; that folder must not already
exist when preparation starts.

The settings file stores the experiment name, destination, task and input paths,
web choice, model, reasoning, soft token target and elapsed limit. All substantive
choices are explicit. The existing [smoke example](../tests/examples/subscription-smoke/experiment.json)
contains illustrative technical test settings. It is an example, not a default budget
or model for future research. Copy and edit it for a new task.

An optional codex_bin field can select the native Codex executable when it is
not available through your terminal PATH. Other unknown fields are rejected.

Paths in the settings file are relative to that file, regardless of your terminal's
current directory. A leading ~ expands to your home directory. Use a different
name for each attempt so existing results and usage remain intact.

From the skill source folder, inspect a specification without creating anything:

```bash
python3 scripts/prepare.py --preview /path/to/experiment.json
```

Prepare the named setup with one command:

```bash
python3 scripts/prepare.py /path/to/experiment.json
```

The command validates the settings and approved files first, then creates the
setup, runs the actual workspace isolation checks, and saves the model and budget.
It stops at a failed step and preserves any already published setup and evidence.
It never launches a model, overwrites an existing experiment, resets an allowance
or retries an interrupted attempt. Local CLI diagnostics use no model requests.

The result prints a short status and relevant paths. Private preparation records
live in audit/. The settings file is not sent to the participant; only the approved
task and listed supporting files are copied into workspace/inputs/.

A successful preparation prints configured_not_started and the separate launch
command. It records zero model requests. For the exact synthetic smoke brief with
web disabled, the command uses smoke.py, which remains limited to two exact replies.
Other tasks use run.py. Neither path starts automatically during preparation.

## Run the approved task

Inspect a prepared task without starting a session:

```bash
python3 scripts/run.py /path/to/experiment.json
```

When you choose to launch it, use:

```bash
python3 scripts/run.py --run-live /path/to/experiment.json
```

Keep the source settings, task and selected supporting files unchanged after
preparation. The runner checks their approved copies and current isolation evidence,
then verifies the subscription, effective configuration and exact model and reasoning
at runtime. A changed specification needs a fresh setup. An attempted run cannot be
silently relaunched or resumed. There is no API fallback, automatic retry, model
substitution or allowance increase.
This describes the launcher. Retries internal to the CLI or provider are not
separately certified. Another task attempt needs an explicit launch under the
user's authorization and a fresh name.

One invocation starts one participant in one fresh session with one task turn.
That turn can contain multiple model responses and tool calls. The participant
receives the approved task text plus a clearly separated runtime instruction to
save drafts early, use the selected inputs and write deliverables in outputs/.
The native permission profile still blocks unrelated private files, control records
and shell networking. Public hosted web follows the explicit web setting.

The runtime checks reviewed observable tool declarations and calls. Unknown
inventories or interactive approval requests stop the run. JavaScript tool contents
are not treated as a separate security boundary. Local native permissions enforce
file and shell network restrictions; event monitoring does not certify every
nested tool or hosted service. The shared runtime and hosted web path were exercised
during the bounded development validation described in [Run a coordinated experiment](coordinator.md).
That evidence covers the tested continued sessions and selected configuration; it
does not certify every independent task or model/tool combination. Each new setup
still needs its own preparation checks and monitored execution.

## Inspect the result

For this independent schema 1 task, within DESTINATION/NAME/:

* workspace/outputs/ contains files saved by the participant, including partial drafts.
* audit/final_response.md contains its final reply when received.
* audit/run_report.json records execution status, selected settings, limitations and usage.
* audit/usage_status.json records private cumulative accounting and stop reasons.
* workspace/usage_status.json gives the participant a limited view of recorded
  remaining tokens and time. It does not expose private control paths.

Usage accumulates over the model responses within the task. Unique native receipts
are reconciled against cumulative observations. The metric remains input tokens
minus cached input tokens plus output tokens. It is a soft stopping target,
not a hard cap or subscription billing meter. Receipts arrive after responses;
in flight usage can exceed the target or remain uncertain after interruption.
The elapsed limit covers startup and task execution. At a limit, the controller
interrupts work and preserves outputs. It does not make another model call merely
to produce a final report. A completed status means runtime and recorded accounting
completed successfully, not that the research findings are scientifically valid.

## P5/FCC example

See [the coordinated example](../examples/p5-fcc/README.md). Its top level
experiment.json uses schema 2 and scripts/experiment.py for research, objections,
responses and judgment. The same two advocates continue across their three stages,
and a separate judge receives the six designated outputs. The five scientific
instruction files define the example protocol. Review its settings and instructions
before launch; a new attempt requires an explicitly selected fresh name.

The older schema 1 files inside p5/, fcc/ and judge/ remain independent examples.
They are not the main entry point for the coordinated protocol. In particular, the
older judge task expects manually supplied reports and an exchange file; the new
coordinator uses a dedicated judge task and supplies the actual six stage artifacts.

The underlying lab.py and configure_run.py commands remain useful for diagnosis,
but routine preparation does not require typing them individually. No global skill
installation, shell alias or normal Codex configuration change is required.
