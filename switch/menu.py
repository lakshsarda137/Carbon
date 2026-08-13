"""The menu bar item: the recent copies, and a way to put one back.

Three things decide the shape of this.

The process has no window and must not gain one. It is an accessory app
(`LSUIElement` in the bundle, `NSApplicationActivationPolicyAccessory` when run
from a terminal), so a status item is the only surface macOS offers it that does
not put it in the Dock or the app switcher.

**A menu gives key focus back.** When it closes, whatever was in front before is
in front again with its caret where the user left it -- so choosing an entry and
then pressing Cmd+V pastes where they expect. A panel or a window would have to
take focus away and hand it back, and the handing back is the part that goes
wrong. That is the whole argument for a menu over a floating picker.

**The menu is rebuilt when the list changes, not on the way open.** So it needs
no delegate and holds no state of its own. Times are shown absolute for the same
reason: "14:02" does not go stale sitting inside a menu that was built ten
minutes ago, and "2 minutes ago" does.
"""

from __future__ import annotations

import objc
from AppKit import (
    NSApplication,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSImage,
    NSImageLeft,
    NSMenu,
    NSMenuItem,
    NSStatusBar,
    NSVariableStatusItemLength,
)
from Foundation import NSMakeRange, NSMutableAttributedString, NSObject

# The first nine entries answer to a bare digit while the menu is open. Past
# nine the digits run out, and a two-key sequence is slower than the pointer.
DIGIT_KEYS = 9


class _Actions(NSObject):
    """Cocoa sends a menu item's action to an object, so there has to be one.

    It carries nothing but a reference back to the plain Python side; every
    decision lives there, where it can be read without knowing Objective-C.
    """

    def initWithMenuBar_(self, bar):
        self = objc.super(_Actions, self).init()
        if self is None:
            return None
        self._bar = bar
        return self

    def replay_(self, sender) -> None:
        self._bar.replay(int(sender.tag()))

    def clearHistory_(self, sender) -> None:
        self._bar.clear()

    def quit_(self, sender) -> None:
        NSApplication.sharedApplication().terminate_(None)


class MenuBar:
    """The status item and its menu, driven by a `History`."""

    def __init__(self, history, replay, log=None):
        self.history = history
        # What to do with a chosen entry. Kept as a callback so this file knows
        # nothing about the pasteboard or the pipeline.
        self._replay = replay
        self.log = log or (lambda _message: None)
        self.item = None
        self.actions = _Actions.alloc().initWithMenuBar_(self)

    # -- setup -------------------------------------------------------------

    def install(self) -> None:
        """Put the item in the menu bar. Main thread only."""
        bar = NSStatusBar.systemStatusBar()
        self.item = bar.statusItemWithLength_(NSVariableStatusItemLength)
        button = self.item.button()
        image = _symbol("doc.on.clipboard")
        if image is not None:
            # A template image is redrawn by the system, so it stays legible on
            # a light menu bar and on a dark one without us choosing a colour.
            image.setTemplate_(True)
            button.setImage_(image)
        else:
            button.setTitle_("⇄")
        button.setToolTip_("Switch — recent copies")
        self.refresh()

    # -- the menu ----------------------------------------------------------

    def refresh(self) -> None:
        if self.item is None:
            return
        menu = NSMenu.alloc().init()
        # Every item's enabled state is set here, so nothing may be switched off
        # behind our back for having no action wired up.
        menu.setAutoenablesItems_(False)

        entries = list(self.history)
        # The count beside the icon. A menu bar is a crowded place and a small
        # monochrome symbol among fifteen others is genuinely hard to find the
        # first time -- a number that appears the moment a copy is made says
        # both "here I am" and "it was recorded", which is the feedback the
        # chime gives and the eye does not.
        button = self.item.button()
        button.setTitle_(f" {len(entries)}" if entries else "")
        button.setImagePosition_(NSImageLeft)

        if entries:
            _label(menu, "Recent copies — pick one, then press ⌘V")
        elif self.history.limit <= 0:
            _label(menu, "History is off")
        else:
            _label(menu, "No copies yet — press ⌥⇧C")

        for index, entry in enumerate(entries):
            key = str(index + 1) if index < DIGIT_KEYS else ""
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                entry.label, "replay:", key
            )
            if key:
                item.setKeyEquivalentModifierMask_(0)  # a bare digit
            item.setTarget_(self.actions)
            item.setTag_(index)
            item.setEnabled_(True)
            item.setToolTip_(entry.detail)
            title = _two_line(entry.label, entry.detail)
            if title is not None:
                item.setAttributedTitle_(title)
            menu.addItem_(item)

        menu.addItem_(NSMenuItem.separatorItem())
        if entries:
            _action(menu, self.actions, "Clear list", "clearHistory:")
        _action(menu, self.actions, "Quit Switch", "quit:", "q")
        self.item.setMenu_(menu)

    # -- actions -----------------------------------------------------------

    def replay(self, index: int) -> None:
        entries = list(self.history)
        if 0 <= index < len(entries):
            self._replay(entries[index])

    def clear(self) -> None:
        self.history.clear()
        self.refresh()
        self.log("  history cleared")


# ---------------------------------------------------------------------------
# Menu construction
# ---------------------------------------------------------------------------


def _label(menu, text: str) -> None:
    """A heading: present, unselectable, and no action to send."""
    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(text, None, "")
    item.setEnabled_(False)
    menu.addItem_(item)


def _action(menu, target, text: str, selector: str, key: str = "") -> None:
    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(text, selector, key)
    item.setTarget_(target)
    item.setEnabled_(True)
    menu.addItem_(item)


def _symbol(name: str):
    """An SF Symbol, if this system has one under that name."""
    try:
        return NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            name, "Switch"
        )
    except Exception:
        return None


def _two_line(label: str, detail: str):
    """`label` over `detail`, the second line smaller and grey.

    Two copies of the same page differ only in where they came from and when, so
    the label alone cannot always tell them apart -- and a tooltip is no use to
    someone who is already moving down the menu. Falls back to the plain title
    if any of this is unavailable, since it is decoration.
    """
    try:
        text = f"{label}\n{detail}"
        rich = NSMutableAttributedString.alloc().initWithString_(text)
        rich.setAttributes_range_(
            {NSFontAttributeName: NSFont.menuFontOfSize_(0)},
            NSMakeRange(0, len(label)),
        )
        rich.setAttributes_range_(
            {
                NSFontAttributeName: NSFont.menuFontOfSize_(
                    NSFont.smallSystemFontSize()
                ),
                NSForegroundColorAttributeName: NSColor.secondaryLabelColor(),
            },
            NSMakeRange(len(label) + 1, len(detail)),
        )
        return rich
    except Exception:
        return None
