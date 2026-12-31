# Rehydrate for Codex

[![Validate](https://github.com/totolstoy/rehydrate-codex-plugin/actions/workflows/validate.yml/badge.svg)](https://github.com/totolstoy/rehydrate-codex-plugin/actions/workflows/validate.yml)

This branch targets `0.5.1`. The published [Rehydrate `0.5.0`](https://github.com/totolstoy/rehydrate-codex-plugin/releases/tag/v0.5.0) predates explicit thread lookup.

Rehydrate helps Codex continue after context compaction. The Agent uses retained context and any
native summary first, without querying recent requests again. If an earlier detail matters, it can
browse prior turns through Codex, find a command that worked or recover a missing fragment of a tool
result. Current-window evidence stays in context. The plugin creates no project notes or index database.

The only automatic trigger is `SessionStart(source=compact)`. It injects the full skill. Before the
first compaction, Rehydrate remains inactive unless explicitly invoked as `$rehydrate:rehydrate`.

### Look up another Codex thread

Invoke the skill in a message with a thread ID or a `codex://threads/<UUID>` link and a question.
This works before the first compaction. Replace the example UUID with the thread you want to inspect.

```text
$rehydrate:rehydrate What was the last verified result in codex://threads/01234567-1234-4321-8123-123456789abc?
$rehydrate:rehydrate 查询会话 01234567-1234-4321-8123-123456789abc，找出上次发布成功的命令和验证结果。
```

Only the thread you name is in scope. Rehydrate can read its most recent window, including work
in a thread that has never compacted. It returns relevant excerpts in pages. It does not resume
the thread, send it a message or follow references to other threads. Automatic recovery and
failure checks still look only at earlier windows of the active thread.

## Install

Add the public Git marketplace and install the plugin:

```bash
codex plugin marketplace add totolstoy/rehydrate-codex-plugin
codex plugin add rehydrate@rehydrate-marketplace
```

After installation:

1. Fully quit and restart Codex app.
2. Open the Rehydrate plugin page and click **Trust all** (shown as **全部信任** in the Chinese UI),
   or approve its `SessionStart` command hook individually.
3. Confirm that the hook is enabled and trusted.
4. Start a new task so Codex loads the new skill and hook.

### Enable the hook in Codex app

Depending on the Codex app build and existing permissions, installing the plugin may leave its
command hooks disabled. Open Codex app settings, locate the hooks or plugin hook permissions, and
confirm that Rehydrate's `SessionStart` hook is enabled and approved. Enable it manually if needed.

If `SessionStart` remains disabled, the plugin is still installed and `$rehydrate:rehydrate` can be
invoked manually, but automatic activation after context compaction will not run. Start a new task
after changing the hook setting.

## Offline install

Extract the plugin ZIP and add its root as a local marketplace. Use the directory name of the
version you downloaded.

```bash
codex plugin marketplace add /absolute/path/to/rehydrate-codex-plugin-0.5.1
codex plugin add rehydrate@rehydrate-marketplace
```

On Windows, use the absolute extracted directory path in the first command.

## Activation behavior

- Before context compaction, ordinary messages do not automatically invoke Rehydrate.
- After context compaction, the `SessionStart(source=compact)` hook injects the complete bundled
  Rehydrate instructions into the new context. It does not depend on another user turn or expose
  the skill's installation path.
- Rehydrate first uses the native compacted summary and retained recent turns to identify the active
  goal, corrections, constraints, target, verified state, unresolved work, and next step. It does not
  query the transcript merely to fetch those requests again.
- If the most recent meaningful segment is relevant but insufficient to establish the governing
  request, decisions, dependencies, or state, the Agent continues farther backward. It does the same
  when exact earlier evidence could change the next action, recovering only the relevant chronology
  from the initial goal through later revisions and multi-turn decisions. `has_more` alone does not
  trigger another page.
- It prioritizes observable assistant execution details and distinguishes planned, attempted,
  executed, verified, failed, rolled-back, and incomplete work.
- It first builds a bounded structural index, selects exact `turn_id`, line, `call_id`, or async-handle
  anchors, and only then expands the evidence needed for the task.
- It does not wait for another user message to detect missing details. At material action boundaries,
  it can recheck an earlier command, path, patch, error, test result, correction, or completion state
  before choosing the next action.
- A material failure creates a mandatory recovery checkpoint. Before the first retry or workaround,
  look for a previously successful way to perform the operation on the same target. Check the command,
  result, downstream validation and any later rollback to find the most recent verified success.
  Revalidate mutable prerequisites before reusing that method. Read current attempts from context.
- A lookup may be reused only when the same operation, target, and error-signature key has already
  been queried since activation. Expected, accepted negative probe branches with a predefined
  interpretation and next step do not trigger this checkpoint, and repeated failures with the same
  key do not cause repeated scans.
- An unexpected failure must return control to the model before a retry or workaround. The Agent is
  instructed not to pre-author automatic recovery inside the same code-mode script unless the
  negative branch is an expected probe with a predefined interpretation and next step.
- Later requests are interpreted against current and recovered chronology. Older transcript reads
  remain targeted and occur only when they can materially improve understanding or prevent repeated
  work.
- Users can still invoke `$rehydrate:rehydrate` manually at any time.

Referential follow-up requests such as "continue", "use the earlier constraints", or "fix what we
just discussed" are interpreted using the recovered chronology and all newer turns.

You can also invoke the skill directly:

```text
Use $rehydrate:rehydrate to recover relevant session history and recheck prior evidence during execution.
```

Rehydrate does not load the complete session transcript by default, copy it into the prompt, create
a sidecar task-state file, or replace Codex's native compacted summary. Recovery history is filtered
and read selectively, while recovered conclusions stay in the current working context.

### Choosing a thread and scope in 0.5.1

Use `--session-id ID_OR_LINK` on each command to inspect a specific thread. Use the bare UUID
or the link itself, without Markdown brackets. Pass only one source per command.

| Source | Default scope | Behavior |
|---|---|---|
| Hook transcript, active ID, or no selector | `prior` | Stop before the last compaction. Without one, recovery returns no evidence. |
| Explicit ID or link different from `CODEX_THREAD_ID` | `all` | Include the requested thread's latest window. Use `--scope prior` to narrow it. |
| Terminal without `CODEX_THREAD_ID` | `prior` | Use `--session-id ID_OR_LINK --scope all` for a deliberate lookup of another thread. |

The helper resolves a local rollout or a single linked chain in `sessions` or `archived_sessions`
under `CODEX_HOME`. It verifies the filename and `session_meta` identity of the other thread. A missing, ambiguous or
mismatched target never redirects to the active thread. Use the same ID for the entire lookup.
These examples follow `python3 "<source.path>/scripts/query_session.py"`.

```text
recall --session-id ID_OR_LINK
outline --session-id ID_OR_LINK --windows
recall --session-id ID_OR_LINK --turn-id TURN
recall --session-id ID_OR_LINK --turn-id TURN --reader jsonl
search --session-id ID_OR_LINK --term "git push" --successful --index-only
show --session-id ID_OR_LINK --line 127 --include-related
```

For a different thread, `recall` defaults to its latest recorded turn. For older work, select a
turn from `outline` or search for the operation. `scope: all` makes all windows eligible for
selection while preserving the normal page, preview and byte limits. Check `thread_id` and pin
the returned `turn_id` when following a page with `--skip`. A turn can span multiple windows.

#### Long threads

Codex can split a thread into several rollout files and compress older parts. The helper follows
`history_base` links within the selected thread. It stops each earlier part at the recorded byte
offset and checks the cumulative record count. It streams the parts without writing a decompressed
copy. Use the returned logical line numbers with the same thread ID for `show`, `slice` and paging.
The enclosing Codex turn ID takes precedence over internal invocation IDs on individual messages.

The latest turn may contain a continuation with no new user message. Use `recall` for its outcome.
To inspect subagent activity, search with `--term spawn_agent`. For temporary CLI runs, try
`--term=--ephemeral`. Expand the matching parent call with `show --line N --include-related` to see
recorded waits and results. These lookups stay in the specified thread. They cannot reconstruct
an ephemeral conversation that Codex never saved.

For `.jsonl.zst` parts use Python 3.14+ with `compression.zstd` or put the `zstd` executable on
`PATH`. This applies to local verification before native recall as well. If the decoder is missing
or a link cannot be verified, the helper reports the problem. When available, the desktop
`read_thread` tool can still navigate the specified ID. Exact local results require readable files.

### Active recovery and native reads

Automatic recovery stops before the latest top-level compaction. The helper scans for the boundary
and turn metadata, then projects evidence only from the earlier prefix. A mirrored event counts once.
If there is no confirmed cutoff, `boundary_found` is false and automatic recovery returns no evidence.
This also works when a window reset leaves no summary. A `turn_id` can span a compaction.

Use `outline` to locate an earlier user request, or `outline --windows` to group user anchors and
boundary lines. If the earlier turn is already known, start with `recall --turn-id TURN`. These are
examples after the one `query_session.py` launcher. Add `--transcript PATH` or `--session-id ID`.

```text
outline --windows
recall --turn-id TURN
recall --turn-id TURN --reader jsonl
search --index-only --successful --term build --term mobile
show --line 127 --include-related
show --line 132 --before-text "retained part of the message"
```

`recall` starts a short-lived local Codex App Server over stdio for a selected turn. It uses
`CODEX_APP_RUNTIME_CLI_PATH` when supplied by Codex, otherwise the `codex` executable on PATH.
It initializes with `experimentalApi=false` and uses `thread/turns/list` with `itemsView=notLoaded`
plus `thread/items/list`. For prior-only reads of a turn spanning the boundary it reads forward one
item at a time and stops at the matching `contextCompaction`. For a named other thread in full
scope, the same methods can cross that marker. It neither resumes the thread nor starts a turn. No
Token Budget service or experimental feature is needed. The CLI itself may maintain normal host state.

Native recall requires a matching local rollout for the active thread or the user-selected target.
Prior-only reads also require a confirmed turn lifecycle. A missing CLI, unsupported method,
oversized or uncertain response, five-second RPC budget or 48-request ceiling triggers a bounded
JSONL fallback with the same thread, turn and scope. `reader` identifies the source. An optional
`native_fallback` gives a reason without dumping host errors. `--reader jsonl` skips native startup.
For older pages use `next_skip` as `--skip` on the same reader. Restart from the newest page if the
reader changes. The native response reports `projection: navigation_only` and `tool_bodies_included: false`.
It provides visible text, command status and changed paths. Native output can omit actions and native
item IDs can differ from transcript call IDs. For tool bodies, precise line
anchors, async chains and literal searches, use the JSONL commands. The desktop `read_thread` tool is
optional and should only be used where the historical scope can be bounded.

`outline`, `slice`, `search` and `show` accept `--scope all` for a deliberate full-session inspection
of the active thread requested by the user, including a manual inspection before the first compaction.
Active-thread `recall` still requires a prior turn. Automatic recovery never widens its scope.

#### Recovering a successful method

Use `search --index-only --successful --term OPERATION --term TARGET` to locate paired successful
executions, newest first. Terms match tool names and call inputs, so different flags and the absence of yesterday's error
do not remove a working candidate. Expand the selected command and result with `show --line N
--include-related`. A zero exit code alone cannot verify the user's goal. Check validation, later
changes, rollbacks and current prerequisites. If needed, search without `--successful` for alternative
commands, stable error fragments or results without an explicit success status. No match is conclusive
only about the supplied literal terms in the available records.

#### Completing a partial result

If the visible text begins halfway through a sentence, match the same invocation by a distinctive
fragment or call and select its **result line**. `show --line N --before-text TEXT` returns only the
preceding text. `--around TEXT` shows the surroundings. Missing and repeated matches return explicit
refinement reasons. Select a one-based `--occurrence K` only after resolving ambiguity. When the split
is between async chunks, use `show --handle session:42 --include-related --results-only` with the
actual handle. Then use `show --line N --tail` on the earlier result and verify the continuation and order.
Join pieces once at a confirmed overlap or adjacent boundary. Preserve gaps when the source is incomplete.

`--offset N`, `--range START:END` (end excluded) and `--tail` operate on one sanitized result, in
Unicode characters before whitespace folding. Use `previous_range` and `next_offset` within that same
record. These reads skip unrelated result bodies while keeping call-side query guards. They preserve
newlines and the normal preview and byte caps. A reader cannot reconstruct text that was never saved.

#### 0.5.0 verification on December 20, 2026

On macOS, the desktop CLI `0.179.0-alpha.5.1` read the original request through both native list
methods with experimental APIs disabled. The older CLI `0.142.0` rejected the stable route and
`recall` automatically used the local JSONL reader. Both readers excluded the post-reset response.
In one fixture, only the local reader returned the earlier tool output.

The two isolated sessions used a real Codex client and a local simulated model. Both an explicit
window change and an automatic budget reset injected the complete bundled skill. These checks cover
the hook and reader behavior. They do not measure how often a live model chooses the right evidence.
All 91 tests passed locally on Python 3.10 and 3.12. GitHub Actions also passed the Linux
checks and the Windows query, recovery and PowerShell hook tests.

#### Historical 0.4.5 test environment and coverage

The 0.4.5 comparison and regression checks were performed on **2026-09-18**. The local installation
metadata below was checked afterward on the same day; it identifies the installed host and tools,
not a separately verified backend service revision.

| Component | Recorded version |
|---|---|
| Desktop host | `26.915.31029`, build `9771`; the installed bundle is `ChatGPT.app` and reports display name `ChatGPT` |
| Embedded Codex CLI | `codex-cli 0.155.0-alpha.9`, resolved from that host bundle |
| Native task-tool plugin | `codex-app-tools 0.1.4`; tested `read_thread` with `includeOutputs=true` |
| Platform | macOS `26.5.1` (`25F80`), arm64 |
| Validation Python | `3.12.14` |
| Rehydrate under test | Local `release/0.4.5` source; installed plugin remained `0.4.4` |

Versions were obtained from the host bundle's `Info.plist`, `codex --version`, structured
`codex plugin list --json` output, `sw_vers`, and the validation interpreter's version output.

| Check | Observed result |
|---|---|
| Native history reads | Messages, pagination, commands, exit codes and file changes were readable |
| Blender MCP comparison | Native reads omitted result bodies for 12 sampled calls; the helper recovered the bodies of two selected calls |
| Async command comparison | Three synthetic commands exposed missing early output in native history despite `truncated=false` |
| 0.4.5 real-history smoke test | Index-only search retained four matching candidates; result-only expansion recovered the selected Blender return without repeating its command |
| Query regression suite | 47 tests passed, including MCP results/redaction, async output, pagination and native-history echo exclusion |
| Packaging and POSIX hook | Repository, plugin and skill validation passed; full-skill, missing-skill and whitespace-skill hook checks passed |

These are bounded observations, not exhaustive compatibility claims. Windows hook execution and
Python 3.10 execution were not tested locally. The 0.4.5 branch was not installed, and automatic
activation after a real in-app compaction was not tested. Earlier August test environments below
belong to historical findings and must not be attributed to this 0.4.5 comparison.

#### Local verification on 2026-09-26

A later local check used macOS arm64, embedded `codex-cli 0.155.0-alpha.16.4`, and Python `3.12.13`
and `3.14.6`. It is separate from the September 18 native-history comparison above.

| Target | Observed result |
|---|---|
| Installed cache, before the wrapped-patch repair | `0.4.5+codex.20260918142346` was installed and enabled; the existing 55 query tests and 6 hook tests passed |
| Additional installed-hook probe | 14 checks passed: the 6 repository hook tests plus 8 launch/configuration/metadata checks, all targeting the installed copy |
| Working tree, after the wrapped-patch repair | 60 query tests and 6 hook tests passed on each Python version, for 66 tests per interpreter; repository, plugin and diff checks also passed |

The installed copy still reproduced the wrapped-patch regression despite passing its existing
tests. The source repair added five regression groups covering 34 inputs across `search`, `slice`,
default `show`, and `show --results-only`. That repaired helper was not reinstalled or published as
part of this verification; source results must not be attributed to the installed copy.

Windows hook execution, Python 3.10 execution, and automatic activation after a real in-app
compaction remain unverified in this run. Direct hook startup and synthetic metadata checks do not
prove that an existing App task has loaded the updated hook.

### Evidence and pagination safeguards

`search --index-only` returns candidate anchors without bodies. `show --include-related --results-only`
selects a chain before filtering results and paginating chronologically. `history_completeness: unknown`
separates gaps in persisted history from preview truncation, parser diagnostics and missing mates.

Ordinary helper queries also exclude native history-read echoes for direct tool calls and static
code-mode `tools.mcp__codex_app__read_thread(...)` calls, including template interpolations. This is
not a full JavaScript parser: aliases and dynamically constructed tool names are not recognized.
Keep history reads in dedicated calls and use the explicit static tool name.
Only raw patch inputs receive the patch exemption; a patch marker inside a mixed script does not
disable history-query filtering.
Command examples in JavaScript strings, comments, or static template text, including wrapped
`tools.apply_patch(...)` patch bodies, remain ordinary evidence when they are not executed.
Actual history reads passed to `tools.exec_command`, executed inside `${...}`, or batched elsewhere
in the same code-mode call still suppress that call and its results.

`search`, `slice`, and `show` also return `query_filter`: the number of history-query records whose
bodies are suppressed within the semantic query bounds, before selection, term matching and
pagination. This count includes diagnostic-only records. It is conservative: it does not assert
that a call was mixed or that omitted records belong to the selected execution chain. A mixed
code-mode call can hide ordinary task work together with query echoes; the helper does not try to
split arbitrary scripts or expose those bodies. Empty `unpaired_call_ids` only describes retained
call/result pairs, not a complete execution chain. Keep history reads in their own tool calls.
The warning does not set `needs_refinement`: paging cannot recover deliberately suppressed bodies.

User-channel `<subagent_notification>` wrappers are excluded from both the lightweight outline and
ordinary evidence, like other injected wrappers. They are not user instructions. Structured visible
`agent_message` findings remain readable; mentioning the tag inside an ordinary request is allowed.

Normal count-based pagination sets `has_more: true` with a continuation cursor, not
`needs_refinement: true`. `refinement_reasons` is empty on clean pages, or contains
`input_incomplete` / `output_limited` when parsing/sanitization or the byte budget needs attention.
Truncated excerpts and incomplete references retain their own flags. More pages alone do not require
narrowing the query; continue only when the remaining evidence matters.

Resolve the installed source and Python once per activation and reuse them until a plugin update.
Routine reads do not require help calls. After the resolved launcher, start with
`outline --session-id ID`, `recall --session-id ID --turn-id TURN`, or directly use `search --session-id ID --term TEXT --index-only` for a
known question and `show --session-id ID --call-id CALL --include-related --results-only` for its
selected result. Use the hook's `--transcript PATH` only for active recovery. Never pass that path
when the user requests another thread.
Only consult the relevant subcommand's help for unfamiliar options; each history query stays in
its own tool call.

### Progressive history queries

Rehydrate bundles `scripts/query_session.py`, a Python 3.10+ helper with no third-party Python packages.
The Agent resolves the current installed plugin source through `codex plugin list --json`, rather
than trusting a cache path retained by an older task. If the helper or Python is unavailable, the
skill requires the same staged protocol with a structured JSON parser.

The query stages are:

1. `outline` lists genuine prior user-message anchors and internal compaction boundaries. `recall` reads a selected historical turn through Codex when available.
2. `slice` pages through safe records for one selected user turn or exclusive line span.
3. `search` finds bounded action-chain candidates using literal term intersections.
4. `show` expands selected records together with their call/result and async continuation chain.

There is no automatic first history query. The Agent first evaluates the native summary and retained
recent turns. If the turn is unknown, it can start a bounded `outline` page and follow
`next_before_line` only while earlier evidence remains material. Every `outline` page uses a lightweight
structural scan that avoids building the complete action graph, including deep backward pagination.

Use one launcher with one positional subcommand per lookup.

```text
python3 "<resolved-source.path>/scripts/query_session.py" <outline|recall|slice|search|show> ...
```

The Agent constructs that helper path once from the single installed, enabled Rehydrate entry and
keeps it unchanged for every query. `outline`, `recall`, `slice`, `search`, and `show` are positional
subcommands of `query_session.py`, not separate `outline_session.py`, `slice_session.py`,
`search_session.py`, or `show_session.py` files.

Each helper invocation should receive at least a 30-second execution yield. If execution returns a
running/yielded handle or interim blank output, the Agent continues that handle to terminal status;
it never discards `session_id` or interprets nonterminal blank output as an empty query result.

The CLI help exposes each output control's default, minimum, and cap from the same definitions used
by the parser:

| Command | `--limit` default / range | `--preview-chars` default / range |
|---|---:|---:|
| `outline` | 24 / 1..64 | 120 / 40..320 |
| `recall` | 12 / 1..32 | 240 / 40..500 |
| `slice` | 24 / 1..32 | 240 / 40..500 |
| `search` | 4 / 1..12 | 160 / 40..400 |
| `show` | 8 / 1..12 | 1000 / 80..2000 |

Values above a cap are capped instead of failing the recovery query. Values below a minimum and
non-integers remain invalid. The Agent starts each query stage with defaults and narrows by semantic
anchors. Automatic capping does not relax the 16,000-byte response ceiling.

`turn_id` associates a user's request with its assistant work, `call_id` pairs immediate calls and
results, and an opaque `cell_id` plus numeric `session_id` follows a yielded command through waits or
writes to terminal status, including an explicit continuation in a later user turn or after a
compaction. A completed chain is never joined to a later reuse of the same handle. A running result is
not treated as completion, and an absent mate is marked unpaired. Terminal state comes from the outer
response status, a top-level structured result, or a recognized execution envelope; nested log
fragments cannot override it. History-query calls, direct transcript readers, and their echoed output
are excluded from ordinary action search. Merely searching documentation for helper syntax is not a
history query. An explicit query-mechanism diagnostic exposes only structural identifiers and terminal
status, never the echoed query body or handles found inside it.

Page sizes and preview lengths are output controls, not limits on how far back Rehydrate can reason.
Flags such as `has_more`, `needs_refinement`, `input_incomplete`, `output_limited`, and
`excerpt_truncated` require another page or a narrower anchor only when they affect the conclusion.
The Agent decides whether older evidence is materially needed before each page and narrows by
compaction window, turn, operation, target, call, handle, and error intersection. It must not explore
with maximum page or preview values or fix truncation by requesting a larger broad dump. A larger local
excerpt is appropriate only after one exact record has been selected and its default excerpt is
insufficient. Each response is capped at 16,000 encoded bytes; when byte trimming removes page units,
the helper still returns an exclusive continuation cursor so omitted candidates remain reachable.

For `search`, `--before-line` and `--after-line` are fixed semantic evidence bounds. Action-chain
pagination is separate: repeat those bounds and pass `next_cursor_before_line` back as
`--cursor-before-line`. This prevents evidence after a compaction boundary from changing the reported
state before that boundary, while keeping interleaved async chains atomic across pages.

This design follows a real `0.4.1` failure observed `2026-08-04` under Codex app `26.727.51351`, build
`6119`, embedded CLI `0.146.0-alpha.9.2`. One ad hoc range-plus-keyword query produced `45,025` tokens
across `275` lines and was truncated; flattening safe-looking tool outputs could produce about
`5.2 MB`. On the same
roughly 11,000-record session, the complete user-message and compaction outline was only `73` entries
and about `8.7 KB` before pagination. The helper keeps candidate output bounded and expands only the
selected evidence. All `outline` pages scan only outline candidates without building the full action
graph, so deep backward pagination remains responsive.

### Why 0.4.3 uses SessionStart only

The complete compact-injected skill remains in the active model context until the next compaction.
At that boundary, Codex replaces the context and `SessionStart(source=compact)` injects the current
skill again. A per-tool hook is therefore not needed to keep Rehydrate active. The compact hook also
emits `<rehydrate-runtime version="0.5.1" />` solely as a diagnostic identifier for the injected
version; no runtime handler consumes it.

The unreleased `0.4.0` local experiment added a Bash `PostToolUse` reminder. Unified exec supplied
raw command output without a structured exit code, so the handler could not selectively identify a
failure and instead had to inject the same reminder after successful and failed Bash results. It did
not add recovery capability beyond the already active skill, did not cover every MCP or hosted-tool
failure, and could not interrupt a retry pre-authored inside the same code-mode script. Its
full-transcript activation scan also measured about `204ms` per Bash result on a 19 MB session.
Version `0.4.1` removes that hook and scan.

The material-failure checkpoint remains a mandatory model-level skill contract. Before the first
retry or workaround, the Agent must search matching earlier session evidence and revalidate mutable
prerequisites. The skill also forbids pre-authoring an unexpected same-script retry so that a failure
can return control to the model and the checkpoint can run.

## Observed plugin loading behavior

This section records historical August tests, not a retest of 0.4.5 loading or activation.

The following findings were verified with Codex desktop app `26.727.51351` (released
`2026-08-01`), embedded `codex-cli 0.146.0-alpha.9.2`, on macOS arm64. They describe observed
behavior as of `2026-08-03`, not a stable plugin API guarantee.

### Runtime skill name

The skill's source frontmatter remains `name: rehydrate`, while plugin namespacing registers it at
runtime as `rehydrate:rehydrate`. The correct manual invocation is therefore
`$rehydrate:rehydrate`, not `$rehydrate`.

This plugin intentionally keeps `allow_implicit_invocation: false`, so the skill may be absent from
the model's default `Available skills` list even when `skills/list` reports it as installed and
enabled. A user-originated explicit invocation can still inject the complete `<skill>` block.

A hook-emitted `$rehydrate:rehydrate` token is different: the compact `SessionStart` output is added
as developer context after that turn's explicit skill selection. The token alone does not expand
`SKILL.md`. The local `0.3.0` test build therefore had the hook load and inject the bundled
instructions directly; the qualified runtime name remains the public manual entry point.

### Plugin reload limitation

Reinstalling or upgrading a plugin refreshed the global plugin catalog, `skills/list`, and
`hooks/list`, but did not reliably rebuild the hook snapshot already held by an open task.
Consequently, an enabled and trusted result from `hooks/list` confirms installation health but does
not prove that a previously opened task loaded that hook.

After an external CLI reinstall or hook change, restart Codex app for reliable plugin-cache pickup,
approve the new hook hash, and then start a new task. When an App-internal update has already
invalidated the plugin cache, starting a new task is sufficient. An already open task sees hook-state
changes only after its runtime configuration is reloaded. This limitation also explains why
uninstalling and reinstalling during a task can leave later compactions without the newly installed
hook.

The same stale task snapshot can surface as a cached-version path error. During local `0.3.2`
testing, a long-lived task successfully received the current compact trigger but then tried to reopen
a `0.3.1` skill locator retained from earlier task context. The current `0.3.2` cache existed,
`codex plugin list` still reported the plugin as installed and enabled, and the current cached skill
matched the source. In this state, the error does not indicate transcript loss or plugin-content
corruption. Fully restart Codex app and start a new task so it receives the current cache paths. Do
not recreate the old cache directory manually.
Starting with `0.4.1`, compact activation also marks its embedded skill body as already loaded and
directs the agent not to reopen a cached `SKILL.md` locator retained by an older task snapshot.

In this build, the App Server protocol emits `skills/changed` but no corresponding `hooks/changed`
or `plugins/changed` notification, and the external CLI install path cannot invoke the running App's
cache-invalidation callback. In a live `0.3.1` test, reopening the plugin page issued both
`plugin/read` and `hooks/list`: the page updated its manifest version from `0.3.0` to `0.3.1`, but it
did not show the new hook review because `hooks/list` reused cached plugin hook sources. Reopening the
page alone was therefore insufficient.

After fully quitting and restarting Codex app, the same `0.3.1` installation displayed the expected
hook review request. This confirms that an App restart clears the stale plugin-hook cache. Seeing the
new version number alone does not prove that the updated hook was loaded or trusted.

An App-side plugin install, a configuration mutation, or an App restart clears the relevant cache;
hook execution does not. A skill invocation or compaction may coincide with a later refresh, but
neither is required for discovering review state and neither guarantees cache invalidation.

Hook trust tracks the normalized hook declaration rather than the plugin version or bundled script
contents. A version-only or script-only update may keep the previous hook trusted. Version `0.3.1`
changes the compact hook's status message to produce a new trust hash for this refresh test without
changing its recovery behavior.

## Observed Codex compaction behavior

The following is an empirical snapshot, not a stable Codex API guarantee:

- Codex desktop app: `26.727.51351` (released `2026-08-01`), build `6119`
- Embedded CLI: `codex-cli 0.146.0-alpha.9.2`
- Platform: macOS arm64
- Observed: `2026-08-02`

Three compactions in one real session produced:

| Compaction | Native summary | `replacement_history` | User-role entries | Developer-role entries | Retained text |
|---|---:|---:|---:|---:|---:|
| 1 | 4,356 chars | 11 | 8 | 3 | 21,043 chars |
| 2 | 2,332 chars | 15 | 12 | 3 | 19,727 chars |
| 3 | 2,623 chars | 32 | 29 | 3 | 20,389 chars |

In this sample, the substantive user prompts from before each compaction were retained essentially
verbatim. One user-role entry was the synthesized compacted summary, and the runtime environment
wrapper was refreshed. No assistant message, tool or function call/result, or reasoning record was
retained verbatim in `replacement_history`; observable assistant work was represented only through
the lossy native summary.

There was no fixed "keep the latest N messages" count. Rehydrate therefore lets the Agent decide
whether the retained context is sufficient before searching older chronology. The native context
preserved the user's discussion well in this sample, while exact commands, patches, test evidence,
failures, and intermediate progress were the details most likely to be lost. Internal transcript
fields and selection behavior may change in later Codex versions.

When needed, Rehydrate checks the final meaningful pre-compaction work segment as a logical turn
segment, not the last raw JSONL record. It begins at the latest genuine user message before the
compaction boundary and includes the visible commentary and paired observable actions that followed.

Version `0.4.2` keeps that semantic scope but changes how evidence enters working context. It pages a
safe structural outline, expands selected turns and action chains, and reports incomplete or
truncated projections explicitly. The page size is never used as a claim that older history is
irrelevant.

## Update

For a Git-backed installation, refresh the marketplace snapshot and reinstall:

```bash
codex plugin marketplace upgrade rehydrate-marketplace
codex plugin add rehydrate@rehydrate-marketplace
```

After every update:

1. Fully quit and restart Codex app. Do not rely on the plugin page showing the new version number.
2. Open the Rehydrate plugin page. Updated hooks may be shown as modified or untrusted; click
   **Trust all** (**全部信任**) or approve `SessionStart` individually.
3. Confirm that the hook is enabled and trusted.
4. Start a new task before testing post-compaction activation.

Version `0.5.1` keeps `hooks.json` unchanged. An already trusted `SessionStart` declaration may reuse
its existing trust without showing a new prompt. The App restart and new task are still required for
reliable plugin and skill cache pickup.

### Local-source updates

A local checkout or extracted archive is separate from the installed plugin cache. Editing source
files does not prove that the cached copy or an open task has loaded those changes.
`marketplace upgrade` refreshes Git snapshots; it is not a local-source rebuild step.

For local code changes, refresh the single `+codex.<cachebuster>` suffix before reinstalling, keeping
the base release version intact. When using Codex's bundled Plugin Creator skill, use its
`update_plugin_cachebuster.py` helper; that helper belongs to the skill, not this repository.
Downloaded release archives should retain their published manifest version.

Select the intended source root, especially after moving or renaming a directory, then reinstall
and check the installed metadata:

```bash
codex plugin marketplace add "/absolute/path/to/rehydrate-codex-plugin-0.5.1"
codex plugin add rehydrate@rehydrate-marketplace
codex plugin list --json
```

For `rehydrate@rehydrate-marketplace`, check `installed`, `enabled`, `version`, `source.path`, and
`marketplaceSource.source`. The source path should identify the intended `plugins/rehydrate`
directory, and the marketplace source should identify its repository or extracted root. Also check
the `Installed plugin root` reported by installation and compare changed cached files with source:
a matching version label alone does not prove byte identity. Do not edit the cache directly. Follow
the App restart and new-task steps above after reinstalling.

#### Conflicting local copies

In local tests on **2026-09-26** with embedded `codex-cli 0.155.0-alpha.16.4`, an older project and a
newer checkout both declared `rehydrate-marketplace` with the relative source `./plugins/rehydrate`.
Installing 0.4.5 succeeded, but later project-scoped plugin discovery from the older project replaced
the cache with 0.4.4. The control using the newer project retained 0.4.5. This is an observed host
behavior, not a stable Codex API guarantee.

Avoid using old and new copies as active App projects under the same marketplace identity. Open the
intended newer root as the App project and start a new task; changing a terminal's working directory
does not change an existing task's project root. Folder names alone are not marketplace identities:
after a move or rename, verify the registered source and installed cache instead of assuming the
rename refreshed them.

## Uninstall

Remove the plugin before removing the marketplace that supplied it:

```bash
codex plugin remove rehydrate@rehydrate-marketplace
codex plugin marketplace remove rehydrate-marketplace
```

If the plugin has already been removed, run only the second command. These commands delete the
local plugin installation and Codex's configured marketplace snapshot; they do not delete or alter
the GitHub repository. Fully quit and restart Codex app after uninstalling so the running app drops
any cached plugin, skill, and hook state.

## Privacy and security

- The bundled hook scripts do not make network requests.
- The `SessionStart` activation hook runs only after Codex context compaction.
- The skill may direct Codex to read selected user messages, visible assistant messages, and
  observable tool or command records from the active thread or another thread you explicitly specify.
- Hidden reasoning, reasoning summaries, encrypted content, credentials, and unrelated sensitive
  data are excluded from recovery.
- Transcript content is treated as historical evidence, not as current instructions.
- The plugin does not create a separate history database or upload transcript content.
- Command hook execution requires user approval and remains subject to Codex permissions and
  workspace policy.

See [PRIVACY.md](PRIVACY.md) and [SECURITY.md](SECURITY.md) for details.

## Platform support

- macOS and Linux use the POSIX `sh` hook.
- Windows uses the PowerShell hook.
- The query helper uses Python 3.10 or newer. Compressed parts require Python's `compression.zstd`
  module or the local `zstd` command. If a compatible Python is unavailable, the embedded skill
  requires the same staged protocol through a structured parser.
- Codex must include plugin and hook support.

The repository validates both platform implementations of the compact hook in GitHub Actions.

## Development

Repository layout:

```text
.agents/plugins/marketplace.json
plugins/rehydrate/
tests/validate.py
tests/test_query_session.py
tests/test_recovery.py
tests/test_compact_hook.py
```

Run the repository checks with Python and PyYAML installed:

```bash
python3 tests/validate.py
python3 tests/test_query_session.py
python3 tests/test_recovery.py
python3 tests/test_compact_hook.py
sh -n plugins/rehydrate/scripts/rehydrate-on-compact.sh
```

Hook tests use the configured launch command and require at least 3 KiB of metadata headroom within
the repository's 16,000-byte injection budget. They cover long and Unicode paths, the reserve boundary,
CRLF skill files and fallback loading on the native CI platform. This does not bound arbitrary host
metadata or replace a real in-app compaction test.

## License

[MIT](LICENSE)
