# P5 and FCC example

Use one [experiment.json](experiment.json) for two advocates and a judge. From the repository folder, create a personal settings copy:

```bash
cp -n examples/p5-fcc/experiment.json examples/p5-fcc/experiment.local.json
```

Edit `experiment.local.json`: choose a fresh `name`, destination, models, reasoning and allowances. Review the tasks and [shared brief](protocol/shared_brief.md). The example values are illustrative. Files named `*.local.json` are ignored by Git; this does not make them safe to share.

Preview without creating a run:

```bash
python3 scripts/experiment.py examples/p5-fcc/experiment.local.json
```

When `pending_settings` is empty and you are ready to use your subscription, launch:

```bash
python3 scripts/experiment.py --run-live examples/p5-fcc/experiment.local.json
```

P5 and FCC research in parallel, exchange objections, then respond. Their sessions continue; a fresh judge receives the six completed outputs. Workspaces remain private. The coordinator transfers only designated files and stops on failure without automatically restarting.

Read `DESTINATION/NAME/results/RESULTS.md`. Status, usage and private records are in `run_details/`; partial outputs remain there. Another attempt needs a fresh name. Token targets are soft.

See [the coordinator guide](../../references/coordinator.md) for handoffs, timing and limits. The older settings inside `p5/`, `fcc/` and `judge/` are independent examples, not the entry point for this protocol.
