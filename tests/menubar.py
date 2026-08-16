#!/usr/bin/env python3
"""What the menu bar says, checked on the words a user would read.

    python3 tests/menubar.py

Only the pure functions are covered. Whether an `NSStatusItem` actually appears,
whether the symbol renders, whether the menu opens -- none of that can be
asserted from a test process, and it is verified by running the daemon and
looking at the menu bar.

That split is the reason `menubar.py` is written the way it is: every line of
text is a pure function of a plain value, so what the menu *says* is testable,
and what is left is a few lines of AppKit that either work on sight or do not.

Exits non-zero if any check fails.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from switch import menubar  # noqa: E402


def line(lines: list[str], n: int) -> str:
    """Line `n`, or nothing.

    A check that raises `IndexError` still fails, but it fails as a crash and
    takes every check after it with it -- so a change of shape reports as one
    unexplained case rather than as the four lines that actually moved.
    """
    return lines[n] if n < len(lines) else ""


def rich(**over) -> menubar.Last:
    """A good capture: the résumé, read whole, with its table."""
    fields = dict(
        at="15:08:57",
        source="Resume.pdf",
        chars=3476,
        tables=1,
        rich=True,
        ms=48,
        warnings=0,
        outcome="captured",
    )
    fields.update(over)
    return menubar.Last(**fields)


# ---------------------------------------------------------------------------
# Cases. Each returns a list of (description, passed) checks.
# ---------------------------------------------------------------------------


def case_last_capture():
    """The middle block: what the last press of the hotkey actually did.

    This is the block that replaces `tail -f ~/Library/Logs/switch.log`, so the
    numbers in it have to be the same numbers the log line states -- a menu that
    rounds or omits one is a second account of the same capture, and then there
    are two things to trust instead of one.
    """
    checks = []

    fresh = menubar.last_capture_lines(None)
    checks.append(
        # Not an empty section. Someone opening the menu before ever pressing
        # the hotkey has to be told the daemon is fine, not shown a gap.
        ("nothing captured yet says so", fresh == ["No captures yet"]),
    )

    lines = menubar.last_capture_lines(rich())
    checks += [
        ("the document is named", line(lines, 0) == "Last: Resume.pdf"),
        # Thousands separated: this is the number he compares against the log,
        # and 3476 is harder to read at a glance than 3,476.
        ("the character count is grouped", "3,476 chars" in line(lines, 1)),
        ("the table count is stated", "1 table" in line(lines, 1)),
        ("a rich capture says rich", "rich" in line(lines, 1)),
        ("the cost is stated", "48 ms" in line(lines, 2)),
        ("the time is stated", "15:08:57" in line(lines, 2)),
        ("a clean capture is three lines", len(lines) == 3),
    ]

    # The whole point of the icon: a capture that came back as a wall of text
    # has to be distinguishable from one that carried the document's structure.
    plain = menubar.last_capture_lines(rich(rich=False))
    checks += [
        ("plain text is named as plain text", "plain text only" in line(plain, 1)),
        ("and does not also say rich", "rich" not in line(plain, 1)),
    ]

    checks += [
        (
            "no tables says nothing about tables",
            "table" not in line(menubar.last_capture_lines(rich(tables=0)), 1),
        ),
        ("one table is singular", "1 table  ·" in line(menubar.last_capture_lines(rich()), 1)),
        (
            "three tables are plural",
            "3 tables" in line(menubar.last_capture_lines(rich(tables=3)), 1),
        ),
    ]

    # A menu cannot hold a warning's text and truncating one would be worse than
    # counting it, so it counts and says where the words are.
    #
    # Neutrally, though. A clean whole-page capture of an ordinary resume emits
    # ten of these, every one a structural note -- "aligned region at y=279 is a
    # tab stop, not a table" -- so an exclamation mark here would be an alarm on
    # a capture that went perfectly, which is an alarm nobody reads twice. The
    # icon is the alarm channel; this is the detail channel.
    one = menubar.last_capture_lines(rich(warnings=1))
    ten = menubar.last_capture_lines(rich(warnings=10))
    checks += [
        ("one note is singular", line(one, 3) == "  1 note in the log"),
        ("ten notes are plural", line(ten, 3) == "  10 notes in the log"),
        ("a good capture is not alarmed about", "!" not in line(ten, 3)),
        (
            "no notes adds no line",
            len(menubar.last_capture_lines(rich(warnings=0))) == 3,
        ),
    ]

    empty = menubar.last_capture_lines(
        rich(outcome="empty", chars=0, rich=False, source="Preview")
    )
    checks += [
        ("an empty capture says so", line(empty, 0) == "Last: nothing captured from Preview"),
        # "0 chars · plain text only" is technically true and reads as a
        # successful capture of nothing, which is the opposite of the fact.
        ("and does not report 0 chars", "0 chars" not in " ".join(empty)),
    ]

    failed = menubar.last_capture_lines(menubar.Last(at="15:09:02", outcome="failed"))
    checks += [
        ("a raised capture says failed", line(failed, 0) == "Last: capture failed"),
        ("and still stamps the time", "15:09:02" in line(failed, 1)),
    ]

    # Two leading spaces is the contract `StatusUI._label` reads to set a real
    # indentation level on the item, so the spaces must never reach a title.
    detail = menubar.last_capture_lines(rich(warnings=1))
    checks += [
        ("the heading line is not indented", not line(detail, 0).startswith("  ")),
        (
            "every detail line is marked for indentation",
            all(text.startswith("  ") for text in detail[1:]),
        ),
    ]
    return checks


def case_permission():
    """Accessibility, which is the one thing that stops any of this working.

    The trap is the third case. `AXIsProcessTrusted()` returning true does not
    mean an AX read will succeed: the grant is read when the process connects to
    the accessibility server, so a daemon that was already running when the
    switch was flipped reports itself trusted and is still refused every read.
    A menu that said "ready" there would be stating something the user can see
    is false, and the log already has three sessions' worth of that mistake.
    """
    checks = []

    checks.append(
        (
            "running normally confirms the grant",
            menubar.permission_lines(blocked=False, granted=True, can_restart=True)
            == ["✓ Accessibility granted"],
        )
    )

    # The other direction of the same disagreement: the switch was turned off
    # under a live daemon. The tap dies with it, so a tick here would be
    # claiming a permission that has already been taken away.
    revoked = menubar.permission_lines(blocked=False, granted=False, can_restart=True)
    checks += [
        ("a revoked grant is not reported as granted", "✓" not in line(revoked, 0)),
        ("and says what to do about it", "restart Switch" in line(revoked, 0)),
    ]

    missing = menubar.permission_lines(blocked=True, granted=False, can_restart=True)
    checks.append(
        ("no permission asks for it", missing == ["⚠ Accessibility permission needed"])
    )

    granted = menubar.permission_lines(blocked=True, granted=True, can_restart=True)
    checks += [
        ("granted-while-blocked asks for a restart", "restart Switch" in line(granted, 0)),
        ("and does not claim to be ready", "ready" not in line(granted, 0).lower()),
        ("and does not show the tick", "✓" not in line(granted, 0)),
    ]

    # Run from `./switchd` there is no bundle to reopen, so the menu must not
    # offer to restart something that does not exist.
    loose = menubar.permission_lines(blocked=True, granted=True, can_restart=False)
    checks += [
        ("outside a bundle it names the daemon", "restart the daemon" in line(loose, 0)),
        ("and does not offer to reopen an app", "restart Switch" not in line(loose, 0)),
    ]
    return checks


def case_states():
    """Every state the icon can be in has a symbol, a fallback and a sentence."""
    states = (
        menubar.READY,
        menubar.WORKING,
        menubar.DONE,
        menubar.DEGRADED,
        menubar.BLOCKED,
    )
    checks = [
        (
            f"{state} has a symbol, a fallback glyph and a status line",
            state in menubar.SYMBOL
            and state in menubar.GLYPH
            and bool(menubar.status_line(state)),
        )
        for state in states
    ]

    checks += [
        (
            "blocked does not claim to be ready",
            "ready" not in menubar.status_line(menubar.BLOCKED),
        ),
        ("ready does", "ready" in menubar.status_line(menubar.READY)),
    ]

    # `done` and `degraded` are icon states, not modes -- the hotkeys are live
    # in both -- so the menu's first line must not suggest otherwise.
    checks += [
        (
            "the tick reads as idle",
            menubar.status_line(menubar.DONE) == menubar.status_line(menubar.READY),
        ),
        (
            "the warning reads as idle",
            menubar.status_line(menubar.DEGRADED) == menubar.status_line(menubar.READY),
        ),
    ]
    return checks


def case_hotkeys_are_the_bound_ones():
    """A menu naming a shortcut the daemon does not listen for is worse than none.

    The hotkeys are constants in two files now. This is the check that notices
    when one of them moves and the other does not.
    """
    from switch import daemon

    bound = set(daemon.PROFILE_FOR_KEY.values())
    return [
        ("the document hotkey is shown", "⌥⇧C" in menubar.HOTKEY_TEXT),
        ("the spreadsheet hotkey is shown", "⌥⇧S" in menubar.HOTKEY_TEXT),
        ("both profiles are still the bound ones", bound == {"document", "spreadsheet"}),
        (
            "and every one of them is named in the menu",
            all(profile in menubar.HOTKEY_TEXT for profile in bound),
        ),
    ]


def case_daemon_state_never_lies():
    """The daemon's own state field, driven the way the run loop drives it.

    `Daemon.refresh` is the only place the icon is set, and it is what turns a
    field three threads write into something coherent. No AppKit: `ui` is None,
    which is the same path `--no-menu-bar` takes.
    """
    import time

    from switch import daemon as daemon_mod

    log = daemon_mod.Log(Path("/dev/null"), echo=False)
    checks = []

    d = daemon_mod.Daemon(False, log, menu_bar=False)
    checks.append(("a fresh daemon is ready", d.state == menubar.READY))

    # The tick has to settle back on its own, or a capture from an hour ago is
    # still being reported as if it had just happened.
    d.state = menubar.DONE
    d._flash_until = time.monotonic() + 30
    d.refresh()
    checks.append(("the tick holds while it is fresh", d.state == menubar.DONE))
    d._flash_until = time.monotonic() - 1
    d.refresh()
    checks.append(("and settles back to ready", d.state == menubar.READY))

    # The warning does not, deliberately: a capture that came back as plain text
    # is worth leaving on the icon until the next one replaces it, because
    # someone looking elsewhere for two seconds would otherwise never see it.
    d.state = menubar.DEGRADED
    d._flash_until = time.monotonic() - 1
    d.refresh()
    checks.append(("the warning stays until the next capture", d.state == menubar.DEGRADED))

    # A blocked daemon has no tap, so nothing it could report is true.
    blocked = daemon_mod.Daemon(False, log, blocked=True, menu_bar=False)
    checks.append(("a blocked daemon starts blocked", blocked.state == menubar.BLOCKED))
    blocked.state = menubar.DONE
    blocked.refresh()
    checks.append(("and cannot be talked out of it", blocked.state == menubar.BLOCKED))
    return checks


CASES = [
    ("last capture", case_last_capture),
    ("permission", case_permission),
    ("states", case_states),
    ("hotkeys", case_hotkeys_are_the_bound_ones),
    ("daemon state", case_daemon_state_never_lies),
]


def main() -> int:
    failed = 0
    for name, run in CASES:
        try:
            checks = run()
        except Exception as exc:  # a crash is itself a failure
            print(f"✗ {name}: raised {exc!r}")
            failed += 1
            continue
        bad = [d for d, ok in checks if not ok]
        mark = "✓" if not bad else "✗"
        print(f"{mark} {name}  ({len(checks) - len(bad)}/{len(checks)})")
        for description, ok in checks:
            if not ok:
                print(f"    FAILED: {description}")
        failed += len(bad)
    print()
    print("all checks passed" if not failed else f"{failed} check(s) failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
