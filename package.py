#!/usr/bin/env python3
"""Build `Switch.app` -- a self-contained bundle that runs on a machine which
has never had Python, PyMuPDF or pyobjc installed.

Two separate reasons the daemon has to ship as a bundle:

  * The Accessibility grant attaches to `Switch.app` rather than to whichever
    terminal launched the daemon, so it survives switching terminals.
  * `LSUIElement` keeps it out of the Dock and the app switcher.

Until 2026-08-07 the bundle was 532K and ran only on the machine that built it.
It copied the interpreter *binary* but none of the runtime around it: the stdlib,
PyMuPDF and pyobjc were all left in `/Library/Frameworks` and `~/Library/Python`,
and `PYTHONHOME` was compiled in as an absolute path to the build machine's
framework. Everything below exists to close that, and then to keep the result
small enough to hand someone.

What goes inside:

    Switch.app/Contents/
      MacOS/Switch                    the Mach-O launcher (see LAUNCHER_C)
      MacOS/python3                   the interpreter, relinked against ...
      MacOS/Python                    ... this copy of the CPython dylib
      Resources/switch/               the package
      Resources/runtime/lib/python3.11/
                        <stdlib>      trimmed (STDLIB_DROP)
                        lib-dynload/  trimmed (DYNLOAD_DROP)
                        site-packages/fitz, objc, AppKit, ..., fontTools

    python3 package.py                    # ~/Applications, arm64 only
    python3 package.py --universal        # keep x86_64 too, roughly +20MB
    python3 package.py --prefix ./build
    python3 package.py --prefix ./build --no-register --dmg

Prints the bundle path and its size. Re-running replaces the bundle in place.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import py_compile
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUNDLE_ID = "com.lakshsarda.switch"

# No NSServices here, deliberately. A Services provider is routed by bundle
# identity, and the python.org framework interpreter always reports its main
# bundle as `Python.app` / `org.python.python` whatever the executable's path,
# PYTHONHOME or __CFBundleIdentifier say -- so `NSPerformService` answers NO and
# the menu item does nothing at all. Declaring one anyway would put a dead entry
# in every application's context menu. See CLAUDE.md.

# ---------------------------------------------------------------------------
# What the application actually needs from site-packages.
#
# Resolved through `importlib`, not hardcoded paths: on this machine `fitz` is
# installed into the *user* site-packages and the pyobjc packages into the
# framework's, and a build script that assumed either would silently ship an
# incomplete bundle on any other machine.
# ---------------------------------------------------------------------------
# These are the modules the application imports by name. What actually ships is
# their *closure*, discovered by importing them and asking `sys.modules` what
# landed -- because a hand-written list is wrong the first time anyone adds an
# import, and it was: `ApplicationServices` pulls in `CoreText` and `HIServices`,
# and `AppKit` pulls in `Cocoa`, none of which appear anywhere in `switch/`.
# Missing one does not fail the build; it fails on the machine you gave it to.
SEEDS = (
    "fitz",                 # PyMuPDF. The whole reason the project works (A1).
    "objc",                 # the pyobjc bridge itself
    "AppKit",               # NSPasteboard, NSAttributedString (HTML -> RTF)
    "Foundation",
    "Quartz",               # CGEventTap
    "ApplicationServices",  # the Accessibility API
    "PyObjCTools",
    "fontTools.ttLib",      # embedded font tables, in glyphs.py
    "fontTools.pens.basePen",
    "fontTools.agl",
    "switch.daemon",        # and everything the pipeline itself reaches
    "switch.pipeline",
    "switch.capture",
    "switch.glyphs",
    "switch.infer",
)

# setuptools injects this into every interpreter through a .pth file. It is not a
# dependency of anything here and it is not on the target machine.
NOT_A_DEPENDENCY = {"_distutils_hack", "pkg_resources", "setuptools", "pip"}

# fontTools ships 18MB and this uses three corners of it: `ttLib` to read a
# font's own tables, `pens` to draw an outline, `agl` to name a glyph. cffLib
# stays because PDF embedded fonts are routinely CFF and ttLib loads it to read
# them; misc stays because everything imports it.
FONTTOOLS_DROP = {
    "varLib", "feaLib", "otlLib", "ufoLib", "subset", "designspaceLib",
    "mtiLib", "voltLib", "svgLib", "colorLib", "qu2cu", "cu2qu", "t1Lib",
    "tfmLib", "ttx.py",
}

# Stdlib packages nothing in the pipeline reaches. `sys.stdlib_module_names`
# decides what is stdlib at all -- this only says which of those to leave out.
STDLIB_DROP = {
    "test", "idlelib", "tkinter", "turtledemo", "lib2to3", "distutils",
    "ensurepip", "pydoc_data", "venv", "unittest", "sqlite3", "msilib",
    "curses", "dbm", "asyncio", "xmlrpc", "wsgiref", "zoneinfo", "sunau",
    "wave", "aifc", "chunk", "imaplib", "poplib", "smtpd", "smtplib",
    "nntplib", "telnetlib", "ftplib", "cgi.py", "cgitb.py", "turtle.py",
    "antigravity.py", "this.py", "__hello__.py", "__phello__",
}

# The compiled half of the stdlib. The CJK codecs are 1.7MB of encodings no PDF
# ever reaches this code as -- MuPDF hands back str -- and the _test* modules
# are CPython's own test fixtures.
DYNLOAD_DROP = {
    "_testcapi", "_testinternalcapi", "_testbuffer", "_testimportmultiple",
    "_testmultiphase", "_testclinic", "_ctypes_test", "_xxtestfuzz",
    "xxlimited", "xxlimited_35", "xxsubtype", "_tkinter", "_sqlite3",
    "_codecs_cn", "_codecs_hk", "_codecs_iso2022", "_codecs_jp",
    "_codecs_kr", "_codecs_tw", "_curses", "_curses_panel", "_dbm", "_gdbm",
    "audioop", "nis", "ossaudiodev", "_asyncio", "_zoneinfo",
}

JUNK = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", "*.dist-info", "*.egg-info", "tests",
)

# The bundle's executable has to be a Mach-O binary. A shell script runs
# perfectly well when executed directly, and Launch Services will not launch a
# bundle with one at all -- `open -a` returns success and nothing starts, so the
# Services menu has nothing to deliver to. That is the first reason this is
# compiled.
#
# The second is subtler and is what made an Accessibility grant refuse to stick.
# `execv` replaces the process image, so a stub that execs the system `python3`
# leaves a process whose executable is the Python framework binary. TCC keys the
# grant on the running executable's identity, so the permission the user gave to
# Switch.app applied to a bundle that stopped existing the moment it launched,
# and every launch asked again. The interpreter is therefore *copied into* the
# bundle and signed as part of it, so the process that ends up running is still
# identifiably this application.
LAUNCHER_C = r"""
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char *argv[]) {
    char exe[PATH_MAX];
    uint32_t size = sizeof(exe);
    if (_NSGetExecutablePath(exe, &size) != 0) return 1;

    char macos[PATH_MAX];
    strncpy(macos, exe, sizeof(macos) - 1);
    macos[sizeof(macos) - 1] = 0;
    char *dir = dirname(macos);              /* .../Contents/MacOS */

    char resources[PATH_MAX], runtime[PATH_MAX], interpreter[PATH_MAX];
    snprintf(interpreter, sizeof(interpreter), "%s/python3", dir);
    snprintf(resources, sizeof(resources), "%s/../Resources", dir);
    if (chdir(resources) != 0) return 1;
    if (getcwd(resources, sizeof(resources)) == NULL) return 1;
    snprintf(runtime, sizeof(runtime), "%s/runtime", resources);

    /* The runtime is a copy living inside this bundle. Computed here rather
       than compiled in: baked in as an absolute path, it named the build
       machine's framework and the bundle ran nowhere else. */
    setenv("PYTHONHOME", runtime, 1);

    /* Nothing outside the bundle may satisfy an import. Without this a machine
       that happens to have PyMuPDF in ~/Library/Python would paper over a
       bundle that shipped without it, and the failure would surface only on
       someone else's laptop. */
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PYTHONPATH", resources, 1);

    /* And it must not write bytecode. A .pyc dropped into Contents/Resources
       breaks the bundle's code seal -- "a sealed resource is missing or
       invalid" -- and macOS will not honour a TCC grant for a bundle whose seal
       is broken. The symptom is an Accessibility permission that is granted,
       shows as granted, and is asked for again on every single launch. */
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);

    char **args = calloc(argc + 4, sizeof(char *));
    if (args == NULL) return 1;
    args[0] = interpreter;
    args[1] = "-m";
    args[2] = "switch";
    for (int i = 1; i < argc; i++) args[i + 2] = argv[i];
    args[argc + 2] = NULL;

    execv(interpreter, args);
    return 127;
}
"""


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def build(prefix: Path, universal: bool = False) -> Path:
    app = prefix / "Switch.app"
    contents = app / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"

    if app.exists():
        shutil.rmtree(app)
    macos.mkdir(parents=True)
    resources.mkdir(parents=True)

    # The package itself. `.env` is deliberately *not* copied: it holds the
    # builder's own API key, and a bundle is a thing you hand to someone else.
    # `config.load_env` reads ~/Library/Application Support/Switch/.env instead.
    shutil.copytree(ROOT / "switch", resources / "switch", ignore=JUNK)
    if (ROOT / "REQUIREMENTS.md").exists():
        shutil.copy2(ROOT / "REQUIREMENTS.md", resources / "REQUIREMENTS.md")

    with (contents / "Info.plist").open("wb") as fh:
        plistlib.dump(
            {
                "CFBundleIdentifier": BUNDLE_ID,
                "CFBundleName": "Switch",
                "CFBundleDisplayName": "Switch",
                "CFBundleExecutable": "Switch",
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": "1.0",
                "CFBundleVersion": "1",
                # No Dock icon, no app switcher entry: it is a background agent
                # that happens to need a bundle.
                "LSUIElement": True,
                "LSMinimumSystemVersion": "13.0",
            },
            fh,
        )

    embed_runtime(macos, resources / "runtime")
    embed_packages(resources / "runtime" / "lib" / stdlib_dirname() / "site-packages")
    compile_launcher(macos / "Switch")
    if not universal:
        thin(app)
    sign(app)
    return app


def create_dmg(app: Path, output: Path) -> Path:
    """Put a built app and an Applications shortcut in a compressed DMG."""
    app = app.expanduser().resolve()
    output = output.expanduser().resolve()
    if not app.is_dir():
        raise SystemExit(f"application bundle not found: {app}")

    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="switch-dmg-") as temporary:
        staging = Path(temporary) / "Switch"
        staging.mkdir()
        shutil.copytree(app, staging / app.name, symlinks=True)
        (staging / "Applications").symlink_to("/Applications")
        result = subprocess.run(
            [
                "/usr/bin/hdiutil",
                "create",
                "-volname",
                "Switch",
                "-srcfolder",
                str(staging),
                "-ov",
                "-format",
                "UDZO",
                str(output),
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise SystemExit(f"hdiutil failed:\n{result.stderr.strip()[:400]}")
    return output


def stdlib_dirname() -> str:
    return f"python{sys.version_info.major}.{sys.version_info.minor}"


def embed_runtime(macos: Path, runtime: Path) -> None:
    """Copy the interpreter, its dylib and a trimmed stdlib into the bundle."""
    source_stdlib = Path(sysconfig.get_path("stdlib"))
    target_stdlib = runtime / "lib" / stdlib_dirname()
    target_stdlib.mkdir(parents=True)

    # `sys.stdlib_module_names` is what makes this safe to point at a directory
    # that has had things installed into it. This machine's has spacy's
    # `en_core_web_sm-2.2.5` sitting beside `email` and `json`; an
    # everything-except-a-drop-list copy would have shipped it.
    keep = set(sys.stdlib_module_names)
    for entry in sorted(source_stdlib.iterdir()):
        name = entry.name
        if name in ("lib-dynload", "LICENSE.txt"):
            continue  # handled below / copied unconditionally after the loop
        if name in STDLIB_DROP or entry.stem in STDLIB_DROP:
            continue
        if entry.stem not in keep:
            continue
        if entry.is_dir():
            shutil.copytree(entry, target_stdlib / name, ignore=JUNK)
        elif entry.suffix == ".py":
            shutil.copy2(entry, target_stdlib / name)

    if (source_stdlib / "LICENSE.txt").exists():
        shutil.copy2(source_stdlib / "LICENSE.txt", target_stdlib / "LICENSE.txt")

    dynload = target_stdlib / "lib-dynload"
    dynload.mkdir()
    for so in sorted((source_stdlib / "lib-dynload").glob("*.so")):
        if so.name.split(".")[0] in DYNLOAD_DROP:
            continue
        shutil.copy2(so, dynload / so.name)

    zip_stdlib(target_stdlib)

    embed_interpreter(macos)


def embed_interpreter(macos: Path) -> None:
    """Copy CPython and relocate its shared library when it has one."""
    source = interpreter_binary()
    shutil.copy2(source, macos / "python3")
    (macos / "python3").chmod(0o755)

    dylib = dylib_path(source)
    if dylib is None:
        # Standalone CPython distributions can link the runtime statically into
        # the executable. There is no external load command to relocate, and
        # extension modules resolve their Python symbols from the executable.
        return
    shutil.copy2(dylib, macos / "Python")
    (macos / "Python").chmod(0o755)
    run(
        "/usr/bin/install_name_tool", "-change", str(dylib),
        "@executable_path/Python", str(macos / "python3"),
    )
    run("/usr/bin/install_name_tool", "-id", "@executable_path/Python",
        str(macos / "Python"))


def interpreter_binary() -> Path:
    """The binary that *is* the interpreter, not the one that launches it.

    On a python.org framework build `bin/python3` is a stub whose whole job is to
    `posix_spawn` `<prefix>/Resources/Python.app/Contents/MacOS/Python` -- the app
    wrapper exists so an interpreter can be a GUI process. Copying the stub into
    the bundle copies the spawn with it, and it then looks for `Python.app`
    underneath whatever PYTHONHOME says, which here is the bundle's own runtime
    directory, where no such thing exists. The failure is
    `posix_spawn: .../Resources/Python.app/Contents/MacOS/Python: Undefined
    error: 0`, which names a path that was never going to be there.

    Copying the real binary skips the spawn entirely -- and it is also what keeps
    the TCC identity intact, since nothing replaces the process image.
    """
    app_binary = Path(sys.prefix) / "Resources/Python.app/Contents/MacOS/Python"
    if app_binary.exists():
        return app_binary
    return Path(getattr(sys, "_base_executable", None) or sys.executable).resolve()


def zip_stdlib(stdlib: Path) -> None:
    """Compile the pure-Python stdlib into `lib/python311.zip` and drop the source.

    `<prefix>/lib/python3NN.zip` is a path CPython puts on `sys.path` itself, so
    nothing has to be configured for this to be found -- it is the same mechanism
    the embeddable distributions use. 7.9MB of source becomes 3.7MB of deflated
    bytecode.

    Only the stdlib. `lib-dynload` is Mach-O and `site-packages` is left alone:
    pyobjc locates its frameworks relative to `__file__`, and a module inside a
    zip does not have a real one.
    """
    archive = stdlib.parent / f"python{sys.version_info.major}{sys.version_info.minor}.zip"
    sources = [
        p for p in stdlib.rglob("*.py")
        if "lib-dynload" not in p.parts and "site-packages" not in p.parts
    ]

    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for source in sources:
            cached = source.with_suffix(".pyc")
            try:
                py_compile.compile(str(source), cfile=str(cached), doraise=True)
            except py_compile.PyCompileError:
                continue  # a stdlib module this Python cannot compile is not ours to fix
            bundle.write(cached, str(source.relative_to(stdlib).with_suffix(".pyc")))
            cached.unlink()
            source.unlink()

    # Whatever is left is data the stdlib reads at runtime -- but an empty tree
    # of directories is just noise in the code seal.
    for directory in sorted(stdlib.rglob("*"), key=lambda p: -len(p.parts)):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def dylib_path(binary: Path) -> Path | None:
    """The `Python` dylib `binary` links against, read out of its load commands."""
    out = subprocess.run(
        ["/usr/bin/otool", "-L", str(binary)], capture_output=True, text=True
    ).stdout
    for line in out.splitlines():
        candidate = line.strip().split(" (")[0]
        if candidate.endswith("/Python") and Path(candidate).exists():
            return Path(candidate)
    return None


def site_package_source(module_path: str) -> tuple[str, Path] | None:
    """Return the top-level import name and source represented by a module file."""
    prefix, marker, tail = module_path.partition("site-packages/")
    if not marker or not tail:
        return None
    top = tail.split("/", 1)[0]
    source = Path(prefix) / "site-packages" / top
    name = Path(top).stem if top.endswith(".py") else top
    return name, source


def dependency_closure() -> dict[str, Path]:
    """Import the seeds in a subprocess and report every package that got loaded.

    A subprocess because this build script has already imported things of its
    own, and because the answer has to be about a clean interpreter.
    """
    probe = (
        "import sys, importlib\n"
        "from package import site_package_source\n"
        f"for name in {SEEDS!r}:\n"
        "    importlib.import_module(name)\n"
        "found = {}\n"
        "for module in list(sys.modules.values()):\n"
        "    path = getattr(module, '__file__', None)\n"
        "    if not path or 'site-packages' not in path:\n"
        "        continue\n"
        "    source = site_package_source(path)\n"
        "    if source is not None:\n"
        "        found.setdefault(source[0], str(source[1]))\n"
        "print(repr(found))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, cwd=ROOT
    )
    if result.returncode != 0:
        raise SystemExit(
            "could not import the application's dependencies -- "
            f"`pip3 install -r requirements.txt`?\n{result.stderr.strip()[-800:]}"
        )
    found: dict[str, str] = eval(result.stdout.strip())  # noqa: S307 - our own repr
    return {
        name: Path(source)
        for name, source in sorted(found.items())
        if name not in NOT_A_DEPENDENCY
    }


def embed_packages(site: Path) -> None:
    """Copy the discovered dependency closure into the bundle's site-packages."""
    site.mkdir(parents=True)
    for name, source in dependency_closure().items():
        if source.is_file():
            shutil.copy2(source, site / source.name)
            continue
        if not source.is_dir():
            raise SystemExit(f"dependency source not found: {source}")
        ignore = JUNK
        if name == "fontTools":
            ignore = shutil.ignore_patterns(
                "__pycache__", "*.pyc", "*.dist-info", *FONTTOOLS_DROP
            )
        shutil.copytree(source, site / name, ignore=ignore)


def compile_launcher(target: Path) -> None:
    """Compile the Mach-O stub that Launch Services will actually launch."""
    source = target.parent / "launcher.c"
    source.write_text(LAUNCHER_C)
    result = subprocess.run(
        ["/usr/bin/cc", "-O2", "-o", str(target), str(source)],
        capture_output=True,
        text=True,
    )
    source.unlink(missing_ok=True)
    if result.returncode != 0:
        raise SystemExit(f"could not compile the launcher:\n{result.stderr}")
    target.chmod(0o755)


def thin(app: Path) -> None:
    """Drop every architecture but this machine's.

    python.org ships universal binaries and half of that weight is x86_64 the
    target will never execute. Worth about 20MB across the dylib, lib-dynload
    and pyobjc's extensions. `--universal` keeps both; nothing else changes.
    """
    import platform

    arch = platform.machine()
    for path in app.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix not in (".so", ".dylib") and path.name not in ("Python", "python3"):
            continue
        listing = subprocess.run(
            ["/usr/bin/lipo", "-archs", str(path)], capture_output=True, text=True
        )
        archs = listing.stdout.split()
        if listing.returncode != 0 or arch not in archs or len(archs) < 2:
            continue
        subprocess.run(
            ["/usr/bin/lipo", str(path), "-thin", arch, "-output", str(path)],
            capture_output=True,
        )


def sign(app: Path) -> None:
    """Ad-hoc signature. Unsigned bundles are registered but not offered.

    Ad-hoc is enough for a bundle built on the machine that runs it. It is *not*
    enough for one that is downloaded: Gatekeeper checks the quarantine bit and
    refuses. Distributing this needs a Developer ID certificate,
    `--options runtime`, and `notarytool submit` -- none of which is done here.
    """
    run("/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app))


def run(*command: str) -> None:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise SystemExit(f"{command[0]} failed:\n{result.stderr.strip()[:400]}")


def register(app: Path) -> str:
    """Tell Launch Services the bundle exists, so the Services menu picks it up."""
    lsregister = (
        "/System/Library/Frameworks/CoreServices.framework/Frameworks"
        "/LaunchServices.framework/Support/lsregister"
    )
    if not Path(lsregister).exists():
        return "lsregister not found; log out and back in to pick up the Services"
    result = subprocess.run(
        [lsregister, "-f", str(app)], capture_output=True, text=True
    )
    if result.returncode != 0:
        return f"lsregister failed: {result.stderr.strip()[:200]}"
    # The Services menu is cached per session; this is what refreshes it without
    # logging out.
    subprocess.run(["/usr/bin/pkill", "-u", str(os.getuid()), "pbs"],
                   capture_output=True)
    return "registered"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="package.py", description=__doc__)
    parser.add_argument(
        "--prefix",
        type=Path,
        default=Path.home() / "Applications",
        help="where to write Switch.app (default ~/Applications)",
    )
    parser.add_argument(
        "--universal",
        action="store_true",
        help="keep every architecture python.org shipped (roughly +20MB)",
    )
    parser.add_argument(
        "--no-register", action="store_true", help="build only, do not register"
    )
    parser.add_argument(
        "--dmg",
        action="store_true",
        help="also create Switch.dmg beside the application bundle",
    )
    parser.add_argument(
        "--dmg-output",
        type=Path,
        help="DMG output path (implies --dmg; default <prefix>/Switch.dmg)",
    )
    args = parser.parse_args(argv)

    args.prefix.mkdir(parents=True, exist_ok=True)
    app = build(args.prefix, universal=args.universal)
    size = sum(f.stat().st_size for f in app.rglob("*") if f.is_file())
    print(app)
    print(f"{size / 1e6:.1f} MB")
    if args.dmg or args.dmg_output:
        dmg = create_dmg(app, args.dmg_output or args.prefix / "Switch.dmg")
        print(dmg)
    if not args.no_register:
        print(register(app))
    return 0


if __name__ == "__main__":
    sys.exit(main())
