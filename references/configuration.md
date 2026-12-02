# Manual configuration helper

Normally, edit `experiment.json` and use [prepare.py](workflow.md).
It saves model and usage settings automatically. You do not need this helper
as an extra quick start step.

For a setup you created manually, first pass its local isolation validation,
then run from the repository:

```bash
python3 scripts/configure_run.py \
  --root /path/to/experiment-parent \
  --model gpt-6-luna --reasoning low \
  --token-target 25000 --max-seconds 180 \
  subscription-smoke
```

`--root` is the parent directory; `subscription-smoke` is the existing run name.
The model and limits above are illustrative smoke test settings.

Success prints `configured_not_started` and saves:

| File | Contents |
| --- | --- |
| `audit/launch_settings.json` | Model, reasoning and validation fingerprint. |
| `audit/monitor_config.json` | Token target and elapsed time limit. |

This starts no model and does not change the task or isolation policy.
Existing launch settings cannot be overwritten. Model availability is checked
at live startup; a saved configuration alone does not prove readiness.

[Usage monitoring](monitoring.md) · [Subscription smoke test](smoke.md)
