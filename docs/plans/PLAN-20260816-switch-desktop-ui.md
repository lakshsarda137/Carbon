---
id: PLAN-20260816-switch-desktop-ui
type: plan
status: completed
parent_prd: null
parent_issue: null
parent_spec: user-request-2026-08-16
owner_persona: codex
target_persona: codex
created: 2026-08-16
updated: 2026-08-16
---

# Switch Desktop UI and DMG Plan

## Linked Artifacts

- Product direction: user request dated 2026-08-16
- Visual reference: Wispr Flow desktop Hub and Flow Bar

## Goal

Ship a native macOS front-end and installable DMG for Switch while leaving every existing Python capture, processing, history, and clipboard module unchanged.

## Scope Rules

- Do not modify files under `switch/`.
- Keep the current bundled Python runtime and processing entry point intact.
- Add a native SwiftUI application shell that starts the existing background executable.
- UI controls may retain front-end-only state; they must not pretend to alter backend behavior.
- Preserve the user's current uncommitted compatibility work in `package.py`, `.gitignore`, and `requirements.txt`.

## Test Strategy

Primary risks:

- Packaging accidentally omits or replaces the Python backend.
- The app remains an accessory-only process and never shows a normal window.
- The SwiftUI shell requires a newer macOS version than the bundle declares.
- The DMG omits the complete app or the Applications shortcut.
- The static front-end misrepresents unavailable backend integrations.

Coverage:

- Unit/contract: Python tests verify package layout, plist behavior, frontend/backend executable names, DMG staging, and the user-facing page inventory.
- Integration: compile the Swift source for the declared macOS target and build the complete app with the real embedded runtime.
- End-to-end: launch the packaged app, capture the visible window, and inspect the screenshot; mount/verify the DMG and inspect its contents.
- Regression: run only focused packaging/UI tests. Do not run `tests/mutation.py`; do not run the existing processing regression because backend files are out of scope and untouched.

## Tasks

### Task 1: Establish failing packaging contracts

Files:

- Create: `tests/test_frontend_package.py`

Steps:

- [x] Add tests for a regular-window plist, separate native/backend executables, required UI surfaces, and DMG staging.
- [x] Run: `python3 -m unittest tests.test_frontend_package`
- [x] Expected: fail because the native UI and DMG packaging functions do not exist.

Rollback:

- Remove only `tests/test_frontend_package.py`.

### Task 2: Build the native SwiftUI product shell

Files:

- Create: `app/SwitchApp.swift`

Steps:

- [x] Implement Home, Copies, Formats, and Settings surfaces with a calm cream/charcoal/coral visual system.
- [x] Add an actual floating status bar and persisted UI-only preferences.
- [x] Start and stop `SwitchBackend` from the native app lifecycle without importing or modifying Python modules.
- [x] Run: `xcrun swiftc -parse-as-library -target arm64-apple-macos13.0 -framework SwiftUI -framework AppKit app/SwitchApp.swift -o /tmp/SwitchUIContract`
- [x] Expected: compile exits 0.

Rollback:

- Remove only `app/SwitchApp.swift`.

### Task 3: Extend packaging and build the DMG

Files:

- Modify: `package.py`

Steps:

- [x] Compile the existing launcher as `SwitchBackend` and the SwiftUI shell as `Switch`.
- [x] Change the bundle to a regular foreground app and include an Accessibility usage description.
- [x] Add deterministic DMG staging with the full signed app and an Applications shortcut.
- [x] Run: `python3 -m unittest tests.test_frontend_package`
- [x] Expected: all focused tests pass.
- [x] Run: `./.venv/bin/python package.py --prefix build --no-register --dmg`
- [x] Expected: `build/Switch.app` and `build/Switch-1.0.dmg` are produced.

Rollback:

- Revert only the new packaging hunks; preserve the pre-existing minimum-macOS and runtime fixes.

### Task 4: Verify the user-visible artifact

Files:

- Inspect: `build/Switch.app`
- Inspect: `build/Switch-1.0.dmg`

Steps:

- [x] Run focused tests fresh: 4 passed.
- [x] Verify the app signature, plist, executable architectures, and minimum macOS versions.
- [x] Launch the app, capture the window, and inspect the actual rendered interface.
- [x] Verify and mount the DMG; confirm it contains the app and Applications shortcut.

Rollback:

- Generated artifacts under `build/` are ignored and can be rebuilt from source.

## Acceptance Checklist

- [x] Opening Switch shows a polished native desktop window inspired by Wispr Flow.
- [x] The window includes Home, copy history preview, output formats, settings, and a floating ready bar.
- [x] Existing Python processing and clipboard files are byte-for-byte untouched.
- [x] The app contains the same self-contained Python runtime and packages as before.
- [x] The DMG contains the complete app and an Applications shortcut.
- [x] The app and DMG pass fresh focused verification.

## Completion Evidence

- Focused contract tests: `python3 -m unittest tests.test_frontend_package` — 4 passed.
- Native compile: SwiftUI shell compiled for `arm64-apple-macos13.0` — exit 0.
- Bundle: `codesign --verify --deep --strict build/Switch.app` — valid on disk.
- Installer: `hdiutil verify build/Switch-1.0.dmg` — checksum valid.
- Mounted contents: signed `Switch.app` and `/Applications` symlink present.
- Backend boundary: `git diff --name-only -- switch` returned no files.
