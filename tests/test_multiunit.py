"""Several DRS-240s on one RS485 bus.

The thing that can actually go wrong here is sharing: two pollers must share
one serial master (so the 50 ms request spacing still holds across units) while
sharing nothing else -- not the state file, not the event detector, not the
on-battery counters. Everything below is about that boundary.
"""

import configparser
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sim  # noqa: E402
from common import check, finish, note, section  # noqa: E402

sim.install()

from drs240 import config as config_module  # noqa: E402
from drs240 import daemon  # noqa: E402
from drs240.modbus import RtuMaster  # noqa: E402

UNIT_A = """\
[modbus]
slave_id = 0x83

[snmp]
port = 1161

[ups]
name = Rack A

[notify]
subject = [{unit}] {severity}: {title}
"""

UNIT_B = """\
[modbus]
slave_id = 0x82

[snmp]
port = 1162

[ups]
name = Rack B
"""


def write_tree():
    """A config tree: drs240.conf plus units/a.conf and units/b.conf."""
    root = tempfile.mkdtemp()
    base = os.path.join(root, "drs240.conf")
    with open(base, "w") as handle:
        handle.write("[modbus]\nport = simulated\nmin_interval = 0\n"
                     "slave_id = 0x83\n\n[smtp]\nhost = mail.example.com\n")
    os.mkdir(os.path.join(root, "units"))
    for name, body in (("a", UNIT_A), ("b", UNIT_B)):
        with open(os.path.join(root, "units", "%s.conf" % name), "w") as handle:
            handle.write(body)
    return base


# --------------------------------------------------------------------------
section("config layering")

base_path = write_tree()
units = config_module.load_units(base_path)

check("two units found", [u.unit for u in units], ["a", "b"])
check("slave_id comes from the unit file", [u.slave_id for u in units],
      [0x83, 0x82])
check("port is inherited from drs240.conf",
      [u.port for u in units], ["simulated", "simulated"])
check("smtp host is inherited", units[1].smtp_host, "mail.example.com")
check("snmp ports differ", [u.snmp_port for u in units], [1161, 1162])
check("state files are derived from the unit name",
      [os.path.basename(u.state_file) for u in units],
      ["state-a.json", "state-b.json"])
check("unit sets its own [ups] name",
      [u.get("ups", "name") for u in units], ["Rack A", "Rack B"])
note("b.conf has no [notify] section, so it inherits the shared default")
check("subject overridden only where set",
      units[0].notify_subject != units[1].notify_subject, True)

section("a single-unit tree still has exactly one unit")
lone = tempfile.mkdtemp()
lone_path = os.path.join(lone, "drs240.conf")
with open(lone_path, "w") as handle:
    handle.write("[modbus]\nport = simulated\n")
only = config_module.load_units(lone_path)
check("one unit", len(only), 1)
check("named default", only[0].unit, "default")
check("keeps the plain state file path",
      os.path.basename(only[0].state_file), "state.json")

# --------------------------------------------------------------------------
section("two pollers, one shared bus master")

sim.reset()
sim.SLAVES.add(0x82)

for unit in units:
    unit._parser.set("poll", "state_file",
                     os.path.join(tempfile.mkdtemp(),
                                  "state-%s.json" % unit.unit))

master = RtuMaster(port="simulated", min_interval=0, retries=0)
pollers = [daemon.Poller(unit, master=master) for unit in units]

check("both pollers share one master",
      pollers[0].master is pollers[1].master, True)
check("but address different slaves",
      [p.device.slave_id for p in pollers], [0x83, 0x82])
check("and keep separate counters",
      pollers[0].ups is not pollers[1].ups, True)
check("and separate event detectors",
      pollers[0].detector is not pollers[1].detector, True)

states = []
for poller in pollers:
    state = poller.poll_once()
    daemon.write_state_atomic(poller.config.state_file, state)
    states.append(state)

check("both polls succeeded", [s["ok"] for s in states], [True, True])
check("each state is tagged with its unit",
      [s["unit"] for s in states], ["a", "b"])
check("each state records its own slave",
      [s["slave_id"] for s in states], [0x83, 0x82])
check("state files are distinct paths",
      pollers[0].config.state_file != pollers[1].config.state_file, True)
for poller in pollers:
    on_disk = daemon.read_state(poller.config.state_file)
    check("  %s reads back its own state" % poller.unit,
          on_disk["unit"], poller.unit)

section("one unit failing does not take the other down")
# The real failure is a supply that stops answering: its poller closes the
# shared port, and the other unit's next transaction has to reopen it rather
# than inherit the error.
sim.SLAVES.discard(0x82)
bad = pollers[1].poll_once()
check("b now fails", bad["ok"], False)
check("the shared port was closed", master.is_open, False)
good = pollers[0].poll_once()
check("a still polls fine", good["ok"], True)
check("a's error count is untouched", good["poll_errors"], 0)
check("b's error count went up", bad["poll_errors"], 1)
sim.SLAVES.add(0x82)

section("concurrent polling is serialised by the master")
# Without the lock in RtuMaster the two threads would interleave their frames
# and the responses would fail CRC or come back from the wrong slave.
sim.reset()
sim.SLAVES.add(0x82)
results = {}


def hammer(poller):
    ok = True
    for _ in range(5):
        if not poller.poll_once().get("ok"):
            ok = False
    results[poller.unit] = ok


threads = [threading.Thread(target=hammer, args=(p,)) for p in pollers]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join(30)

check("every poll on both units succeeded", results, {"a": True, "b": True})

section("a per-unit process resolves its own layered config")
# The SNMP helpers run one process per supply. They used to be handed
# DRS240_CONFIG=.../units/<name>.conf, but load() stops at the first file that
# exists, so the unit file was read INSTEAD of drs240.conf -- the helper lost
# [poll] state_file, looked for /run/drs240/state.json, found nothing and
# served "communications lost" against a perfectly healthy poller.
os.environ["DRS240_CONFIG"] = base_path
try:
    os.environ["DRS240_UNIT"] = "b"
    picked = config_module.load_unit()
    check("picks the unit named in $DRS240_UNIT", picked.unit, "b")
    check("  with that unit's state file",
          os.path.basename(picked.state_file), "state-b.json")
    check("  and the SHARED settings still layered in",
          (picked.port, picked.smtp_host), ("simulated", "mail.example.com"))
    check("  and that unit's own slave", picked.slave_id, 0x82)

    os.environ.pop("DRS240_UNIT")
    check("no DRS240_UNIT falls back to the first unit",
          config_module.load_unit().unit, "a")
    check("an explicit name wins", config_module.load_unit("b").unit, "b")

    try:
        config_module.load_unit("nope")
        bad = None
    except KeyError as exc:
        bad = str(exc)
    check("an unknown unit raises, listing what exists",
          bad is not None and "a" in bad and "b" in bad, True)
finally:
    os.environ.pop("DRS240_UNIT", None)
    os.environ.pop("DRS240_CONFIG", None)

section("the unit reaches the notification")
# {unit} in a subject template and the "Unit:" body line are the only way to
# tell two identical supplies apart in a mailbox. render_subject() swallows a
# bad template and falls back, so a missing field would degrade silently.
from drs240 import events as ev  # noqa: E402
from drs240 import notify, upsmib  # noqa: E402

sim.reset()
sim.SLAVES.add(0x82)
state_b = pollers[1].poll_once()
event = ev.EventDetector().startup_event(state_b)

subject = notify.render_subject("[{unit}] {severity}: {title}", event,
                                "testhost", state_b.get("info", {}))
check("{unit} resolves in the subject", subject.startswith("[b] "), True)
check("no fallback was used", ": " in subject and "{" not in subject, True)

body = notify.render_body(event, upsmib.UpsProfile(), "testhost")
check("body names the unit", "Unit:              b" in body, True)

state_a = pollers[0].poll_once()
state_a["unit"] = "default"
lone_event = ev.EventDetector().startup_event(state_a)
lone_body = notify.render_body(lone_event, upsmib.UpsProfile(), "testhost")
check("single-unit body has no Unit line", "Unit:" in lone_body, False)
note("a one-supply install reads exactly as it did before")

section("every log line about a unit names that unit")
# Two identical supplies on one bus, and a warning that does not say which
# one it came from sends you to the wrong PSU -- which is exactly what
# "drs240.device: SCALING_FACTOR unreadable" did. The unit rides in the
# logger name rather than in each message, so no call site can leave it out.
import logging  # noqa: E402


class Capture(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.records = []

    def emit(self, record):
        self.records.append(record)


captured = Capture()
drs_log = logging.getLogger("drs240")
previous_level = drs_log.level
drs_log.addHandler(captured)
drs_log.setLevel(logging.DEBUG)
try:
    sim.reset()
    sim.SLAVES.add(0x82)
    for poller in pollers:
        poller._connected = False
        poller._last_error = None
        poller._errors_since_ok = 0
        poller.device._factors_unreadable = False
        poller.poll_once()
    # Then take one supply off the bus and let it fail several times over,
    # every one of them down the same reconnect path, so the error text is
    # identical each cycle -- which is the case the journal was drowning in.
    sim.SLAVES.discard(0x82)
    pollers[1]._connected = False
    for _ in range(3):
        pollers[1].poll_once()
finally:
    drs_log.removeHandler(captured)
    drs_log.setLevel(previous_level)
    sim.SLAVES.add(0x82)

check("the pollers logged something at all", bool(captured.records), True)
stray = sorted({r.name for r in captured.records
                if r.name.rsplit(".", 1)[-1] not in ("a", "b")})
check("no line fell back to a logger without a unit", stray, [])
components = sorted({r.name.rsplit(".", 1)[0] for r in captured.records})
check("each layer keeps its own name under the unit",
      all(c.startswith("drs240.") for c in components), True)
note("logger names seen: %s" % ", ".join(sorted({r.name
                                                 for r in captured.records})))

failures = [r for r in captured.records if r.name.endswith(".b")
            and r.levelno >= logging.WARNING
            and "failed:" in r.getMessage()]
repeats = [r for r in captured.records if r.levelno == logging.DEBUG
           and "failed again" in r.getMessage()]
check("a supply that drops off the bus warns once", len(failures), 1)
check("  and the two identical repeats go to debug", len(repeats), 2)
note("a dead bus fails every cycle; one line a minute keeps it visible "
     "without burying the rest")

sys.exit(finish("MULTI-UNIT"))
