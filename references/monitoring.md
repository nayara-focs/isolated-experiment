# Validation and usage monitoring

## Before launch

Local validation checks a fresh setup without model calls or reading personal chats
or authentication contents. It compares the policy, effective CLI settings and
startup context, then tests allowed and denied file access using synthetic files.
Positive controls confirm those files exist; a missing file cannot count as a
successful denial.

Only recorded inputs may be present; output, temporary and session folders must
be empty. Unexpected files fail validation. Regular `.DS_Store` files at the run
and workspace roots are reported exceptions. The workspace copy remains readable;
its filename does not guarantee harmless contents.

Evidence is tied to the executable, configuration, checking code and input hashes.
Changes require renewed checks. An offline pass covers the tested local boundary,
not authenticated service behavior or hosted browsing. Live startup checks the
subscription, model settings and runtime interface separately. See
[isolation details](isolation.md).

## Recorded usage

```text
recorded tokens = input tokens − cached input tokens + output tokens
```

Cached input and reasoning output are reported separately. Reasoning already
included in output is not counted again. This operational metric does not measure
subscription billing or equal computation across models.

The monitor counts unique completed response receipts and reconciles cumulative
notifications without adding them twice. Missing or conflicting receipts, counter
resets and invalid records request a stop and mark usage uncertain. It reads the
selected experiment log, not personal sessions. Do not reset counters to resume
an old session.

Monitoring applies to launcher controlled runs, not arbitrary Codex terminals.
Status records show usage, remaining allowance, elapsed time and stop reasons;
the status file alone does not inform the model.

## Limits and failures

Token targets are soft: a response can exceed them before usage arrives. The
supervisor records overshoot and stops the supervised process group at token or
time limits, preserving partial work. It does not automatically restart or raise
allowances. CLI or provider retries are not separately certified.

Detached processes and remote work already in flight may continue. Interrupted
responses can have unreported usage; absent receipts do not prove zero use.

For offline tests, see [development checks](../AGENTS.md).
