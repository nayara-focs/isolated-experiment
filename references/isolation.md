# Isolation boundary

The launcher uses your existing ChatGPT subscription with separate experimental
state. It leaves your normal Codex settings and memory unchanged.

## Platform and enforcement

This launcher supports Apple Silicon macOS only. Codex itself supports macOS,
Linux and Windows, but this launcher uses macOS paths, executable checks and setup
operations. Other platforms need adaptation and isolation testing before support
can be claimed. Removing the platform check is not sufficient.

On macOS, Codex applies permission rules through Apple's Seatbelt mechanism using
`sandbox-exec`. The operating system enforces restrictions on local tool processes;
no virtual machine or guest operating system is created. See OpenAI's
[Inside the Codex sandbox](https://openai.com/index/inside-the-codex-sandbox/).

## Context and files

Each participant starts a fresh session with the selected task and supporting
files. Existing chats, project notes and session history are not imported. Review
your inputs: selected files are copied unchanged, including any private content.
System and runtime instructions still apply.

Experimental settings disable personal memory use and generation, normal project
instruction discovery, unrelated skills, plugins, personal connectors and browser
automation.

Native permissions restrict the participant's local tools to its workspace, with
exceptions for necessary system files, Command Line Tools and narrow CLI runtime
aliases. Other projects, stored chats, private control records and other
participants' workspaces are blocked. Git ignore rules do not enforce this boundary.

The [coordinator](coordinator.md) copies designated completed reports between
participants at each stage. Their private working files and histories stay separate.

## Authentication and web

The trusted launcher and CLI need account access. Preparation copies your
subscription login into private control storage, which the participant's local
tools cannot read. Keep this storage out of shared results and source repositories.
There is no API billing fallback or separate operating system account.

`web` controls public hosted search. Shell networking and authenticated browser
access remain disabled. Search can find public information, including your own
repositories; existing model knowledge is unaffected.

## Validation limits

The supported platform is Apple Silicon macOS with a compatible native Codex CLI.
[Local checks](monitoring.md) test the configured file boundary. They do not certify
every hosted service, tool path or CLI version. Live startup separately checks
subscription authentication, exact model settings and the reviewed runtime
interface. Incompatible settings stop execution.
