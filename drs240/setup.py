"""`drs240 setup`: find the supplies on the bus and create their unit files."""

import os
import re
import shutil
import subprocess

from . import config as config_module
from .device import DRS240, probe
from .modbus import ModbusError
from .upsmib import parse_number

# The same file someone writing a unit by hand starts from, so a generated one
# carries the same explanations.
TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "etc", "unit.conf.dist")

NOTHING_FOUND = """
No supply answered. Check:
  - RJ45 pin 7 -> A+ and pin 6 -> B- (try swapping them), pin 8 -> GND
  - the adapter's switch is set to RS485
  - the supply has mains or battery power
  - [modbus] port in drs240.conf is the right serial device
See docs/WIRING.md."""


def ask(prompt, default="", problem=lambda answer: None):
    while True:
        answer = input("  %s%s: " % (
            prompt, " [%s]" % default if default else "")).strip() or default
        complaint = problem(answer)
        if not complaint:
            return answer
        print("    %s" % complaint)


def confirm(prompt):
    return ask(prompt + " [Y/n]").lower() in ("", "y", "yes")


def systemctl(*args):
    """True if it worked. False too where there is no systemd to ask."""
    return (shutil.which("systemctl") is not None
            and subprocess.run(("systemctl",) + args).returncode == 0)


def first_free(candidates, used):
    return next(c for c in candidates if c not in used)


def render(template, values):
    """The template with these keys set. Each occurs in it exactly once."""
    for key, value in values.items():
        # configparser reads % as the start of an interpolation.
        line = "%s = %s" % (key, str(value).replace("%", "%%"))
        template, count = re.subn(r"(?m)^%s =.*$" % re.escape(key),
                                  lambda _match: line, template)
        if count != 1:
            raise RuntimeError("%s sets %s %d times" % (TEMPLATE, key, count))
    return template


def write_new(path, text):
    """Create a unit file, never replacing one. It holds the community."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    try:
        shutil.chown(path, group="drs240")
    except (LookupError, AttributeError):
        print("  ! no drs240 group; run install.sh so the service can read %s"
              % path)


def describe(master, slave_id, model):
    """Enough to tell which of several identical supplies this one is."""
    device = DRS240(master, slave_id=slave_id)
    try:
        info = device.connect()
        now = device.read_measurements()
    except ModbusError as exc:
        return "%s  (could not read the rest: %s)" % (model, exc)
    return "%s  serial %s  output %.1f V %.1f A, battery %.1f V" % (
        info.get("model") or model or "unknown model",
        info.get("serial") or "unreadable", now["vout"], now["iout"],
        now["vbat"])


def ask_about(slave_id, description, names, ports):
    print("\n0x%02X  %s" % (slave_id, description))

    def bad_name(answer):
        if not config_module.UNIT_NAME.fullmatch(answer):
            return "Letters, digits, - and _ only."
        if answer.lower() in names:
            return "That name is taken."

    def bad_capacity(answer):
        value = parse_number(answer)
        if value is None or value < 0:
            return "A number of amp-hours, or 0."

    def bad_port(answer):
        if not answer.isdigit() or int(answer) not in config_module.SNMP_PORTS:
            return "A number from 1024 to 65535."
        if int(answer) in ports:
            return "That port is taken."

    name = ask("Short name, used in logs, mail and SNMP",
               first_free(("ups%d" % n for n in range(1, 100)), names),
               bad_name)
    return name, {
        "slave_id": "0x%02X" % slave_id,
        "name": ask("Description", name),
        "attached_devices": ask("What does it power? (optional)"),
        "battery_capacity_ah": "%g" % parse_number(ask(
            "Battery capacity in Ah (0 = unknown, no runtime estimate)", "0",
            bad_capacity)),
        "port": ask("SNMP port", str(first_free(range(1161, 65536), ports)),
                    bad_port),
    }


def ask_about_snmp(like):
    """What the agents have in common, so asked once and not per supply."""
    print("\nSNMP access")

    def bad_sources(answer):
        if not all(config_module.SNMP_SOURCE.fullmatch(source)
                   for source in answer.replace(",", " ").split()):
            return "IP addresses, networks or host names, comma-separated."

    def bad_community(answer):
        if not config_module.SNMP_COMMUNITY.fullmatch(answer):
            return "No spaces, quotes or #."

    known = [s for s in like.snmp_allow if s != "127.0.0.1"]
    pollers = ask("Address of your SNMP poller, e.g. LibreNMS",
                  ", ".join(known) or "127.0.0.1", bad_sources)
    sources = dict.fromkeys(["127.0.0.1"] + pollers.replace(",", " ").split())
    return {
        "allow": ", ".join(sources),
        "community": ask("SNMP community", like.snmp_community, bad_community),
        "location": ask("Location (optional)", like.get("snmp", "location")),
    }


def configure(base, units, master):
    """Scan, ask, write. Returns the paths of the files created."""
    print("Scanning %s ..." % base.port)
    found = probe(master)
    if not found:
        print(NOTHING_FOUND)
        return []

    by_address = {unit.slave_id: unit for unit in units}
    new = []
    # Highest first: 0x83 is how one ships, so that is the first supply and the
    # strapped ones follow, in the order docs/WIRING.md numbers them.
    for slave_id, _manufacturer, model in reversed(found):
        unit = by_address.pop(slave_id, None)
        if unit:
            print("  0x%02X  already configured as %s" % (slave_id, unit.unit))
        else:
            description = describe(master, slave_id, model)
            print("  0x%02X  new: %s" % (slave_id, description))
            new.append((slave_id, description))
    for unit in by_address.values():
        print("  0x%02X  %s is configured but did not answer; left as it is"
              % (unit.slave_id, unit.unit))
    print("Not all there? Two supplies on one address cannot be told apart; "
          "every one\nafter the first needs its address strapped on CN1. See "
          "docs/WIRING.md.")
    if not new:
        print("\nNothing new to configure.")
        return []

    # Lower case, so ups1 and UPS1 cannot both exist.
    names = {unit.unit.lower() for unit in units}
    ports = {unit.snmp_port for unit in units}
    answers = []
    for slave_id, description in new:
        name, values = ask_about(slave_id, description, names, ports)
        names.add(name.lower())
        ports.add(int(values["port"]))
        answers.append((name, values))
    shared = ask_about_snmp(units[0] if units else base)

    directory = config_module.units_dir(base.path)
    paths = [os.path.join(directory, name + ".conf") for name, _ in answers]
    print("\nThis will create:")
    for path in paths:
        print("  %s" % path)
    if not confirm("Go ahead?"):
        print("Nothing written.")
        return []
    with open(TEMPLATE, encoding="utf-8") as handle:
        template = handle.read()
    for path, (_name, values) in zip(paths, answers):
        write_new(path, render(template, dict(values, **shared)))
    return paths


def run(base, units, master):
    # One bus, one master: scanning while drs240d polls corrupts both.
    was_running = systemctl("is-active", "--quiet", "drs240d")
    if was_running:
        if not confirm("drs240d is using the bus. Stop it while scanning?"):
            return 1
        systemctl("stop", "drs240d")
    written = []
    try:
        written = configure(base, units, master)
    finally:
        master.close()
        start = was_running or (written and confirm("Start monitoring now?"))
        if start and not systemctl("start", "drs240d"):
            print("drs240d did not start. See: journalctl -u drs240d -n 20")
    if not written:
        return 0 if units else 1

    print("\nDone. Each UPS is its own SNMP device on this host:")
    for unit in config_module.load_units(base.path):
        print("  %-16s port %d   snmpwalk -v2c -c %s localhost:%d "
              ".1.3.6.1.2.1.33"
              % (unit.unit, unit.snmp_port, unit.snmp_community,
                 unit.snmp_port))
    print("To change anything, edit the files above and run:\n"
          "  sudo systemctl restart drs240d")
    return 0
