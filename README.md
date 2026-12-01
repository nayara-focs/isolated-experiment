# Isolated experiment launcher

Prepare and run Codex research tasks using an existing ChatGPT subscription, with separate task inputs, private participant workspaces and recorded usage. The package includes a Codex skill, a Python launcher and a P5/FCC example with two advocates and a judge.

This is experimental tooling for Apple Silicon macOS. It has been exercised with native Codex CLI 0.172.0. New CLI versions and tool inventories must pass compatibility checks; an installed Codex CLI alone does not establish compatibility. Python 3.11 is used for the offline test suite. Native validation also requires the macOS Command Line Tools.

## Start here

Read [the workflow guide](references/workflow.md) for a single task or [the coordinator guide](references/coordinator.md) for the three participant example. [SKILL.md](SKILL.md) describes how an assistant should use the launcher.

From this repository folder, preview the example settings:

```bash
python3 scripts/experiment.py examples/p5-fcc/experiment.json
```

The preview does not create an experiment or make model requests. Choose a fresh experiment name for each live launch; existing experiment folders are preserved. Review the task files, available models, destination and allowances before launching. The saved models and budgets are illustrative choices, not universal defaults. The [example guide](examples/p5-fcc/README.md) explains personal settings copies and the explicit live launch command.

Completed coordinated experiments place readable reports in `results/` and technical records in `run_details/`. Actual experiment outputs and account state belong outside this source repository.

## Isolation and usage limits

Each participant receives only its approved task and listed inputs. Native filesystem permissions restrict tool access to its workspace and necessary system files. Separate configuration disables personal memory and unrelated integrations without changing the normal Codex setup. The coordinator transfers designated reports between stages.

These controls address local context and tool access. They do not erase pretrained knowledge, exclude public information available through permitted web search, or certify every hosted service behavior. The [configuration guide](references/configuration.md) explains the boundary and validation limits.

Token monitoring records input minus cached input plus output. It is a soft operational stopping target, not a guaranteed hard cap or a subscription billing meter. Usage may arrive after a response or remain uncertain after interruption. See [monitoring](references/monitoring.md).

The launcher uses subscription authentication and has no API billing fallback. It does not automatically restart a failed experiment.

## Development checks

```bash
python3 -B -m unittest discover -s tests -q
```

These tests use synthetic inputs and sanitized diagnostic fixtures. They do not start research experiments. Keep them in the repository: they check isolation rules, accounting and failure handling. See [the development instructions](AGENTS.md).

Private settings, authentication, raw sessions and generated runs are excluded from source commits. Ignore rules assist version control; they are not the isolation mechanism.
