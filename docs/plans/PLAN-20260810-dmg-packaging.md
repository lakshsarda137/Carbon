---
id: PLAN-20260810-dmg-packaging
type: plan
status: approved
owner_persona: codex
target_persona: codex
created: 2026-08-10
updated: 2026-08-10
---

# DMG Packaging Implementation Plan

## Goal

Produce a reproducible macOS disk image containing the existing self-contained
`Switch.app`, suitable for controlled testing on other Macs.

## Execution Rules

- Preserve the existing `.app` build behavior unless `--dmg` is requested.
- Use TDD for the new packaging behavior.
- Do not claim Gatekeeper-ready distribution without Developer ID signing and
  notarization.
- Stop if the resulting disk image cannot be mounted and inspected.

## Test Strategy

- Primary risks: the DMG omits `Switch.app`, lacks an `/Applications` shortcut,
  overwrites the source app, or invokes `hdiutil` with the wrong source/output.
- Unit: exercise the DMG staging boundary with a temporary app bundle and a
  controlled `hdiutil` runner.
- Integration: build the real self-contained app, create the DMG, verify it with
  `hdiutil verify`, mount it read-only, and inspect its contents and app signature.
- E2E on a second device is not available locally; installation, Accessibility,
  and Gatekeeper behavior must be tested manually on the target Mac.
- Regression gate: existing packaging without `--dmg` still parses and builds;
  project regression tests are run if the required PDF corpus is available.

## Tasks

### Task 1: Define the DMG behavior with a failing test

Files:

- Create: `tests/test_package.py`

Steps:

- Write a test proving that DMG staging contains `Switch.app` and an
  `/Applications` symlink and that `hdiutil create` receives explicit paths.
- Run: `python3 -m unittest tests.test_package -v`
- Expected: fail because `package.create_dmg` does not exist.

Rollback:

- Remove `tests/test_package.py`.

### Task 2: Add reproducible DMG creation

Files:

- Modify: `package.py`

Steps:

- Add a small `create_dmg` function using a temporary staging directory and
  macOS `hdiutil`.
- Add `--dmg` and `--dmg-output` CLI options.
- Keep the current `.app` output and registration behavior unchanged.
- Run: `python3 -m unittest tests.test_package -v`
- Expected: all packaging tests pass.

Rollback:

- Revert only the DMG function and CLI options in `package.py`.

### Task 3: Document cross-device test constraints

Files:

- Modify: `README.md`

Steps:

- Document the DMG build command and target-Mac install flow.
- State that the current ad-hoc signature is not notarized and explain the
  controlled-test workaround without presenting it as public distribution.
- Run: `python3 package.py --help`
- Expected: help lists the DMG options and README commands match them.

Rollback:

- Revert the DMG documentation section.

### Task 4: Build and verify the artifact

Files:

- Create build output under ignored `build/`.

Steps:

- Install the declared dependencies into an isolated temporary Python
  environment if the host does not already provide them.
- Build: `python package.py --prefix build --no-register --dmg`.
- Verify: `hdiutil verify build/Switch.dmg`.
- Mount read-only, inspect `Switch.app` and the Applications symlink, run
  `codesign --verify --deep --strict`, and confirm bundle executables have the
  intended architecture.

Rollback:

- Delete the ignored build artifacts and temporary environment.

