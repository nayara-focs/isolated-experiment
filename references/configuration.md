# Save model and usage settings

Use scripts/configure_run.py after creating a setup and passing its offline
validation. This command saves explicit selections. It does not start a model,
read authentication contents, change isolation policy or modify the task brief.

```bash
python3 scripts/configure_run.py \
  --root /path/to/experiment-parent \
  --model gpt-6-luna --reasoning low \
  --token-target 25000 --max-seconds 180 \
  subscription-smoke
```

Model and limit values above illustrate the synthetic smoke test. Review them
before use; other tasks require their own explicit choices. The configuration command checks
syntax and current setup validation; it does not prove live model availability.

It saves two private operator records:

* audit/monitor_config.json contains the recorded token target and elapsed limit.
* audit/launch_settings.json contains the exact requested model and reasoning,
  the monitor record hash and the current isolation evidence fingerprint.

An existing monitor record is reused only when its limits match exactly and its
implementation hash is current. Existing launch settings cannot be overwritten.
If settings publication fails, only a new unchanged monitor record owned by that
attempt may be removed; existing or changed records are preserved.

The status is configured_not_started, with model_verification pending_live_check.
The bounded smoke controller reads these records, verifies current hashes and
the exact requested model/effort, attaches trusted usage reporting and honours
the limits. See [Run the subscription smoke test](smoke.md). A saved configuration does not itself authorise or enable research.

The existing lab.py monitor-status action can inspect the saved allowance:

```bash
python3 scripts/lab.py --root /path/to/experiment-parent monitor-status subscription-smoke
```

Using a separate configuration helper leaves the existing isolation checker and
launcher unchanged, so saving these operator settings does not invalidate an
otherwise current validation report. No API authentication fallback is offered.
