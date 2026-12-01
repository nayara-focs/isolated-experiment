# Run the subscription smoke test

The `smoke.py` controller is limited to the two reply technical test in
`tests/examples/subscription-smoke/task.md`. It does not
launch arbitrary research. First create and validate a fresh setup and save its
model and usage settings with configure_run.py.

Inspect the saved plan without starting a process or changing the setup:

```bash
python3 scripts/smoke.py --root /path/to/experiment-parent subscription-smoke
```

The user can start the live test explicitly:

```bash
python3 scripts/smoke.py --root /path/to/experiment-parent --run-live subscription-smoke
```

It provides the saved task.md and requests CHECK_1 and CHECK_2 in one fresh session.
The example selects gpt-6-luna, low reasoning, 25,000 soft recorded tokens
and 180 seconds for the whole session. Review these settings before use.
The controller reads the selected settings from the saved records.
The first reply and its native receipt must reconcile with cumulative counters
before the second request. Subscription account type, exact model, reasoning,
web access and permissions are checked before the first request. The controller
never retries, resumes or substitutes a model and never falls back to API billing.
Internal native retry behavior is not separately certified.

Successful terminal output includes SMOKE_1_OK, SMOKE_2_OK and Smoke passed,
with cumulative recorded usage and remaining allowance. Results are saved in
these private operator files:

* audit/smoke_report.json contains the outcome, replies, usage and limitations.
* audit/usage_status.json provides the ordinary monitor-status result.
* audit/smoke_monitor.json is a copy of that usage snapshot.
* audit/smoke_STARTED.json prevents automatic reuse of an attempted setup.

If it fails, inspect the saved reason before trying anything else. This launcher
refuses a second attempt in the same setup. Configuration files remain historical
inputs; the smoke report records the live outcome.

The token allowance is a soft target for input minus cached input plus output,
not a billing meter or hard cap. In flight work can overshoot and interrupted
usage can remain unreported. The time limit covers startup and both turns, plus
bounded shutdown grace. This test does not deliberately exhaust either limit.

The task prohibits tools, and observable tool use aborts the test. This is not a
claim that all built in tools are removed. Existing permissions still apply.
Success verifies this narrow subscription and accounting connection; it does not
certify every hosted context or tool behavior or enable general research launch.

Native startup records include additional_tools declarations describing available
tools. The smoke parser validates exact reviewed declaration profiles separately
from actual calls. It records the observed profile and declaration hash. The live
CLI 0.172.0 inventory includes goal controls absent from offline diagnostics, and
omits one messaging control. This difference is explicitly recorded; it does not
establish isolation of every hosted tool. Actual calls still stop the test.

A failed live attempt remains preserved. Prepare a new run name with the same
approved brief, validate it and save the chosen model and allowance before trying
again. Do not delete the attempt marker or reset the original recorded usage.
