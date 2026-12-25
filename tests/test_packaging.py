"""Checks on the files themselves, not the code they contain.

A CRLF line ending in a shell script is invisible in every editor and turns
`sudo ./install.sh` into "No such file or directory", because the kernel
reads the shebang as `/bin/bash\r`. It cost a round trip once; it should not
cost a second one.
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from common import check, finish, note, section  # noqa: E402

TEXT_SUFFIXES = (".py", ".sh", ".md", ".conf", ".yaml", ".yml", ".txt",
                 ".service", ".svg", ".html", ".in", ".dist")
SKIP_DIRS = {"__pycache__", ".git"}

# Files that must be directly executable on the Pi.
SCRIPTS = [
    "install.sh",
    "examples/drs240-event.sh",
    "bin/drs240",
    "bin/drs240-snmp",
    "bin/drs240-ups-snmp",
    "bin/drs240-extend",
    "tests/run_all.py",
    "librenms/apply-to-librenms.sh",
]


if not os.path.exists(os.path.join(ROOT, "install.sh")):
    # /opt/drs240 has neither install.sh nor the shipped config, only yours.
    print("not a source tree; nothing to check here")
    sys.exit(0)


def walk_text_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = os.path.join(dirpath, name)
            if name.endswith(TEXT_SUFFIXES) or os.path.relpath(
                    path, ROOT).replace("\\", "/") in SCRIPTS:
                yield path


section("no CRLF anywhere in the tree")
offenders = []
for path in walk_text_files():
    with open(path, "rb") as handle:
        if b"\r\n" in handle.read():
            offenders.append(os.path.relpath(path, ROOT).replace("\\", "/"))
check("files with CRLF line endings", offenders, [])
if offenders:
    note("fix with: sed -i 's/\\r$//' " + " ".join(offenders))

section("every script has a clean LF shebang")
for rel in SCRIPTS:
    path = os.path.join(ROOT, rel)
    if not os.path.exists(path):
        check("%s exists" % rel, False, True)
        continue
    with open(path, "rb") as handle:
        first = handle.readline()
    ok = first.startswith(b"#!") and first.endswith(b"\n") \
        and not first.endswith(b"\r\n")
    check("%s" % rel, ok, True)
    if not ok:
        note("first line was %r" % first)

section("no tabs in Python sources")
tabbed = []
for path in walk_text_files():
    if not path.endswith(".py"):
        continue
    with open(path, "rb") as handle:
        if b"\t" in handle.read():
            tabbed.append(os.path.relpath(path, ROOT).replace("\\", "/"))
check("python files containing tabs", tabbed, [])

section("the shipped files parse and cover every accessor")
import configparser  # noqa: E402

from drs240 import config as config_module  # noqa: E402

SHARED = os.path.join(ROOT, "etc", "drs240.conf")
UNIT = os.path.join(ROOT, "etc", "unit.conf.dist")

cfg = config_module.load(SHARED, overlay=UNIT, unit="ups1")
properties = [name for name in dir(type(cfg))
              if isinstance(getattr(type(cfg), name, None), property)]
failures = []
for name in sorted(properties):
    try:
        getattr(cfg, name)
    except Exception as exc:
        failures.append("%s: %s" % (name, exc))
check("accessors that raise on the shipped templates", failures, [])
note("%d settings checked" % len(properties))

section("every setting is documented in the one file it belongs in")
# Two files that both offer a setting is how nobody knows which one to edit.


def settings(path):
    parser = configparser.ConfigParser()
    parser.read(path, encoding="utf-8")
    return {(name, option) for name in parser.sections()
            for option in parser.options(name)}


known = {(name, option) for name, options in config_module.DEFAULTS.items()
         for option in options}
check("settings offered in both files",
      sorted(settings(SHARED) & settings(UNIT)), [])
check("settings in a file that ignores them", cfg.warnings, [])
check("settings documented in neither",
      sorted(known - settings(SHARED) - settings(UNIT)),
      [("poll", "state_file")])
note("state_file is derived from the unit name; nobody needs to set it")

section("the optional examples in the unit template work when uncommented")
with open(UNIT, encoding="utf-8") as handle:
    text = handle.read()
_head, _mark, optional = text.partition("\n#[poll]\n")
with tempfile.TemporaryDirectory() as directory:
    path = os.path.join(directory, "ups1.conf")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(_head + "\n[poll]\n" + optional.replace("#", ""))
    changed = config_module.load(SHARED, overlay=path, unit="ups1")
check("they are read", (changed.interval, changed.notify_to),
      (30.0, ["rack-a@example.org"]))
check("  and allowed in this file", changed.warnings, [])

section("systemd is told which exit status not to retry")
from drs240 import cli  # noqa: E402

with open(os.path.join(ROOT, "systemd", "drs240d.service"),
          encoding="utf-8") as handle:
    check("RestartPreventExitStatus matches EX_CONFIG",
          "\nRestartPreventExitStatus=%d\n" % cli.EX_CONFIG in handle.read(),
          True)

section("the repository describes no particular installation")
check("no unit files shipped",
      [name for name in os.listdir(os.path.join(ROOT, "etc"))
       if name not in ("drs240.conf", "unit.conf.dist", "needrestart",
                       "units")], [])

sys.exit(finish("PACKAGING"))
