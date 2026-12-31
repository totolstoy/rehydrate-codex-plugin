# Changelog

All notable changes to this project are documented in this file.

## Unreleased

## 0.5.1 - 2026-12-31

- Look up one other thread on explicit request by UUID or `codex://threads/<UUID>` link. All five
  commands can include its latest window, even without a compaction. Check the local rollout
  identity before reading and report the selected thread ID.
- Use stable Codex pages for the latest or a specified turn in that thread. Keep the same target
  and scope on JSONL fallback. Retain local search, tool results and explicit `--reader jsonl`.
- Follow verified `history_base` links across paginated rollouts, including older `.jsonl.zst`
  files. Use the enclosing turn ID for replies and tool outputs that have their own invocation IDs.
  Skip processing other turns' result bodies when reading a selected turn.
- Match tool names in ordinary searches so subagent calls can be located even when their
  inputs omit the tool name. Preserve the parent thread's saved temporary execution results.
- Keep implicit invocation disabled and the compact-only `SessionStart` hook unchanged. Automatic
  recovery and failure checks remain limited to earlier windows of the active thread.

## 0.5.0 - 2026-12-20

- Restrict automatic recovery to earlier windows, including failure checks. Expose the exclusive
  cutoff and a manual `--scope all` compatibility option. Handle window resets without a summary.
- Add `recall --turn-id` via stable Codex App Server pages with a bounded JSONL fallback.
- Search for earlier successful commands by operation and target, then verify results and rollbacks.
- Read missing result fragments by overlap, offset, range or tail after redaction. Skip unrelated
  output bodies on these reads. Reuse action components when expanding related results.
- Add `outline --windows` and compact the injected and fallback instructions for both platforms.
- Keep local evidence reads available when the native adapter is missing. Reject ambiguous call
  pairs and quoted log exit codes when selecting working methods.

## 0.4.5 - 2026-09-26

- Restrict patch exemptions to raw patch inputs so mixed history-reader calls still suppress echoes.
- Preserve wrapped patch and documentation evidence by ignoring command examples in JavaScript
  literals/comments, while still filtering history queries executed inside template expressions.
- Condense the injected skill without changing hook configuration; reserve at least 3 KiB for
  SessionStart metadata and test direct hook startup, long/Unicode paths and CRLF skill files.

- Exclude injected subagent-notification wrappers from genuine user anchors and evidence while
  preserving ordinary tag mentions and structured visible subagent findings.
- Separate count-based pagination from refinement, with explicit input/byte-limit reasons.
- Document direct query examples and reuse per-activation discovery without routine help probes.

- Expose scope-bounded history-query suppression counts in search, slice and show, including
  possible collateral loss of task evidence from mixed calls. Keep query bodies private and
  distinguish retained call/result pairing from execution-chain completeness.

- Route ordinary recall through available native history tools; retain direct helper reads for MCP
  results, full async output and exact evidence. No native-tool dependency or automatic reinstall.
- Add opt-in `search --index-only` and `show --results-only` to reduce repeated body output while
  preserving anchors, safe projections, related-chain selection and chronological result pagination.
- Keep the first material-failure history lookup mandatory regardless of remembered old decisions.
  Prefer the failed-call boundary so attempts since activation remain in scope; expand relevant
  candidates only and reuse same-key lookups while their conclusions remain valid.
- Report unknown history completeness independently of excerpt truncation and execution status.
- Exclude native history-reader echoes from ordinary evidence, including static code-mode calls in
  mixed scripts and template interpolations, while preserving quoted documentation examples.
- Add regression cases for index pagination, MCP results/redaction, missing results and early async
  output. Update both compact-hook fallback paths with the same recovery policy.

## 0.4.4 - 2026-08-10

- Use the native compacted summary and retained recent turns without querying them again; let the Agent
  continue backward when the most recent meaningful segment is relevant but insufficient.
- Make every `outline` page use a lightweight structural scan, and require running/yielded queries to
  continue to terminal status so interim blank output cannot masquerade as an empty result.

## 0.4.3 - 2026-08-08

- Fix the Agent-facing query contract to use one immutable `scripts/query_session.py` launcher with
  `outline`, `slice`, `search`, or `show` as positional subcommands, and explicitly forbid probing
  derived `*_session.py` filenames.
- Define `--limit` and `--preview-chars` defaults, minimums, and caps once, then expose the same
  values in top-level and subcommand help so callers no longer need to guess numeric contracts.
- Cap above-maximum output controls instead of rejecting the recovery query, while continuing to
  reject below-minimum and non-integer values and retaining the 16,000-byte response ceiling.
- Add regression coverage for the single launcher, discoverable contracts, high-value capping, and
  unchanged fail-closed lower/type validation on both the full skill and hook fallback paths.

## 0.4.2 - 2026-08-04

- Add a dependency-free, read-only `query_session.py` helper that produces bounded JSON projections
  instead of relying on ad hoc whole-transcript `jq` and `rg` output.
- Recover history progressively through `outline`, `slice`, `search`, and `show`: index candidates,
  select exact anchors, expand related evidence, and refine only when the current evidence is
  incomplete.
- Correlate genuine user turns with `turn_id`, immediate tool pairs with `call_id`, and yielded
  commands with opaque `cell_id` and numeric `session_id` handles across later turns and explicit
  cross-compaction continuations through terminal status, without joining completed handle reuse.
- Deduplicate structurally mirrored visible messages in a linear pass only inside the same compaction
  window, preserve distinct repeated messages, and require an uninterrupted structural relationship
  before treating a fallback compaction event as a boundary mirror.
- Keep `show` selectors stable across continuation pages, exclude compact wrappers and history-query
  echoes, distinguish fixed search bounds from `--cursor-before-line` pagination, and derive terminal
  state only from outer response status, top-level structured results, or recognized execution
  envelopes rather than nested log fragments.
- Bound every helper response to 16,000 encoded bytes, center excerpts on literal intersections,
  preserve continuation cursors after count or byte trimming, expose incomplete-state flags, and
  require narrower anchors instead of larger broad output after truncation.
- Fail closed on hidden or unknown content blocks and filter reasoning, encrypted blocks, developer
  wrappers, nested `replacement_history`, structured secrets, headers, and CLI credential options
  before matching or output. Query-mechanism diagnostics retain only structure and status, never an
  echoed query body.
- Isolate direct POSIX and PowerShell transcript readers as query mechanisms while keeping ordinary
  project JSONL searches and source/documentation searches available as evidence.
- Resolve the current helper source through `codex plugin list --json` rather than a stale cached skill
  locator, with the existing structured-parser workflow as a fallback when Python is unavailable.
- Keep `hooks.json` unchanged, so this local update does not create a new hook trust identity.

## 0.4.1 - 2026-08-03

- Add a mandatory recovery checkpoint after a material command or tool failure, before the first
  retry or workaround.
- Match earlier evidence by operation, tool, target, command, and stable error fragments, then follow
  prior failures through to the most recent verified success.
- Require the persisted-session lookup even when the summary suggests an obvious fix, while caching
  conclusions by operation, target, and error signature to avoid repeated scans.
- Revalidate mutable prerequisites before reusing an earlier fix, and exclude only expected,
  accepted negative probe branches whose interpretation and next step are predefined.
- Mark the complete compact-injected skill body as already loaded so an agent does not reopen a
  stale cached `SKILL.md` locator after an update, and document that this error does not imply
  transcript loss or plugin-content corruption.
- Before the whole-session pass, inspect the final meaningful pre-compaction work segment from the
  latest genuine user request or correction through visible assistant work at the compact boundary.
- Exclude synthesized summaries, hook and environment wrappers, lifecycle telemetry, empty records,
  and nested `replacement_history` from that segment, and never let it replace whole-session recovery.
- Require unexpected failures to return control to the model before a retry or workaround instead of
  pre-authoring an automatic fallback inside the same code-mode script.
- Remove the unreleased `0.4.0` experimental `PostToolUse` hook and its per-Bash transcript scan;
  rely on the compact-injected skill, which remains active until the next compaction and is then
  injected again.
- Emit a compact `0.4.1` runtime marker only for diagnosing which SessionStart version activated.

## 0.3.1 - 2026-08-02

- Correct the plugin-qualified runtime skill name to `$rehydrate:rehydrate` while keeping the
  source frontmatter name `rehydrate`.
- Replace the ineffective hook-emitted invocation token with direct injection of the complete
  bundled skill instructions, without exposing the installation path.
- Keep a minimal recovery policy as a fallback if the bundled skill cannot be loaded.
- Document the current-task plugin hot-reload limitation and the distinction between plugin
  registration names and source skill names, verified with Codex app `26.727.51351` and embedded
  `codex-cli 0.146.0-alpha.9.2`.
- Change the compact hook status message so the normalized hook identity receives a new trust hash.
- Verify that an external CLI update can refresh the displayed manifest version while leaving the
  hook review state stale, even after the plugin page issues fresh `plugin/read` and `hooks/list`
  requests.
- Document that this App protocol has no hook or plugin change notification, external CLI installs
  cannot invalidate the running App cache, and hook invocation is unrelated to review discovery.
- Confirm that fully restarting Codex app surfaces the pending hook review, and require restart,
  explicit hook trust, and a new task after every plugin update.
- Document the complete uninstall sequence for the public Git marketplace, including removal of the
  installed plugin before its marketplace and a full Codex app restart afterward.

## 0.2.1 - 2026-08-02

- Use Codex's native compacted summary as a baseline without creating a sidecar task-state file.
- Recover the relevant chronology across the whole session, including the user's initial goal,
  later discussion, corrections, accepted decisions, and scope changes.
- Prioritize observable assistant actions such as commentary, tool calls and results, commands,
  patches, tests, failures, rollbacks, and incomplete work.
- Distinguish planned, attempted, executed, and verified work, and exclude hidden reasoning,
  reasoning summaries, encrypted content, credentials, and unrelated sensitive data.
- Allow autonomous targeted lookups during execution whenever prior evidence could change the next
  command, target, retry, rollback, consequential external action, or completion judgment.
- Document version-specific observations from three real Codex context compactions.
- Document that the Codex app may require users to enable the plugin hook manually.

## 0.2.0 - 2026-08-02

- Disable implicit skill invocation before context compaction.
- Explicitly invoke `$rehydrate` from the compact-only `SessionStart` hook.
- Document and test the post-compaction-only automatic activation boundary.

## 0.1.0 - 2026-08-02

- Add context recovery after Codex context compaction.
- Maintain an active task state across referential follow-up requests.
- Selectively consult the exact current session transcript when context is missing.
- Support POSIX shell and Windows PowerShell `SessionStart` hooks.
- Add public Git marketplace and offline ZIP distribution.
