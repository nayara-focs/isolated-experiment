# Subscription smoke test

This checks subscription access and cumulative token recording with two exact
replies. It uses the fixed [smoke task](../tests/examples/subscription-smoke/task.md),
not a research task.

## Prepare

Copy the [smoke example folder](../tests/examples/subscription-smoke/) and review
its `experiment.json`. Choose a fresh name. The example uses Luna, low reasoning,
25,000 soft tokens, 180 seconds and no web.

From the repository:

```bash
python3 scripts/prepare.py --preview /path/to/smoke-copy/experiment.json
python3 scripts/prepare.py /path/to/smoke-copy/experiment.json
```

Neither command starts a model. Successful preparation prints the exact
`smoke.py --run-live` command for your chosen destination and name.

## Launch and inspect

Run that printed command when ready to use your subscription. Success prints
`SMOKE_1_OK`, `SMOKE_2_OK` and `Smoke passed`.

Inside the run folder, read `audit/smoke_report.json` for the replies, status,
usage and limitations. `audit/usage_status.json` holds cumulative accounting.

On failure, inspect the recorded reason. Keep the failed attempt; another test
needs a fresh name. Do not remove attempt markers or reset recorded usage.

The test checks the exact subscription, model, settings and usage receipts;
observable tool calls abort it. It does not exhaust the limits or certify all
hosted context and tools. Targets remain soft, with possible overshoot or
unreported interrupted usage. There is no API fallback.

[Monitoring and limits](monitoring.md) · [Run an actual task](workflow.md)
