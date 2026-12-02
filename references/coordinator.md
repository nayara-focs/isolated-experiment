# Run two advocates and a judge

Start with the [P5/FCC settings and tasks](../examples/p5-fcc/README.md). Review the brief, models, allowances and destination. Check the [requirements](workflow.md#requirements) before launching.

From the repository folder:

```bash
# Preview: creates nothing and makes no model requests.
python3 scripts/experiment.py /path/to/experiment.json

# Prepare, validate and run the complete protocol once.
python3 scripts/experiment.py --run-live /path/to/experiment.json
```

Preview lists missing choices in `pending_settings`. Fill them before launching. The coordinator handles preparation and file transfers; do not launch participant settings separately. Use a fresh `name` for another attempt. Existing experiments cannot be overwritten or resumed.

## Settings

The [example JSON](../examples/p5-fcc/experiment.json) specifies all required fields. Use `schema_version: 2`, `protocol: "two_advocates_and_judge"` and `session_mode: "continued"`. Each participant needs explicit tasks, inputs, model, reasoning and allowances.

`destination` and `name` form `DESTINATION/NAME/`. Input paths resolve beside the settings file; `~` expands to your home folder. Keep settings and approved files unchanged during execution. `shared_inputs` go to everyone. `web` enables public hosted search, not shell networking or personal connectors. Optional `codex_bin` selects the native executable.

## Stages and handoffs

| Stage | What happens |
| --- | --- |
| Research | Advocates work independently in parallel and save reports. |
| Objection | Both receive the frozen reports and write objections. |
| Response | Both receive the objections and answer the challenge to their case. |
| Judgment | A fresh judge receives all six files and writes a verdict. |

Each stage waits for successful completion and reconciled usage. Advocate sessions continue across their three stages; the judge has separate context. Only designated Markdown outputs up to 2 MiB are transferred, with hashes checked. Auxiliary files, drafts and session history remain private. Put essential calculations inline in the deliverables. See [isolation](isolation.md).

The coordinator adds [`early_finalization_v2` instructions](../scripts/persistent.py): save drafts early and stop research at sufficient evidence, three bounded web calls including failures, or `max(1, min(30000, floor(3*T/8)))` guarded stage tokens (`stage.guarded_tokens`) for research target `T`, whichever comes first. Each research call permits at most two focused queries or opens. Continued advocates verify known files and read new material once; the judge reads all six artifacts. When web is enabled, later stages permit one focused factual check if needed. These are model instructions, not enforced web quotas or guaranteed writing reserves.

## Results and limits

Read `results/RESULTS.md`, then `run_details/audit/experiment_report.json` for status and usage. Verified outputs appear in `results/`; partial drafts remain in `run_details/participants/<role>/workspace/outputs/`. Private accounting and session state stay in `run_details/`.

Stage token targets apply per participant and must fit its cumulative total. They do not reset that total or enlarge later stages. Role time includes idle waits; stage time covers its active window; overall time includes preparation. Token targets are soft and may overshoot. See [monitoring](monitoring.md).

A failure stops progression, requests peer cancellation and preserves work. There is no automatic rerun, model substitution or API fallback. Completion confirms execution and recorded accounting, not scientific correctness or every hosted service behavior.
