# sessionmd

Read your **Codex, Antigravity CLI, and Pi** conversations as ordinary, project-local Markdown. `sessionmd` backfills retained native logs, then updates one file per session as new messages are persisted. No agent hooks, API keys, network service, or model calls.

## Install from source

On macOS or Linux, use Python 3.10+ and [uv](https://docs.astral.sh/uv/) to install directly from GitHub.

```sh
uv tool install git+https://github.com/phyjswang/sessionmd
sessionmd --help
```

If you already cloned the repository or unpacked its ZIP, run these commands **in the folder containing `pyproject.toml`**.

```sh
uv tool install .
sessionmd --help
```

If the shell can't find `sessionmd`, run `uv tool update-shell` and open a new terminal. If you already use pipx, `pipx install .` is an alternative. Installation and updates may require network access; exporting sessions works offline.

### Update sessionmd

For a uv tool installation, run this from any directory (no project initialization needed):

```sh
sessionmd update
```

This is shorthand for `uv tool upgrade sessionmd`; use that command directly if your installed version predates `update`. It updates uv’s copy from its original install source, not your project’s archives. With the GitHub install command above, that means the latest commit on the default branch, even when the package version stays the same. For a pipx installation, use `pipx upgrade sessionmd` instead.

If you installed with `uv tool install .` from a local copy, you can switch that installation to GitHub once, then use the upgrade command above for future updates.

```sh
uv tool install --force git+https://github.com/phyjswang/sessionmd
```

Running watchers keep using the old code. After updating, run this in each project with a detached watcher:

```sh
sessionmd restart --detach
```

`restart` stops the project's detached watcher (if any), then starts a new watcher. No separate `sync` is needed: the new watcher backfills on startup. Supply any watch flags you want to keep, such as `--agent pi` or `--poll-only`; the old flags are not inherited. With `--detach`, the command confirms startup, not completion of the backfill. Without it, the new watcher runs in the foreground. If the old watcher is in the foreground, press Ctrl-C in its terminal first.

## Use it in a project

Switch to the project whose conversations you want to export, not the `sessionmd` source folder:

```sh
cd ~/research/my-project
sessionmd init                    # use --output sessions for viewers that hide dot-folders
sessionmd sync --dry-run          # optional: inspect counts without writing
sessionmd watch --detach          # backfill and follow new sessions
sessionmd status --verbose        # worker, native stores, and scan issues; no dialogue
```

When you're finished watching, run `sessionmd stop` in that project. Its Markdown files stay in place.

Use `sessionmd sync` for a one-shot export, `sync --agent pi` for one provider, or `watch` in the foreground (Ctrl-C to stop). `watch --poll-only --poll-interval 5` is useful for remote/network filesystems with unreliable notifications. The default reconciliation interval is 30 seconds. A worker holds the project writer lock; stop it before a separate non-dry `sync`. A sync with per-source errors still processes the other sessions and exits nonzero.

```
.sessions/
  codex/2026-01-02--derive-the-energy--thread.md
  pi/…
  antigravity/…
  .sessionmd/config.json
  .sessionmd/state.json
```

The creation date (`undated` if absent), first user prompt slug, and native ID determine the initial filename. Unsafe/long IDs use a SHA-256 digest. The private manifest keeps that filename across title changes, moves and resumes. A generated file may overwrite manual edits: keep annotations elsewhere. Deleting a source does **not** delete its archive.

## Native formats and verification

Checked on macOS, 2026-11-29. Native formats are not stable APIs. A binary being installed does not establish that it wrote every local history.

| Provider | Evidence | What is exported |
|---|---|---|
| Codex | `codex-cli 0.172.0` installed; local rollout headers `0.171.0` and `0.171.0-alpha.13.2` inspected (including VS Code origin). No new CLI conversation launched. | `session_meta.id/cwd`; completed `UserMessage`/`AgentMessage` items, legacy user/agent events, visible assistant response items and final completion fallback. Overlapping assistant representations are matched by text and occurrence within the turn; distinct visible replies are retained. Fork metadata retained, rollbacks labeled. Raw model-context **user** items and delegated subagents are not assumed human. Response-only histories may be incomplete. |
| Pi | `pi 1.7.0`, installed format docs and local version-3 JSONL verified. | Header ID/cwd, message tree, fork reference. Invisible entries preserve ancestry; alternate paths have explicit predecessor labels. Compaction summaries do not replace original messages. v2 tree layout accepted but not locally exercised; v1 and unknown versions rejected. |
| Antigravity CLI | `agy 1.5.19`; a disposable local conversation produced both `transcript_full.jsonl` and `transcript.jsonl`. Verified ordered user/planner records and ID join to **both** workspace sources, including committed WAL metadata. | Prefer full over short; never concatenate. Use explicit user requests and visible planner text, not thinking, tool output or additional metadata. Read `conversations/<id>.db` trajectory workspace (protobuf fields) and `conversation_summaries.db` workspace URIs. Distinct/unknown workspaces require explicit mapping. Child agents, IDE stores and opaque DB-only step payloads are not exported. |

Claude Code is **not supported or scanned** in this release. A fixture-tested prototype is available to [future contributors](CONTRIBUTING.md); it is not included in the installed CLI.

The adapter tests use invented conversations, including unrelated projects, late metadata and forks. No real histories are distributed. Only retained, attributable, readable dialogue can be recovered; an interrupted tool may not have persisted a reply. Unrecognized content blocks produce a session warning where identifiable.

## Final replies only

By default, `sync` and `watch` keep **user prompts and final assistant replies**. `--final-replies-only` makes that choice explicit. To include visible progress updates too, use `sessionmd sync --include-intermediate` or `sessionmd watch --detach --include-intermediate`. Neither mode includes hidden reasoning or tool traces.

This mode uses Codex's final-answer phase or completion message, Pi's `stopReason: "stop"`, and Antigravity's completed text response without tool calls. An interrupted turn or older log without a recognizable final reply can show just the prompt. Switching modes rewrites the **same Markdown files**, not the native histories. On upgrade, the next sync uses the quieter default even for unchanged native logs. To keep the previous behavior, pass `--include-intermediate`; you can restore intermediate replies as long as their source still exists. For a running watcher, stop it and start it again in the desired mode.

## Reply settings and timestamps

Assistant headings show the settings recorded for **that reply**, for example:

```md
## Assistant — Model: `example-model` — Thinking: `high`
```

Pi prefers the model reported by the response and the thinking level requested for that reply. If the requested level is absent, it uses the recorded provider effort. Older Pi replies fall back to setting changes on their own branch. Codex shows the model and reasoning effort from the turn context. Antigravity shows the planner step’s model and a separate level only if recorded. Missing fields are omitted, not inferred from model names or hidden reasoning. The next sync refreshes existing exports whose native logs are still available.

Run `sessionmd sync --timestamps` to add the recorded time, for example `## Assistant — 2026-01-02 03:04:12 UTC`. This refreshes existing exports **in place** as well as new ones; it does not require new messages. Times are shown to the second in UTC, in either reply view. A missing or invalid time is omitted. An archive whose native history is gone is left alone.

For a persistent preference in one project, set `"timestamps": true` in `<output>/.sessionmd/config.json`, then run `sync` or restart `watch`. `--timestamps` and `--no-timestamps` override this setting for a single sync or watcher, including `watch --detach`. Use `sync --dry-run --timestamps` to preview how many exports would change.

## Turn stats (Pi and Antigravity CLI)

Run `sessionmd sync --turn-stats` to add a line beneath each completed reply where the log supports it:

> Elapsed: 42s · Tokens: 18,240 in / 612 out · Tool calls: 3

Pi measures from the user message to the final model call’s end (or its saved entry time on older logs), following only that branch. Antigravity labels the interval **To final step**: its transcript records when the final planner step was created, not when it finished. Neither interval includes time spent reading the answer afterward.

Token counts sum recorded model calls, including tool-only calls. Input includes separately recorded cache reads and, for Pi, cache writes. If a call lacks usable input/output counts, the token pair is omitted rather than estimated. Tool calls count requests, not results; no arguments or tool output are shown. Intermediate messages and Codex exports stay unchanged.

Stats are off by default. Set `"turn_stats": true` in the project config to keep them, or pass `--turn-stats` / `--no-turn-stats` to `sync`, `watch`, or `restart`. Switching the setting refreshes existing exports in place when their native logs are available.

## Configuration and ownership

`--project PATH` wins; otherwise use the nearest configured ancestor, current Git worktree root, or current folder, in that order. `init` is repeatable. For a custom output directory it also creates a private `.sessionmd.json` locator in the project root. Run `init` **before** starting a worker. Edit `<output>/.sessionmd/config.json` and restart the watcher after changes:

```json
{
  "version": 1,
  "timestamps": false,
  "turn_stats": false,
  "history_roots": {"pi": ["/data/agent-sessions/pi"]},
  "exclude": ["independent-experiment"],
  "antigravity_projects": {"native-conversation-id": "/data/research/my-project"}
}
```

Overrides replace a provider's list. `[]` disables discovery for it. Use absolute directories (or `~` in history roots). Defaults:

- Codex: `sessions/` and `archived_sessions/` under `CODEX_HOME` or `~/.codex`.
- Pi: `PI_CODING_AGENT_SESSION_DIR`, otherwise `sessions/` under `PI_CODING_AGENT_DIR` or `~/.pi/agent`. For Pi's `--session-dir`, `sessionDir` setting, or alternate agent directory, configure the effective store explicitly.
- Antigravity: `~/.gemini/antigravity-cli` (the **home**, containing `brain/` and `conversations/`). Only a local `file:` workspace URI is accepted automatically. A tool's cwd or mention of a project in a prompt is not evidence. `status --verbose` identifies unmatched source paths for deliberate mapping (mapping an unrelated ambiguous ID to its own directory silences the error). A malformed metadata DB is an error, not permission to guess.

Matching uses canonical paths and directory components. Descendants qualify, similarly named siblings do not. Configured nested roots and explicit exclusions win. Configure them before backfill: changing ownership later won't erase previously exported private files. There is no global registry. Moved/deleted projects may no longer match their historical origin; don't substitute a basename.

## Privacy, reliability and troubleshooting

- Directories and files are created private (`0700` and `0600`, respectively). Keep project ancestors trusted and do not loosen permissions on existing files. Pick a new output directory or make an existing one private. Generated names cannot traverse directories; unsafe output links are rejected. An existing unrelated file is not silently adopted and overwritten.
- In a Git worktree, `init` adds an anchored pattern to Git's resolved local `info/exclude`, not tracked `.gitignore`. Initialization checks that Git actually ignores the output and custom locator, and fails if a higher-priority rule overrides the exclusion. Re-run `init` after changing ignore policy. This does **not** protect already tracked files, forced adds or backups. If you initialize Git later, run `sessionmd init` again. To share an ignore policy, deliberately add `/.sessions/` (or the configured path and `/.sessionmd.json`) to `.gitignore`.
- The runtime reads native stores without modifying them. For live SQLite WAL metadata it uses a disposable private snapshot of the DB + WAL; it never checkpoints the source. A nonempty rollback journal defers the read rather than risking attribution from uncommitted pages. A provider using persistent rollback journals may therefore remain unavailable; do not delete native journal files. WAL snapshots can require temporary disk space comparable to the active DB. The manifest also caches paths and origins of nonmatching sources to avoid reparsing them. Both manifest and archive are private: do not publish them. The CLI does not fetch remote images or execute Markdown; use a viewer you trust.
- Notifications coalesce for ~350 ms; periodic scans recover missed events. Fingerprints include device, inode, size, nanosecond modification and change times. Changed sessions are reread in full; unchanged output bytes and unchanged manifests are not rewritten. Status timestamps are the last *recorded* scan/success, not heartbeats. Read/write errors, malformed interior JSON and incomplete tails retain the prior export. Rewrites with fewer visible native messages are reported; edits within a message can still replace older wording. This is a reading archive, not revision history. On an interrupted first export, a private write-intent record allows sync to reclaim only the exact Markdown it wrote. If recovery reports a modified file, move it aside before retrying.
- `stop` requests shutdown with a per-worker token. It never signals an unverified PID. Kernel `flock` ownership ends even after a crash. Use a filesystem supporting POSIX locks and same-directory atomic rename. `--poll-only` fixes unreliable notifications, **not** broken shared-filesystem locks. Check the private `.sessionmd/worker.log` if detached startup fails.
- On SSH: install on the server, run `init` and `watch --detach` there, then open that folder via Remote SSH. There is no mirror or SSH client in sessionmd. Hosts may terminate user processes at logout/reboot; use approved tmux, a scheduler allocation or a permitted user service. On one Linux x86-64 host (Python 3.12, ext4), a detached watcher survived closure of its launching SSH session and exported a synthetic reply after reconnect. This verifies that host and filesystem, not reboot survival or other hosts’ logout policies.

## Reading math and links

Prose `\(…\)` and `\[…\]` become dollar-delimited Markdown math. Code fences, inline/indented code, common escaped delimiters, existing math and currency are protected. This is a conservative normalizer, not a complete CommonMark/TeX parser. Inline Markdown links (relative to the session's `cwd`, bare absolute paths, or local `file://` URIs) whose target exists within the project are rewritten as paths relative to the exported Markdown file (for example `notes/time-units.md` becomes `../../notes/time-units.md` from `.sessions/pi/`). Missing targets, external paths, fragments, and non-file URLs are preserved verbatim; in Antigravity message bodies, remaining local `file:///…` links outside the project still drop the `file://` prefix and stay absolute (such as `/home/matlab/notes/slide7.md`). No files are fetched or copied.

[Preview a generated example](docs/preview-example.md): an inline omega, a two-line aligned equation with a fraction, and a literal Python snippet. The example is checked byte-for-byte against the renderer and visually confirmed in Suzuri's Markdown preview; rendering in other viewers depends on their math engine and supported macros.

## Development

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv build
```

Tests use temporary homes, real synthetic JSONL/SQLite stores, Git repos/worktrees and subprocess watchers. They exercise append, replacement, restart, source loss, malformed records, event latency and polling. No native agent or credential is needed. For design and provenance see [upstream review](docs/upstream-reuse.md). MIT licensed; see [LICENSE](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md).
