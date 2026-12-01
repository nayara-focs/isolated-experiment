# Isolation boundary

The launcher separates an experiment's local context and tool access from your
normal Codex work. It uses your existing ChatGPT subscription; it does not create
a separate operating system account or an independent subscription.

## What the participant receives

Each participant starts a fresh session. The launcher copies the task and only
the supporting files explicitly selected in the settings. It does not import
existing chats, project notes or previous session history. Selected files are
not sanitized: if you include chat excerpts in an input, the participant receives
them. System and runtime instructions still apply.

For a coordinated experiment, each participant has a private workspace. The
coordinator copies the designated completed reports at the relevant stage;
participants do not gain access to each other's working files or session history.
See [the coordinator guide](coordinator.md) for the handoff sequence.

## How local access is restricted

A separate experimental configuration disables personal memory use and generation,
normal project instruction discovery, unrelated skills, plugins, personal
connectors and browser automation. Your normal Codex configuration is not edited.

Native filesystem permissions deny access outside the participant's workspace,
with narrow exceptions for necessary operating system files, Command Line Tools
and CLI runtime aliases. Other project folders, stored chats, private control
records and sibling participant workspaces are outside the allowed boundary.
The launcher restricts permissions directly; it does not rely only on telling
the model to avoid files. Git ignore rules are not part of this boundary.

The trusted launcher and CLI still need account access. Preparation copies the
existing subscription login into private control storage. The participant's local
filesystem tools are denied access to that storage. The account state must never
be published with source code or shared results. There is no API billing fallback.

## Internet access

The `web` setting controls public hosted web search. Shell networking remains
disabled, as do personal connectors and authenticated browser tools. Public
search can find public papers, repositories and writeups, including your own.
Disabling local file access does not remove that public information or knowledge
already learned by the model.

## What validation establishes

Preparation runs local checks using synthetic private files to test the allowed
and denied paths, including unrelated notes, history and sibling workspaces.
It also checks the saved configuration and selected CLI. Changes to approved
inputs, settings or checking code invalidate the relevant evidence.

An offline pass is evidence about the tested local boundary. It does not certify
all hosted service context, every future tool path or every CLI version. Live
startup separately verifies subscription authentication, exact model settings
and the reviewed runtime interface; incompatible settings stop the run.
See [monitoring and validation](monitoring.md) for checks and limitations.

## Usage and failures

The operational token metric is input tokens minus cached input tokens plus
output tokens. It is a soft stopping target, not a hard cap or subscription
billing meter. Reports may arrive after a response has exceeded the target;
interrupted responses may have unreported usage.

The launcher preserves partial work and records failures. It does not automatically
restart an experiment or increase its allowance. Retries internal to the CLI or
provider are not separately certified. See [usage monitoring](monitoring.md).
