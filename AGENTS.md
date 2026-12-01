# Development workflow

This repository contains the reusable isolated experiment launcher, tests,
instructions and example task definitions. Actual experiment data and private
subscription state belong outside it.

Before editing, check `git status` and the current branch. Preserve unrelated
user edits. Explain the proposed change and the relevant verification in plain
language. Proactively surface missing version control, dependency setup or verification
when these affect the requested work. Match explanations to the user's experience.

Make focused changes, inspect the diff and run the relevant offline checks.
Checkpoint coherent verified changes in local commits when authorized. Do not
invent retrospective commits or rewrite existing history. GitHub publication
and remote pushes require separate authorization.

The offline test command, from the repository root, is:

```bash
python3 -B -m unittest discover -s tests -q
```

Routine tests must not start experiments or use authentication. `--run-live`
starts subscription model work and requires an explicit user instruction.
Native sandbox probes may need execution outside an enclosing sandbox, but use
synthetic inputs without credentials or model calls.

Before committing, inspect the staged file list and diff. Do not track secrets,
private account state, raw sessions, generated runs or local editor/cache files.
Keep `.gitignore` current, but do not treat it as a security boundary. Example
settings, scientific task files and synthetic test fixtures are intentional
source material. Review local paths and example content before any publication.

Preserve the participant isolation policy, cumulative usage accounting and
historical audit records. Do not change active experiment code or approved
inputs while a run is in progress. Record changes to research instructions as
protocol changes rather than presenting them as exact replications.
