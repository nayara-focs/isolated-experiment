# P5 and FCC coordinated example

Start with the `experiment.json` in this folder. It is the single settings file for two advocates, their exchange and a separate judge. Review the models, reasoning, allowances, destination and name for your own use. Example choices are not defaults or authorization to launch an experiment.

The same two advocate sessions continue through research, objection and response. The judge runs in a third isolated session. A deterministic coordinator prepares the private workspaces, checks isolation, starts stages and passes only approved output files. The coordinator is not an additional AI participant.

Keep personal choices in a local copy so they do not become part of a source commit. From the skill source folder, create that copy without replacing an existing one:

```bash
cp -n examples/p5-fcc/experiment.json examples/p5-fcc/experiment.local.json
```

Edit `experiment.local.json`, review its task files, then inspect the full plan without creating an experiment:

```bash
python3 scripts/experiment.py examples/p5-fcc/experiment.local.json
```

Files named `*.local.json` are ignored by Git. This helps keep local settings out of commits, but it is not an access control or a guarantee that their contents are safe to share.

Preview accepts unset values and lists the choices still needed. After choosing them and reviewing the tasks, the explicit launch command prepares, validates and runs the protocol:

```bash
python3 scripts/experiment.py --run-live examples/p5-fcc/experiment.local.json
```

A live launch with missing choices is refused. An existing experiment is preserved, so an explicitly authorized new attempt requires a fresh name. The `destination` and `name` fields choose where the new experiment is saved. The source settings can live elsewhere; input paths are relative to their settings file.

The experiment folder contains only `results/` for verified frozen outputs and `run_details/` for coordinator records and private participant setups. Read `results/RESULTS.md` or `results/README.md` first; the technical guide is `run_details/START_HERE.md`. Each participant still accesses only its own workspace and designated incoming files. Partial drafts, private state and technical records stay inside `run_details/`.

The four stages are:

1. Independent research. P5 and FCC work in parallel, using the shared brief and their own role instructions. They save `p5_report.md` and `fcc_report.md` under their own `outputs/` folders.
2. Objections. After both reports have completed and been frozen, both advocates receive them in `incoming/`. They independently save `p5_objection.md` and `fcc_objection.md`.
3. Responses. After both objections have completed and been frozen, each advocate responds to the objection against its case. They save `p5_response.md` and `fcc_response.md`.
4. Judgment. A separate judge receives all six frozen files and saves `judge_verdict.md`.

Each stage waits for every required participant to finish successfully with reconciled usage. One explicit launch makes one attempt. A failure stops progression, requests cancellation of the active peer and preserves available work. The coordinator does not automatically retry, resume or launch a replacement. Retries internal to the CLI or provider are not separately certified. No participant sees the other advocate's unfinished report, private working files or session history.

The five scientific files in `protocol/` define the research brief and roles. `provenance.json` records their filenames and content hashes. The additional task wrappers specify execution and output paths. Essential calculations or code must be inline in the named deliverable, or supported by public sources, because auxiliary files are not automatically transferred. The judge must state what it could verify.

Each advocate has one cumulative token target across all three stages. Stage token targets are suballowances for each participant, and their sum must fit that participant's total. The judge has its own total and judgment allowance. Role wall time continues through idle waits; stage time measures the active stage window. The top level time limit is a deadline for the entire coordinator run. These token targets are soft, with possible overshoot or uncertainty while a response is in flight.

Development validation completed this four stage protocol with seven frozen outputs and reconciled recorded usage. Private execution records are not included here. This bounded observation and the offline layout checks do not certify every live tool, hosted web interaction, stopping behavior or scientific outcome. See [the coordinator guide](../../references/coordinator.md) for the validation scope and limitations.

Use `scripts/organize.py` to preview an older completed experiment and `--apply` to carry out its authorized organization. The completed experiment retains its name and original audit, control, participant and root guide bytes under `run_details/`. Seven verified copies plus `RESULTS.md` and `README.md` belong in `results/`. The map at `run_details/relocation.json` explains old absolute paths. Failed and technical check folders stay separate. Moved historical sessions are not resumable; this preservation work reads no authentication contents and makes no model calls. See the coordinator guide for the full command and preservation records.

The three older settings files in `p5/`, `fcc/` and `judge/` remain separate single role examples. They are not the main entry point for this coordinated protocol. The older `judge/task.md` expects a manually assembled exchange file, while this coordinator uses `protocol/coordinator_judge_task.md` and the six actual artifacts.
