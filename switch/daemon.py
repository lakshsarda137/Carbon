"""The background process: a global hotkey, and what happens when it fires.

Capture is explicit and user-initiated (NG3, FR-1). Nothing is watched, recorded
or transmitted until the hotkey is pressed.

The heavy work -- reading the file, recovering structure, optionally asking about
an ambiguous region -- runs on a worker thread. An event tap that blocks is
disabled by the system, so the callback does nothing but recognise the keystroke
and hand it off. Only the pasteboard write returns to the main thread.
"""

from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
from pathlib import Path

import Quartz
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSSound,
)

from . import capture as capture_mod
from . import clipboard
from . import menubar
from .capture import capture
from .config import SETTINGS
from .history_observer import observe_capture
from .pipeline import Result, process

# Virtual key codes. The two hotkeys differ only in the letter, so the
# modifiers stay in the fingers and the destination is the thing you choose.
KEY_C = 8   # document
KEY_S = 1   # spreadsheet
PROFILE_FOR_KEY = {KEY_C: "document", KEY_S: "spreadsheet"}
WANTED = Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskShift
CONSIDERED = (
    WANTED | Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskControl
)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


class Log:
    def __init__(self, path: Path, echo: bool = True):
        self.path = path
        self.echo = echo
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.handle = path.open("a", encoding="utf-8")
        except Exception:
            self.handle = None

    def __call__(self, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')}  {message}"
        if self.echo:
            print(line, flush=True)
        if self.handle:
            self.handle.write(line + "\n")
            self.handle.flush()


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------


def chime(name: str) -> None:
    try:
        sound = NSSound.soundNamed_(name)
        if sound is not None:
            sound.play()
    except Exception:
        pass


def report(log: Log, result: Result) -> None:
    """State plainly what was captured and what was lost (SR-2, NFR-4)."""
    r = result.rendered
    if not r.text.strip():
        log("  nothing captured")
        for w in result.warnings:
            log(f"  ! {w}")
        return

    pages = ", ".join(str(p + 1) for p in result.pages) or "-"
    kind = "rich" if r.html else "plain text only"
    # The application's own account of the selection, beside ours. A short copy
    # is either a short selection or a lost tail, and only these two numbers
    # together say which -- see `Result.reported`.
    asked = f"{result.recovered} of {result.reported} reported | " if result.reported else ""
    log(
        f"  {len(r.text)} chars | {asked}pages {pages} | {result.tables} table(s) | "
        f"{kind} | layers: {'+'.join(result.layers) or 'none'} | "
        f"{result.elapsed * 1000:.0f}ms"
        + (f" | {result.inference_calls} inference call(s)" if result.inference_calls else "")
    )
    for w in result.warnings:
        log(f"  ! {w}")


# ---------------------------------------------------------------------------
# Modifier handling
# ---------------------------------------------------------------------------


def wait_for_modifiers_clear(timeout: float = 0.8) -> bool:
    """Wait for the hotkey's own modifiers to be let go.

    A synthetic Cmd+C posted while Option and Shift are still physically down
    arrives as Cmd+Option+Shift+C, which is not a copy. Only relevant on the
    fallback path, and bounded so a held key cannot stall the capture.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        flags = Quartz.CGEventSourceFlagsState(
            Quartz.kCGEventSourceStateCombinedSessionState
        )
        if not (flags & (Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskShift)):
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------------------
# The capture itself
# ---------------------------------------------------------------------------


def run_capture(
    allow_inference: bool, log: Log, profile: str = "document"
) -> tuple[Result, list, object]:
    """Borrow the pasteboard, capture, reconstruct, and return the result.

    The `Capture` comes back too. It is the only thing that knows what was read
    from -- the application and the document -- and the menu bar names it.
    """
    saved = clipboard.snapshot()
    original_synthetic = capture_mod.synthetic_copy

    def guarded_synthetic(timeout: float = 1.5) -> str:
        wait_for_modifiers_clear()
        return original_synthetic(timeout)

    capture_mod.synthetic_copy = guarded_synthetic
    try:
        cap = capture()
        log(
            f"  source: {cap.app_name or 'unknown'}"
            + (f" -> {cap.document.name}" if cap.document else " (no file)")
        )
        return (
            process(cap, allow_inference=allow_inference, profile=profile),
            saved,
            cap,
        )
    finally:
        capture_mod.synthetic_copy = original_synthetic


def publish(result: Result, saved: list, log: Log) -> None:
    """Write every representation, on the main thread."""
    r = result.rendered
    if not r.text.strip():
        clipboard.restore(saved)
        chime("Basso")
        return
    rtf = clipboard.rtf_from_html(r.rtf_html or r.html) if r.html else None
    clipboard.write(r.html, r.text, rtf)
    chime("Tink" if r.html else "Pop")


# ---------------------------------------------------------------------------
# Event tap
# ---------------------------------------------------------------------------


class Daemon:
    def __init__(
        self,
        allow_inference: bool,
        log: Log,
        blocked: bool = False,
        menu_bar: bool = True,
        event_stream=None,
    ):
        self.allow_inference = allow_inference
        self.log = log
        self.results: queue.Queue = queue.Queue()
        self.busy = threading.Lock()
        self.tap = None
        self.event_stream = event_stream

        # -- what the menu bar reads -------------------------------------
        #
        # `blocked` means the hotkeys are not listening: no Accessibility grant,
        # or no event tap. The daemon stays up anyway so there is something to
        # look at and somewhere to grant it from.
        self.blocked = blocked
        self.menu_bar = menu_bar
        self.ui = None
        self.state = menubar.BLOCKED if blocked else menubar.READY
        self.last: menubar.Last | None = None
        self._flash_until = 0.0

    # -- worker ------------------------------------------------------------

    def _work(self, profile: str = "document") -> None:
        if not self.busy.acquire(blocking=False):
            self.log("  (already capturing)")
            return
        try:
            self.log(f"hotkey ({profile})")
            result, saved, cap = run_capture(self.allow_inference, self.log, profile)
            self.results.put((result, saved, cap, profile))
        except Exception as exc:  # never let a failure kill the daemon
            self.log(f"  ! capture failed: {exc!r}")
            # An assignment, not an AppKit call: `drain` moves the icon.
            self.last = menubar.Last(at=time.strftime("%H:%M:%S"), outcome="failed")
            self.state = menubar.DEGRADED
        finally:
            self.busy.release()

    # -- main thread -------------------------------------------------------

    def drain(self) -> None:
        while True:
            try:
                result, saved, cap, profile = self.results.get_nowait()
            except queue.Empty:
                break
            try:
                publish(result, saved, self.log)
                observe_capture(result, cap, profile, self.event_stream)
                report(self.log, result)
                self.note(result, cap)
            except Exception as exc:
                self.log(f"  ! publish failed: {exc!r}")
                # Replace the record too, not only the icon. Leaving the last
                # good capture's numbers under a red icon reads as that capture
                # having gone wrong, and it did not -- this one did.
                self.last = menubar.Last(
                    at=time.strftime("%H:%M:%S"), outcome="failed"
                )
                self.state = menubar.DEGRADED
        self.refresh()

    def note(self, result: Result, cap) -> None:
        """Reduce the capture to the handful of numbers the menu shows."""
        r = result.rendered
        empty = not r.text.strip()
        source = ""
        if cap is not None:
            document = getattr(cap, "document", None)
            source = document.name if document else (getattr(cap, "app_name", "") or "")
        self.last = menubar.Last(
            at=time.strftime("%H:%M:%S"),
            source=source,
            chars=len(r.text),
            tables=result.tables,
            rich=bool(r.html),
            ms=round(result.elapsed * 1000),
            warnings=len(result.warnings),
            outcome="empty" if empty else "captured",
        )
        # What the icon is for is the difference between a capture that carried
        # the document's structure and one that came back as a wall of text --
        # which today is only ever said in a log line nobody is reading.
        degraded = empty or not r.html or not result.integrity_ok
        self.state = menubar.DEGRADED if degraded else menubar.DONE
        self._flash_until = time.monotonic() + menubar.FLASH_SECONDS

    def refresh(self) -> None:
        """Put the state on the icon. The only place this process touches AppKit."""
        if self.blocked:
            self.state = menubar.BLOCKED
        elif self.state == menubar.DONE and time.monotonic() >= self._flash_until:
            self.state = menubar.READY
        if self.ui is not None:
            self.ui.set_state(self.state)

    # -- tap ---------------------------------------------------------------

    def on_event(self, proxy, event_type, event, refcon):
        if event_type in (
            Quartz.kCGEventTapDisabledByTimeout,
            Quartz.kCGEventTapDisabledByUserInput,
        ):
            # The system switches a tap off if it ever stalls; switch it back on.
            if self.tap is not None:
                Quartz.CGEventTapEnable(self.tap, True)
                self.log("  (event tap re-enabled)")
            return event

        # A drag is where the selection actually is. Recording its two ends is
        # two tuples and no work, which is what a tap callback is allowed to
        # cost -- the system disables one that stalls.
        if event_type in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
            location = Quartz.CGEventGetLocation(event)
            capture_mod.note_mouse(
                event_type == Quartz.kCGEventLeftMouseDown,
                (float(location.x), float(location.y)),
            )
            return event

        if event_type != Quartz.kCGEventKeyDown:
            return event

        code = Quartz.CGEventGetIntegerValueField(
            event, Quartz.kCGKeyboardEventKeycode
        )
        flags = Quartz.CGEventGetFlags(event)
        if code in PROFILE_FOR_KEY and (flags & CONSIDERED) == WANTED:
            # One attribute assignment, which is all a tap callback may cost --
            # the system disables a tap that stalls. `drain` reads it back on
            # the main thread within 50ms and moves the icon.
            self.state = menubar.WORKING
            threading.Thread(
                target=self._work,
                args=(PROFILE_FOR_KEY[code],),
                daemon=True,
            ).start()
            return None  # swallow, so the keystroke reaches nothing else
        return event

    def run(self) -> int:
        # The process has to be an application, not just a run loop.
        #
        # Opening an application that is *already running* sends it an Apple
        # Event, and an event arrives as something to be pulled off the
        # application's own event queue -- which a bare `CFRunLoopRun` never
        # does. So nothing answered, and double-clicking Switch.app while the
        # daemon was running failed after the Apple Event timeout with "You
        # can't open the application "Switch" because it is not responding"
        # (-1712, errAETimeout). A scary dialog for a launch that had nothing
        # to do, and it looked exactly like a broken bundle or a bad DMG.
        #
        # `NSApplication.run` pumps that queue and hands the event to AppKit's
        # own handler, whose answer -- an agent with no windows has nothing to
        # reopen -- is the right one. It runs the same main run loop, so the
        # tap source and the publishing timer below are unaffected. Accessory
        # policy matches LSUIElement in the bundle's Info.plist, and keeps a
        # daemon started from a terminal out of the Dock too.
        #
        # Measured with two builds of this bundle: the third and every later
        # `open` of a running daemon fails under `CFRunLoopRun` and none fails
        # under `NSApplication.run`.
        #
        # It is created before the tap, not after, because it is now also what
        # keeps a daemon with no permission alive: without a tap there is
        # nothing to listen with, but there is still an icon to show and a
        # System Settings pane to send the user to.
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        loop = Quartz.CFRunLoopGetCurrent()

        if not self.blocked:
            self.tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionDefault,
                Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventLeftMouseDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventLeftMouseUp),
                self.on_event,
                None,
            )
            if self.tap:
                source = Quartz.CFMachPortCreateRunLoopSource(None, self.tap, 0)
                Quartz.CFRunLoopAddSource(loop, source, Quartz.kCFRunLoopCommonModes)
                Quartz.CGEventTapEnable(self.tap, True)
            else:
                self.log(
                    "! could not create the event tap. Grant Accessibility to the "
                    "app running this (Terminal, iTerm, ...) in System Settings > "
                    "Privacy & Security > Accessibility, then start it again."
                )
                self.blocked = True
                self.state = menubar.BLOCKED

        # Results are published from the main thread; this timer is what gets
        # them there without the worker touching AppKit. It carries the icon
        # too -- `drain` ends by putting the current state on it, so the same
        # tick that publishes a capture is the one that reports it.
        Quartz.CFRunLoopAddTimer(
            loop,
            Quartz.CFRunLoopTimerCreate(
                None, Quartz.CFAbsoluteTimeGetCurrent(), 0.05, 0, 0,
                lambda timer, info: self.drain(), None,
            ),
            Quartz.kCFRunLoopCommonModes,
        )

        if self.menu_bar:
            try:
                self.ui = menubar.StatusUI(self)
            except Exception as exc:
                # A missing icon is a worse daemon, not a broken one.
                self.log(f"  ! the menu bar item could not be created: {exc!r}")

        if self.blocked:
            self.log(
                "waiting — the hotkeys do nothing until Accessibility is granted."
                + (" Switch is in the menu bar." if self.ui is not None else "")
            )
        else:
            self.log(
                f"ready — ⌥⇧C for a document, ⌥⇧S for a spreadsheet"
                f"  (inference {'on' if self.allow_inference else 'off'}, "
                f"model {SETTINGS.model if self.allow_inference else '-'})"
            )
        self.log(f"log: {self.log.path}")
        try:
            app.run()
        except KeyboardInterrupt:
            self.log("stopped")
        return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="switch",
        description="Capture a selection with its formatting and structure intact.",
    )
    parser.add_argument(
        "--allow-inference",
        action="store_true",
        help=(
            "permit a model to classify layout regions that geometry cannot "
            "resolve. Sends geometry only -- never the text of your document."
        ),
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="capture the current selection immediately and exit",
    )
    parser.add_argument(
        "--profile",
        choices=("document", "spreadsheet"),
        default="document",
        help=(
            "what to optimise the copy for. A document keeps headings, lists "
            "and tables; a spreadsheet gets one row per line and no blank rows."
        ),
    )
    parser.add_argument("--quiet", action="store_true", help="log to file only")
    parser.add_argument(
        "--ui-events-jsonl",
        action="store_true",
        help="write private, bounded capture summaries to standard output",
    )
    parser.add_argument(
        "--no-menu-bar",
        action="store_true",
        help="run without the menu bar icon",
    )
    args = parser.parse_args(argv)

    log = Log(SETTINGS.log_path, echo=not args.quiet and not args.ui_events_jsonl)
    menu_bar = not args.no_menu_bar
    event_stream = sys.stdout if args.ui_events_jsonl else None

    if not capture_mod.trusted():
        # Prompting is what puts this process in the Accessibility list at all.
        # Without it a bundle launched by Launch Services never appears there,
        # so there is nothing for the user to switch on.
        bundle = Path(sys.executable)
        for parent in Path(__file__).resolve().parents:
            if parent.suffix == ".app":
                bundle = parent
                break
        capture_mod.trusted(prompt=True)
        log(
            "! Accessibility permission is missing. Grant it to "
            f"{bundle.name} under System Settings > Privacy & Security > "
            "Accessibility, then start it again. The grant is per application, "
            "so granting it to a terminal does not cover the bundle."
        )
        # Exiting here is what this used to do, and to a user who double-clicked
        # an application it looks exactly like a crash: no window, no icon, no
        # message, nothing in the Dock. Staying up costs nothing and is the only
        # way the one thing that has to happen next -- granting the permission --
        # has somewhere to be asked for.
        if args.once:
            return 1
        return Daemon(
            args.allow_inference,
            log,
            blocked=True,
            menu_bar=menu_bar,
            event_stream=event_stream,
        ).run()

    if args.allow_inference and not SETTINGS.can_infer:
        log("! --allow-inference given but OPENAI_API_KEY is not set; staying local")
        args.allow_inference = False

    if args.once:
        result, saved, cap = run_capture(args.allow_inference, log, args.profile)
        publish(result, saved, log)
        observe_capture(result, cap, args.profile, event_stream)
        report(log, result)
        return 0 if result.rendered.text.strip() else 1

    return Daemon(
        args.allow_inference, log, menu_bar=menu_bar, event_stream=event_stream
    ).run()


if __name__ == "__main__":
    sys.exit(main())
