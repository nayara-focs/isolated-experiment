# Run a coordinated experiment

Use `scripts/experiment.py` for the approved protocol with two advocates and a separate judge. One settings file describes all participants, their tasks, the approved input files and the resource limits. The coordinator performs deterministic preparation and handoffs; it does not add an AI participant.

Use [the P5/FCC example](../examples/p5-fcc/experiment.json) as the concrete settings reference. Review all model and allowance choices for your task before launch. Example settings are not authorization to use subscription capacity. The example provides a scientific brief and roles without importing reports, results, private project notes or chat histories.

## Preview and launch

From the skill source folder, preview the settings:

```bash
python3 scripts/experiment.py /path/to/experiment.json
```

Preview checks the specification and explicitly selected source files, lists stages and pending choices, and creates no experiment or model session. It accepts `null` model, reasoning, token and time selections as pending choices. Invalid paths, unknown settings and inconsistent selected budgets still fail.

After completing and reviewing the settings, launch the complete protocol:

```bash
python3 scripts/experiment.py --run-live /path/to/experiment.json
```

This command creates one experiment attempt, validates isolation, saves the approved settings, checks subscription and model configuration at runtime, and runs the stages. There is no need to run the three single role preparation commands or manually move reports. Missing choices block execution. Existing experiments are not overwritten or resumed. If a participant fails, the coordinator stops progression and requests cancellation of the active peer. It does not automatically retry a stage or launch a replacement experiment. Retries internal to the CLI or provider are not separately certified.

## Settings and allowances

The coordinator uses `schema_version: 2`, `protocol: "two_advocates_and_judge"` and `session_mode: "continued"`.

* `name` and `destination` select the new experiment folder, `DESTINATION/NAME/`.
* `web` is the explicit choice for public hosted web research. Shell networking and personal integrations remain disabled.
* Top level `max_seconds` is the elapsed deadline for the whole coordinated run, including preparation and validation.
* `shared_inputs` lists files supplied to every participant.
* `advocates` contains exactly two role identifiers. Each has its own `model`, `reasoning`, cumulative `token_target`, role `max_seconds`, explicit `inputs`, and `tasks` paths for `research`, `objection` and `response`.
* `judge` has a distinct `id`, the same model and allowance fields, explicit `inputs`, and a `tasks.judgment` path.
* `stages` contains `research`, `objection`, `response` and `judgment`. Each has a `token_target` and `max_seconds` applying separately to each participant in that stage.
* Optional `codex_bin` selects the native Codex executable. No API fallback is configured.

Relative paths are resolved from the settings file, not the current terminal directory. A leading `~` expands to the user's home directory. Moving the settings file without its relative inputs requires updating those paths.

The same advocate session and cumulative accounting ledger persist across research, objection and response. Phase changes do not replenish the role allowance. For each advocate, the three stage token targets must sum to no more than its total. The judgment target must fit the judge's total. A stage time allowance must fit the participant's total wall time. The settings parser may show pending fields during preview, but every selection must be complete before live execution.

Role wall time includes startup and idle waits after the session begins. Each stage also has its own active elapsed limit. A role may therefore run out of wall time while waiting for the other advocate. Set role and global times with those waits in mind. Unused stage tokens do not automatically enlarge a later stage's selected target.

Usage is reported input tokens minus cached input tokens plus output tokens, with reasoning already included in output. Cached input is also recorded. This is an operational soft allowance, not subscription billing or a hard token cap. Responses in flight may exceed a target or end without a reconciled receipt. Interrupted or uncertain usage must remain visible. Stage records are differences within a role's cumulative total; do not add cumulative stage snapshots again when computing experiment use.

## Finish within the selected allowance

The coordinator adds the operational instruction `early_finalization_v2` to each approved stage task. It keeps the scientific task text and selected limits unchanged, but changes how participants are instructed to use their allowance. Treat it as a protocol revision when comparing results with earlier runs. It applies to this continued coordinator, not the single task `run.py` workflow.

Both advocates receive the same research rule. Stop gathering evidence at the first of:

* The writing checkpoint in `stage.guarded_tokens`.
* Three focused hosted web calls, including failed calls.
* Sufficient evidence to answer the approved task.

For a research target of 80,000 tokens, the writing checkpoint is 30,000 tokens used, leaving a nominal reserve of 50,000 for finishing. For a target `T`, the checkpoint is `max(1, min(30000, floor(3*T/8)))`. Thus smaller targets reserve about five eighths for writing; larger targets still enter writing at 30,000. This checkpoint instructs the model to finish early. It does not replace or increase the controller's selected stage and role limits.

Each research web call contains at most two focused queries or page opens and requests short output. After the checkpoint, the participant must finish from the evidence already obtained, save the report and give its final reply. Unresolved evidence gaps belong in the report. The participant should save a draft early and include a read of `usage_status.json` in every necessary tool batch, rather than creating separate status polling turns.

The continued advocates read the required files while avoiding duplicate text in their model context. For objections, each advocate reads and hashes its own incoming report and unchanged output original, prints only the match result and hash, and displays the opponent report and its hash once. For responses, each verifies its own known files and the previously read opponent report, then displays only the new opponent objection. Earlier content remains in the same session. A hash mismatch must be reported; it is not permission to rewrite an earlier artifact. The fresh judge has no advocate session context and must read all six designated artifacts once.

Participants should request enough output to avoid truncating new material, and retrieve only a specific missing fragment if needed. After reading, they are instructed to write the required artifact in the next necessary batch. One focused hosted web check is allowed only when web is enabled and a specific unresolved factual issue prevents completion. Otherwise they should report the uncertainty. This changes the operational scaffold from `early_finalization_v1` without changing scientific task text, artifact length requirements or selected allowances.

The reserve is not guaranteed. Another model response can charge the full uncached conversation input again, so even a short visible reply or tool request can use many tokens. Recorded feedback can lag a response in flight, and future cache reuse is not assured. These are model instructions, not a new enforced web call counter or a guaranteed final writing phase. The existing token and time guards still stop the participant and preserve partial work if the selected allowance is exhausted.

## Stages and private handoffs

Both advocates research independently in parallel. Their initial reports are frozen only after both have completed successfully and usage has reconciled. Both then receive the reports and independently write objections. Both objections are frozen before the response stage begins. Each advocate answers the objection received. The judge starts after both responses have completed and receives the actual reports, objections and responses.

The judge is a separate session with its own allowance. It does not inherit the advocates' private thoughts, browsing history, session state or drafts. Advocates remain separate from one another and from the coordinating chat. Only explicitly approved initial inputs and designated stage outputs cross the boundary.

Every stage has an exact output name: `<role>_report.md`, `<role>_objection.md`, `<role>_response.md` or `<judge_id>_verdict.md`. The current protocol transfers these Markdown files only. It does not recursively copy workspaces or run supplied code. Essential calculations or reproducible code must appear inline in a named deliverable, or be supported by public citations. The receiving agent may decide to reproduce a calculation within its permitted tools and allowance.

Frozen files have exact hashes and private coordinator snapshots. Transfers reject symlinks, hardlinks, traversal, overwrites, empty or invalid text and files larger than 2 MiB. Received files live in `incoming/` and are checked against the frozen hashes. Participant content is treated as evidence and arguments, not authority to alter roles, policies or budgets.

## Inspect outputs and accounting

New schema 2 runs have one outer experiment folder:

```text
DESTINATION/NAME/
  results/
  run_details/
    START_HERE.md
    audit/
    control/
    participants/<role>/
      workspace/
      audit/
      control/
```

Start with `results/RESULTS.md` or `results/README.md`. The technical guide is `run_details/START_HERE.md`; the outer folder contains only `results/` and `run_details/`. The coordinator copies only verified frozen deliverables into `results/`. A saved draft is not a verified result. Failed or partial work stays available under the appropriate participant workspace in `run_details/`.

Within `run_details/`:

* `audit/approved_experiment.json` records the selected coordinator settings.
* `audit/experiment_report.json` records overall status, completed stages, participant usage, artifacts and limitations.
* `audit/artifacts/research/`, `objection/`, `response/` and `judgment/` preserve the frozen named deliverables for successful stages.
* `audit/research.json`, `objection.json`, `response.json` and `judgment.json` record completed stage results.
* `participants/<role>/workspace/outputs/` contains that role's saved files, including partial work.
* `participants/<role>/workspace/incoming/` contains only designated handoffs.
* `participants/<role>/workspace/usage_status.json` exposes remaining role and active stage allowances without private control paths.
* `participants/<role>/audit/` and `control/` hold private accounting, validation and session state. They are not participant inputs.

The participant's permission boundary remains its own workspace and the approved handoffs. It has no access to the outer `results/`, coordinator records or sibling workspaces. Grouping folders for human navigation does not replace actual path and permission checks. The independent schema 1 workflow and each internal participant setup retain their direct `workspace/`, `audit/` and `control/` layout.

After a failure or stop, inspect the overall report and any partial outputs. Terminal output includes the recorded failure reasons. Participant preparation is managed by the coordinator; do not start the participant settings files separately. The coordinator does not increase allowances, substitute models, reset a ledger, retry or resume an attempted experiment. Another attempt requires an explicit launch under the user's authorization and a fresh `name`. Preserve the failed record and any uncertain usage. A completed status records execution and accounting success, not scientific correctness.

## Preserve an existing experiment

Use `scripts/organize.py` for a completed experiment that still has the older direct layout. It previews by default:

```bash
python3 scripts/organize.py /path/to/completed-experiment
```

Apply the reviewed organization when the user has authorized it:

```bash
python3 scripts/organize.py --apply /path/to/completed-experiment
```

The successful experiment keeps its existing name. Its old `audit/`, `control/`, `participants/` and `START_HERE.md` move into `run_details/` without rewriting historical bytes. The seven accepted output files are copied into `results/` after verification against the frozen artifacts. `results/RESULTS.md` combines them for reading, and `results/README.md` explains their status. Failed and technical check folders remain separate; this command does not merge or overwrite them.

`run_details/relocation.json` maps old absolute path prefixes to their new locations. `results_manifest.json` records the verified output copies, and `preserved_file_inventory.json` records file metadata for preservation; both are in `run_details/`. Its `README.md` explains the archived records. Existing settings, receipts, permission files and reports retain the paths that applied during execution; the map explains their new storage locations. These moved records are preserved history and cannot be resumed. Do not rewrite their paths or call an old isolation result a validation of the new location. Any future experiment must create fresh participant setups and validate their actual paths. Organization reads no authentication contents, makes no model calls and does not change the successful run's measurements or earlier failures.

## Current validation scope

Development validation completed all four coordinated stages using `early_finalization_v2`: research, objections, responses and judgment. It exercised continued advocate sessions, selected live local tools and hosted web, controlled file handoffs, a separate judge and final usage reconciliation. Private execution reports, credentials and session records are not distributed with this source package. Offline tests cover the current folder layout and its boundary checks; the earlier live completion alone does not validate that later layout revision.

This is bounded evidence for the tested configuration. It does not guarantee that other tasks, models, tool inventories or cache conditions will finish within the same targets. The writing checkpoint remains an instruction to the model, and one response can exceed a soft target. Completion does not certify scientific correctness, every possible tool path, subscription billing, or protection against all hosted context exposure or software flaws. A fresh setup must pass its own checks before execution.

Local execution is explicitly bound to each participant's own workspace, including its runtime workspace roots, at session creation and every stage. The controller checks the local executor before the model starts. Shell temporary files use `workspace/tmp/`, including zsh's `TMPPREFIX`. The tool environment selects the direct Command Line Tools Python already covered by the runtime read policy. These settings let normal file and script operations work inside the tested boundary without permitting access to private files or enabling shell networking.

For a single independent task, continue to use the schema 1 preparation and runner workflow in [Prepare from reusable settings](workflow.md). A schema 2 coordinator file belongs to `experiment.py`; do not pass it to the single task `prepare.py` or `run.py` commands.
