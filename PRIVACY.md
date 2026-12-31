# Privacy

Rehydrate is a local Codex plugin. Its bundled hook scripts do not send network requests, operate a
remote service, or collect analytics.

The `SessionStart` activation hook runs only after Codex context compaction. The skill remains
inactive before compaction unless the user explicitly invokes `$rehydrate:rehydrate`. The compact
hook injects the complete skill after each compaction so its policy remains available throughout the
new context window.

The local Python 3.10+ helper uses no third-party Python packages. It streams compressed segments
with Python's `compression.zstd` or the local `zstd` command. It creates no index, notes or
transcript copy. Its JSONL queries perform no network access. The skill resolves the installed
helper through the Codex plugin listing. `outline` avoids building the action graph.

## Data used

Automatic evidence reads exclude the current window. A structural scan identifies the
latest compaction, turn lifecycle and session identity. Without a boundary, automatic queries return
no records. An explicit full-session inspection can use `--scope all` on the JSONL commands.

In 0.5.1 you can explicitly ask `$rehydrate:rehydrate` to inspect a different thread by UUID or
`codex://threads/<UUID>` link. Only the selected thread is in scope for that lookup, including its
latest window and work before any compaction. The helper checks the local rollout's identity
and includes the selected thread ID in its response. Selected excerpts enter the active chat and
can come from another project. Rehydrate does not automatically search other threads, follow
links in their content or save a lookup target for later recovery.

`recall` can start the local Codex App Server over stdio. It requests turn metadata and selected
historical items with the stable list APIs. The adapter projects visible messages, commands, exit
codes and changed paths. It does not send history to a separate service, resume threads or start
model turns. Codex itself can access its normal configuration, logs, storage and services under the
host's permissions and policies. Use `recall --reader jsonl` to avoid starting the host. The remaining
commands use only local JSONL. Selected excerpts are visible to the model under the active Codex
session's data handling policy.

After Codex compacts a task, the activation hook receives the `SessionStart` metadata supplied by Codex and
injects the bundled skill instructions into the new context. It does not expose the installation
path in that context. The skill may then read selected records across the current task's locally
persisted transcript: user messages, visible assistant messages and commentary, tool or function
calls and their results, commands, patches, file changes, tests, failures, rollbacks, and incomplete
work.

Initial recovery uses the native compacted summary and retained recent turns already present in
Codex's context. It does not query the transcript merely to retrieve those requests again. The Agent
reads older whole-session chronology only when a missing referent, correction, constraint, decision,
failure, or state could materially change the next action. A recent meaningful segment that is
relevant but insufficient to establish the governing request, decisions, dependencies, or state is
also a reason to continue farther backward. Any selected final meaningful pre-compaction segment
excludes synthesized compact summaries, hook, skill, and environment wrappers, lifecycle telemetry,
empty records, hidden record types, and nested `replacement_history`.

These targeted reads may occur during initial recovery, while handling a later user request, or
during active execution when prior evidence could materially change the next action. Rehydrate does
not continuously read recovery history.

The helper first returns a bounded structural outline or candidate index. It expands only selected
user turns, records, call/result pairs, and observable async continuations. Page sizes and preview
lengths constrain one response but do not limit the historical search: incomplete results are paged
or narrowed by semantic anchors rather than converted into a larger transcript dump. Byte-limited
pages retain an exclusive continuation cursor. Prior history-query calls and their echoed output are
excluded from ordinary evidence search, as are direct commands that read the session JSONL; an
explicit query-mechanism diagnostic retains only structural identifiers and status, not the echoed
query body or handles found inside it. Search line bounds remain fixed evidence scope while a separate
cursor advances through atomic action-chain candidates.

The structural projection may retain `turn_id` to associate a genuine user turn, `call_id` to pair an
immediate call and result, and an observable opaque `cell_id` or numeric `session_id` value to follow
a yielded command to terminal status, including an explicit continuation after a later user turn or
compaction. Completed chains are not joined to later handle reuse. These identifiers remain inside
the current local Codex task context.

Version `0.4.2` has no per-tool hook and does not rescan the transcript after every command. Recovery
reads occur only under the active skill policy when initial continuity, a later request, a material
action boundary, or a material failure makes earlier evidence relevant.

After a material failure, look for a working method before the first retry or workaround. The Agent
uses prior-window operation and target terms and checks the most recent verified success against
current prerequisites. Error text is optional. A still-valid lookup may be reused for the same key
since activation. An expected probe branch requires a predefined interpretation and next step.

For a partial tool result, only the necessary sanitized fragment should be returned. The retained
suffix stays in context. Ambiguous matches require disambiguation. The plugin cannot restore a gap
that was never persisted. `--index-only` and `--results-only` retain normal sanitization.

Rehydrate excludes hidden reasoning, reasoning summaries, encrypted content, developer and runtime
wrappers, nested `replacement_history`, common credential forms, and unrelated sensitive data. The
helper allowlists visible message blocks and selected observable action fields before matching, so
excluded record types are not intentionally loaded into working context.

## Purpose

This information is used to answer explicit thread lookups, recover the relevant task chronology,
preserve changes to the
user's goal across multiple turns, verify observable assistant actions, and prevent later requests
from being misunderstood or prior work from being repeated, contradicted, or incorrectly reported
as complete.

## Storage and transmission

Rehydrate does not create a separate transcript database or upload transcript contents. The plugin
does not retain an additional copy of recovered history or create a sidecar task-state file.
Recovered conclusions remain only in Codex's current working context. Existing Codex storage,
retention, permissions, and product policies still apply to the underlying task transcript.

## User control

Users approve the command hook during installation. Removing the plugin disables its hook and skill:

```bash
codex plugin remove rehydrate@rehydrate-marketplace
```

Privacy questions can be opened as an issue in this repository without including private transcript
content.
