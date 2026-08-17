---
id: PLAN-20260817-dynamic-copy-history
type: plan
status: completed
parent_prd: null
parent_issue: null
parent_spec: user-request-2026-08-17-dynamic-copy-history
owner_persona: codex
target_persona: codex
created: 2026-08-17
updated: 2026-08-17
---

# Dynamic Copy History Plan

## Linked Artifacts

- Product request: replace the hard-coded Copies preview with actual Switch captures.
- Prior UI plan: `docs/plans/PLAN-20260816-switch-desktop-ui.md`

## Goal

Show real captures in the native Home and Copies screens during the current app session, without changing document reconstruction, clipboard publishing, hotkeys, or capture behavior.

## Why It Is Hard-Coded Today

The two application processes have no communication path:

```mermaid
flowchart LR
    A["Python background process"] --> B["Real capture and clipboard publish"]
    B --> C["Only latest metadata in menu bar"]
    D["Native SwiftUI process"] --> E["CopyRecord.samples"]
```

- `switch/daemon.py` retains only `Daemon.last`, one reduced menu-bar record.
- `app/SwitchApp.swift` renders `CopyRecord.samples`, four compiled-in examples.
- The native process starts the Python process but discards its standard output, so no capture data can reach the window.

## Recommended Architecture

Use a private, one-way newline-delimited JSON pipe owned by the two processes:

```mermaid
flowchart LR
    A["Hotkey"] --> B["Existing process()"]
    B --> C["Existing publish()"]
    C --> D["Small capture event"]
    D -->|"private JSONL pipe"| E["Swift HistoryStore"]
    E --> F["Home + Copies screens"]
```

Why this approach:

- It does not poll, open a network port, or write copied text to disk.
- It cannot be read by another application; the pipe is inherited by the child process.
- It observes successful publishing after the fact and does not alter the processing or clipboard path.
- It is simpler and safer than XPC for a parent process that already launches its child.

## Product Decisions

- History is **session-only** and clears when Switch quits. This is the privacy-preserving default.
- Keep at most **50** records in memory; newest first.
- Send only the fields required by the UI:
  - event version and UUID;
  - capture time;
  - source filename/application;
  - destination profile (`document` or `spreadsheet`);
  - a whitespace-normalized excerpt capped at 180 characters;
  - character count, table count, rich/plain status, and warning count.
- Never send HTML, RTF, page images, source paths, or the full copied content to the UI.
- Add a row only after clipboard publishing succeeds and the output contains text.
- A plain-text fallback is still a real copy and appears with a degraded badge.
- Empty or failed attempts do not become copy-history rows; the existing status/menu bar continues to report them.
- Search and format filtering operate on the in-memory records.
- This phase displays history only. Re-copying an old item requires retaining full clipboard payloads and is explicitly out of scope.

## Execution Precondition

`package.py` currently contains unresolved merge markers and cannot be imported or executed. Resolve that unrelated conflict and run:

```bash
python3 -m py_compile package.py
```

Expected: exit 0. Do not begin the feature or modify packaging around the conflict until this precondition is satisfied.

## Execution Rules

- Follow tasks in order.
- Use TDD for every behavior change: run the named failing test before implementation.
- Do not modify `switch/pipeline.py`, `switch/clipboard.py`, `switch/capture.py`, `switch/emit.py`, or reconstruction modules.
- Emitting or decoding history must never make a capture fail.
- Run each task's verification before continuing.

## Test Strategy

### Primary risks

- A UI event blocks or breaks the hotkey/publish path.
- JSON chunks arrive split or contain several events and the Swift decoder loses records.
- Copied document content is accidentally persisted or over-shared.
- The UI shows stale samples, incorrect filters, duplicates, or an unbounded list.
- A malformed event crashes or clears the working history.

### Unit coverage

- Python event creation: correct fields, 180-character excerpt limit, whitespace normalization, no full payload/path fields, and graceful broken-pipe handling.
- Swift JSONL decoder: partial lines, multiple lines, malformed lines, Unicode, duplicate IDs, and version rejection.
- Swift store: newest-first ordering, 50-record cap, query filtering, profile filtering, and clear action.

### Integration/contract coverage

- One shared JSON fixture is produced by the Python serializer and decoded by the Swift bridge.
- A subprocess test proves events are emitted only after a successful non-empty publish result.
- The compiled native shell includes both Swift source files and launches the backend with the event flag and a drained pipe.

### End-to-end coverage

Required because Accessibility, Preview selection, and the event tap cannot be represented credibly by mocks:

1. Launch the packaged app with Accessibility granted.
2. Select known text in a fixture PDF and press `⌥⇧C`.
3. Confirm one new Home row and one new Copies row show the real source, excerpt, time, and Document format.
4. Repeat with `⌥⇧S`; confirm Spreadsheet filtering shows it and Document filtering excludes it.
5. Quit/reopen; confirm the session history is empty.
6. Confirm the destination still receives the same rich/plain clipboard representations as before.

### Release gates

- Focused Python and Swift bridge tests.
- Existing `tests/menubar.py` and `tests/publish.py` because the new observer sits beside those paths.
- Native Swift compilation for macOS 13.
- Signed app and verified/mounted DMG.
- Manual comparison of one real capture before/after to prove clipboard output is unchanged.
- Never run `tests/mutation.py`.

## Tasks

### Task 1: Define and test the one-way event contract

Files:

- Create: `switch/ui_events.py`
- Create: `tests/test_ui_events.py`
- Create: `tests/fixtures/ui_capture_event.jsonl`

Steps:

- [ ] Write failing tests for event shape, privacy exclusions, Unicode, whitespace normalization, excerpt bounds, and broken-pipe safety.
  - Run: `python3 -m unittest tests.test_ui_events`
  - Expected: fails because `switch.ui_events` does not exist.
- [ ] Implement a versioned `CaptureEvent` serializer and a best-effort JSONL emitter.
- [ ] Run: `python3 -m unittest tests.test_ui_events`
  - Expected: all tests pass.
- [ ] Self-review the serialized keys and fixture to confirm no HTML, RTF, image bytes, full path, or full document text is present.

Rollback:

- Remove the new serializer, tests, and fixture; no runtime path has changed yet.

### Task 2: Emit events after successful clipboard publishing

Files:

- Modify: `switch/daemon.py`
- Create: `tests/test_daemon_ui_events.py`

Steps:

- [ ] Write failing tests proving:
  - a successful non-empty publish emits exactly one event;
  - empty and failed publishes emit none;
  - emitter failure does not change publish success;
  - the selected profile and source reach the event.
  - Run: `python3 -m unittest tests.test_daemon_ui_events`
  - Expected: fails because the daemon has no UI-event observer.
- [ ] Add `--ui-events-jsonl`; when enabled, reserve standard output for JSON events and keep normal logs in the existing log file.
- [ ] Carry `profile` through the existing worker result queue.
- [ ] Emit the reduced event only after `publish(...)` returns successfully.
- [ ] Do not alter `process(...)`, `publish(...)`, clipboard representations, or hotkey handling.
- [ ] Run: `python3 -m unittest tests.test_daemon_ui_events && python3 tests/menubar.py`
  - Expected: the new observer tests and existing menu-bar checks pass.

Rollback:

- Remove the new CLI flag, queue field, and observer call. The capture/publish path returns to its current shape.

### Task 3: Build and test the native decoder and bounded store

Files:

- Create: `app/HistoryBridge.swift`
- Create: `tests/history_bridge.swift`

Steps:

- [ ] Write a failing Swift test executable covering split chunks, multiple events, malformed JSON, version mismatch, Unicode, duplicate IDs, newest-first order, and the 50-record cap.
  - Run: `xcrun swiftc -target arm64-apple-macos13.0 app/HistoryBridge.swift tests/history_bridge.swift -o /tmp/SwitchHistoryBridgeTests && /tmp/SwitchHistoryBridgeTests`
  - Expected: compilation fails because the bridge types do not exist.
- [ ] Implement `CaptureHistoryEvent`, a buffered JSONL decoder, and a main-thread `HistoryStore`.
- [ ] Make malformed/unknown events ignorable without dropping valid preceding or following events.
- [ ] Run the same Swift command.
  - Expected: executable exits 0 with all assertions passing.

Rollback:

- Remove the bridge and its test executable source; Python emission can remain disabled by default.

### Task 4: Connect the child-process pipe to the store

Files:

- Modify: `app/SwitchApp.swift`
- Modify: `package.py`
- Modify: `tests/test_frontend_package.py`

Steps:

- [ ] Write failing packaging/source contracts proving both Swift sources compile, the backend receives `--ui-events-jsonl`, standard output is a drained `Pipe`, and history updates are dispatched to the main thread.
  - Run: `python3 -m unittest tests.test_frontend_package`
  - Expected: fails because the bridge is not packaged or connected.
- [ ] Replace `FileHandle.nullDevice` for backend output with a continuously drained pipe.
- [ ] Feed data chunks to the decoder and apply valid events to `HistoryStore.shared` on the main thread.
- [ ] Remove the pipe callback when the backend terminates.
- [ ] Update packaging to compile `SwitchApp.swift` and `HistoryBridge.swift` into the native executable.
- [ ] Run: `python3 -m unittest tests.test_frontend_package`
- [ ] Run: `xcrun swiftc -parse-as-library -target arm64-apple-macos13.0 -framework SwiftUI -framework AppKit app/SwitchApp.swift app/HistoryBridge.swift -o /tmp/SwitchUIContract`
  - Expected: both commands exit 0.

Rollback:

- Restore discarded standard output and compile only `SwitchApp.swift`; leave the event flag disabled.

### Task 5: Replace sample data with real history states

Files:

- Modify: `app/SwitchApp.swift`
- Create: `tests/test_dynamic_history_ui.py`

Steps:

- [ ] Write failing UI source/contract tests proving `CopyRecord.samples` is absent and Home/Copies consume `HistoryStore`.
  - Run: `python3 -m unittest tests.test_dynamic_history_ui`
  - Expected: fails because both screens still use hard-coded samples.
- [ ] Delete `CopyRecord.samples` and map event profiles to the existing colors/icons in Swift.
- [ ] Home shows the two newest real records or a clear empty-state card.
- [ ] Copies shows all real records, applies both search and selected-format filters, and provides a front-end-only Clear button.
- [ ] Display degraded plain-text captures honestly; do not invent success labels.
- [ ] Verify long source names, Unicode excerpts, no results, 50 records, and compact mode visually.
- [ ] Run: `python3 -m unittest tests.test_dynamic_history_ui`
- [ ] Run the Swift bridge tests from Task 3.
  - Expected: all checks pass.

Rollback:

- Revert UI consumption to its current sample array while leaving the disabled bridge code isolated.

### Task 6: Documentation, regression, packaging, and real-path QA

Files:

- Modify: `README.md`
- Build: `build/Switch.app`
- Build: `build/Switch.dmg`

Steps:

- [ ] Document session-only history, the 50-record limit, local-memory privacy boundary, and the lack of replay/persistence.
- [ ] Run all focused Python and Swift commands from Tasks 1–5.
- [ ] Run: `python3 tests/menubar.py`
- [ ] Run: `python3 tests/publish.py`
- [ ] Build: `./.venv/bin/python package.py --prefix build --no-register --dmg`
- [ ] Verify: `codesign --verify --deep --strict --verbose=2 build/Switch.app`
- [ ] Verify: `hdiutil verify build/Switch.dmg`
- [ ] Mount the DMG read-only and confirm the native executable contains the bridge and the bundle remains self-contained.
- [ ] Perform the six end-to-end steps in the Test Strategy and capture screenshots of Home, Copies, empty state, and filtered state.
- [ ] Compare the clipboard types and payload hashes for the same real capture before and after the observer change.
  - Expected: history changes dynamically; clipboard representations are identical.

Rollback:

- Revert the event flag and native pipe connection, rebuild the prior app/DMG, and retain the current Python capture engine unchanged.

## Acceptance Checklist

- [ ] No hard-coded copy rows remain.
- [ ] A successful real capture appears once, at the top, in Home and Copies.
- [ ] Document/Spreadsheet filtering and text search operate on real records.
- [ ] Empty, loading/disconnected, no-results, degraded, and 50-record states render correctly.
- [ ] History never exceeds 50 records and disappears on app restart.
- [ ] No copied content is written to disk by the history feature.
- [ ] Processing, hotkeys, and clipboard output remain unchanged.
- [ ] A malformed or closed UI pipe cannot break a capture.
- [ ] The signed app and DMG pass fresh verification.

## Deferred Options

- Persistent encrypted history across restarts.
- Re-copy/replay of an earlier rich clipboard payload.
- Delete-one-row behavior synchronized with a backend store.
- Configurable retention beyond the fixed in-memory limit.

These require retaining more sensitive data and should be decided separately rather than being smuggled into a display-only history change.

## Verification Notes

- Implemented and packaged on 2026-08-17 as `build/Switch.app` and `build/Switch.dmg`.
- Focused Python tests, the Swift bridge harness, native macOS 13 compilation, menu-bar checks, publish-path checks, code-sign verification, DMG checksum verification, and a read-only DMG mount all passed.
- The single full regression run completed but could not pass because several external PDF fixtures referenced from `~/Downloads` are absent on this Mac; 18 fixture/corpus-dependent checks reported failures.
- A real Preview selection/hotkey capture remains a manual acceptance check because it requires the user's live selection and Accessibility session. No synthetic result was presented as that check.
