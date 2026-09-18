"""The only thing about this tool a user can see.

Everything else here is a background agent: a hotkey, a chime, and a log file.
That is enough while it works and nothing at all when it does not -- there was no
way to tell a running daemon from a dead one, a granted Accessibility permission
from a missing one, or a rich capture from one that quietly fell back to plain
text, short of reading `~/Library/Logs/switch.log`.

So: a status item, its symbol standing for the state, and a menu holding the last
capture's own account of itself.

Two rules govern everything below.

*Only the main thread may touch any of this.* The capture runs on a worker
thread and the hotkey arrives in an event-tap callback that the system disables
if it ever stalls. Neither may call into AppKit. They assign
`Daemon.state`; `Daemon.drain`, which already runs on the main thread every
50ms, is the one place that reads it back and moves the icon.

*The text of every line is a pure function of a plain value.* `status_line` and
`last_capture_lines` take a string and a `Last`, and return strings -- so what
the menu says can be asserted in a test, while the AppKit wiring around it is
verified by looking at it.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import objc
from AppKit import (
    NSApplication,
    NSImage,
    NSMenu,
    NSMenuItem,
    NSStatusBar,
    NSVariableStatusItemLength,
    NSWorkspace,
)
from Foundation import NSObject, NSURL

# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------

READY = "ready"
WORKING = "working"
DONE = "done"
DEGRADED = "degraded"
BLOCKED = "blocked"

# How long the tick stays up after a good capture before the icon settles back
# to idle. Long enough to notice, short enough not to be a second state.
FLASH_SECONDS = 1.2

# `DONE` flashes back to `READY`; `DEGRADED` does not. A capture that came back
# as plain text is worth leaving on the icon until the next one replaces it --
# that is the whole signal, and a user who was looking elsewhere would miss it.

SYMBOL = {
    READY: "doc.on.clipboard",
    WORKING: "ellipsis.circle",
    DONE: "checkmark.circle",
    DEGRADED: "exclamationmark.circle",
    BLOCKED: "exclamationmark.triangle",
}

# Every one of those symbols resolves on macOS 13, which is the bundle's stated
# minimum. This is for the case where it does not anyway -- a missing glyph must
# cost the icon its shape, never the daemon its life.
GLYPH = {
    READY: "◧",
    WORKING: "···",
    DONE: "✓",
    DEGRADED: "!",
    BLOCKED: "⚠",
}

STATUS_TEXT = {
    READY: "Switch — ready",
    WORKING: "Switch — capturing…",
    DONE: "Switch — ready",
    DEGRADED: "Switch — ready",
    BLOCKED: "Switch — hotkeys inactive",
}

HOTKEY_TEXT = "⌥⇧C document  ·  ⌥⇧S spreadsheet"

ACCESSIBILITY_PANE = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
)


# ---------------------------------------------------------------------------
# What the last capture was
# ---------------------------------------------------------------------------


@dataclass
class Last:
    """One capture, reduced to what a menu can show.

    Built in `daemon.drain` from the `Result` it already holds, so this module
    never imports the pipeline and a test never has to build one.
    """

    at: str = ""
    source: str = ""
    chars: int = 0
    tables: int = 0
    rich: bool = False
    ms: int = 0
    warnings: int = 0
    # "captured" | "empty" | "failed"
    outcome: str = "captured"


def status_line(state: str) -> str:
    return STATUS_TEXT.get(state, STATUS_TEXT[READY])


def last_capture_lines(last: Last | None) -> list[str]:
    """The middle block of the menu.

    A leading pair of spaces means an indented detail line; `StatusUI` turns it
    into a real indentation level rather than leaving the spaces in the title.
    """
    if last is None:
        return ["No captures yet"]

    if last.outcome == "failed":
        return [f"Last: capture failed", f"  {last.at}"]

    if last.outcome == "empty":
        source = f" from {last.source}" if last.source else ""
        return [f"Last: nothing captured{source}", f"  {last.at}"]

    lines = [f"Last: {last.source or 'a selection'}"]

    parts = [f"{last.chars:,} chars"]
    if last.tables:
        parts.append(f"{last.tables} table" + ("s" if last.tables != 1 else ""))
    parts.append("rich" if last.rich else "plain text only")
    lines.append("  " + "  ·  ".join(parts))

    lines.append(f"  {last.ms} ms  ·  {last.at}")
    if last.warnings:
        # Not "! 10 warnings". A clean whole-page capture of an ordinary résumé
        # emits ten, every one of them a structural note -- "aligned region at
        # y=279 is a tab stop, not a table" -- and an exclamation mark on a
        # capture that went perfectly is an alarm that means nothing the second
        # time it is seen.
        #
        # The icon is the alarm channel and it is already carrying it: `note`
        # sets `degraded` on a capture that came back empty, came back as plain
        # text, or failed its integrity check. This line is the other channel --
        # there is more detail, and here is where it is.
        noun = "note" if last.warnings == 1 else "notes"
        lines.append(f"  {last.warnings} {noun} in the log")
    return lines


def permission_lines(blocked: bool, granted: bool, can_restart: bool) -> list[str]:
    """What to say about Accessibility, which is the one thing that stops it working.

    Neither of the two disagreeing cases is a contradiction, and neither may be
    reported as the state it half looks like.

    *Granted while blocked.* The grant is read when a process connects to the
    accessibility server, so a daemon that was already running when the switch
    was flipped reports itself trusted and is still refused every read. Only a
    restart fixes it, and saying "ready" here would be a lie the user can see.

    *Running while not granted.* The switch was turned off under a live daemon.
    The tap dies with it, so the tick would be claiming a permission that has
    already been taken away.
    """
    what = "Switch" if can_restart else "the daemon"
    if not blocked:
        if not granted:
            return [f"⚠ Accessibility was switched off — restart {what}"]
        return ["✓ Accessibility granted"]
    if granted:
        return [f"⚠ Granted — restart {what} to finish"]
    return ["⚠ Accessibility permission needed"]


def bundle_path() -> Path | None:
    """The `.app` this module is running inside, if it is running inside one.

    Same walk as the daemon's own permission message, and for the same reason:
    the grant is per bundle, so the thing to name is the bundle.
    """
    for parent in Path(__file__).resolve().parents:
        if parent.suffix == ".app":
            return parent
    return None


# ---------------------------------------------------------------------------
# AppKit
# ---------------------------------------------------------------------------


class SwitchStatusTarget(NSObject):
    """Menu delegate and action target.

    A separate object because AppKit needs an `NSObject` to send selectors to,
    and because `StatusUI` holds a reference to the daemon -- a retain cycle
    through an Objective-C object is not collected. The name is distinctive on
    purpose: PyObjC class names are process-global.
    """

    def initWithUI_(self, ui):
        self = objc.super(SwitchStatusTarget, self).init()
        if self is None:
            return None
        self.ui = ui
        return self

    # The menu is rebuilt as it opens rather than on a timer, so the last
    # capture and the permission state are read at the moment they are looked at
    # and cost nothing for the rest of the time.
    def menuNeedsUpdate_(self, menu):
        try:
            self.ui.rebuild(menu)
        except Exception:
            pass

    def openLog_(self, sender):
        path = self.ui.log_path
        if path is not None:
            NSWorkspace.sharedWorkspace().openURL_(
                NSURL.fileURLWithPath_(str(path))
            )

    def grantAccess_(self, sender):
        # Prompting is what puts this process in the Accessibility list at all --
        # without it there is nothing in that pane for the user to switch on.
        try:
            from . import capture as capture_mod

            capture_mod.trusted(prompt=True)
        except Exception:
            pass
        NSWorkspace.sharedWorkspace().openURL_(
            NSURL.URLWithString_(ACCESSIBILITY_PANE)
        )

    def fixCopy_(self, sender):
        # The last capture as blocks in the browser, rearranged by hand and
        # copied again (`switch/editor.py`).
        url = getattr(getattr(self.ui.daemon, "editor", None), "url", None)
        if url:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))

    def restart_(self, sender):
        bundle = bundle_path()
        if bundle is not None:
            # Launch Services will not start a second copy of a running bundle,
            # so the relaunch has to outlive this process: a detached shell that
            # waits for it to go away and then opens it again.
            subprocess.Popen(
                ["/bin/sh", "-c", f'sleep 1; open -a "{bundle}"'],
                start_new_session=True,
            )
        NSApplication.sharedApplication().terminate_(None)

    def quitSwitch_(self, sender):
        NSApplication.sharedApplication().terminate_(None)


def _symbol_image(name: str):
    try:
        image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            name, "Switch"
        )
    except Exception:
        return None
    if image is not None:
        # A template image is drawn in the menu bar's own colour, so it stays
        # legible in light mode, dark mode and under a tinted desktop.
        image.setTemplate_(True)
    return image


class StatusUI:
    """The status item. Every method here runs on the main thread."""

    def __init__(self, daemon):
        self.daemon = daemon
        self.state: str | None = None

        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(
            NSVariableStatusItemLength
        )
        self.target = SwitchStatusTarget.alloc().initWithUI_(self)

        menu = NSMenu.alloc().init()
        # Informational rows are disabled items, and AppKit would otherwise
        # enable them for us because they have no action.
        menu.setAutoenablesItems_(False)
        menu.setDelegate_(self.target)
        self.menu = menu
        self.item.setMenu_(menu)

        self.set_state(daemon.state)

    @property
    def log_path(self):
        log = getattr(self.daemon, "log", None)
        return getattr(log, "path", None)

    # -- icon --------------------------------------------------------------

    def set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        button = self.item.button()
        if button is None:
            return
        image = _symbol_image(SYMBOL.get(state, SYMBOL[READY]))
        if image is not None:
            button.setImage_(image)
            button.setTitle_("")
        else:
            button.setImage_(None)
            button.setTitle_(GLYPH.get(state, GLYPH[READY]))
        button.setToolTip_(status_line(state))

    # -- menu --------------------------------------------------------------

    def rebuild(self, menu) -> None:
        menu.removeAllItems()

        blocked = bool(self.daemon.blocked)
        granted = _granted()
        can_restart = bundle_path() is not None

        self._label(menu, status_line(self.state or READY))
        # Not while blocked. Naming two shortcuts directly under the words
        # "hotkeys inactive" reads as an invitation to press one, and pressing
        # one is exactly what does nothing.
        if not blocked:
            self._label(menu, "  " + HOTKEY_TEXT)

        menu.addItem_(NSMenuItem.separatorItem())
        for line in last_capture_lines(self.daemon.last):
            self._label(menu, line)
        editor = getattr(self.daemon, "editor", None)
        if editor is not None and editor.url and editor.session is not None:
            self._action(menu, "Fix Last Copy…", "fixCopy:")

        menu.addItem_(NSMenuItem.separatorItem())
        for line in permission_lines(blocked, granted, can_restart):
            self._label(menu, line)
        if blocked and not granted:
            self._action(menu, "Grant Accessibility…", "grantAccess:")
        if can_restart and (blocked or not granted):
            self._action(menu, "Restart Switch", "restart:")
        self._label(
            menu,
            "Inference: " + ("on" if self.daemon.allow_inference else "off"),
        )

        menu.addItem_(NSMenuItem.separatorItem())
        self._action(menu, "Open Log", "openLog:")
        self._action(menu, "Quit Switch", "quitSwitch:")

    def _label(self, menu, text: str):
        indented = text.startswith("  ")
        item = menu.addItemWithTitle_action_keyEquivalent_(
            text.strip() if indented else text, None, ""
        )
        item.setEnabled_(False)
        if indented:
            item.setIndentationLevel_(1)
        return item

    def _action(self, menu, text: str, selector: str):
        # PyObjC converts the string to a SEL for an argument typed that way.
        item = menu.addItemWithTitle_action_keyEquivalent_(text, selector, "")
        item.setTarget_(self.target)
        item.setEnabled_(True)
        return item


def _granted() -> bool:
    try:
        from . import capture as capture_mod

        return bool(capture_mod.trusted())
    except Exception:
        return False
