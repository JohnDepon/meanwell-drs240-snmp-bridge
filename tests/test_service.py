"""From an empty install to a running service.

What the service does without any unit files, how settings find their one
right file, what `drs240 setup` writes, and how drs240d looks after the snmpd
processes it runs.
"""

import builtins
import contextlib
import io
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sim  # noqa: E402
from common import check, finish, note, section  # noqa: E402

sim.install()

from drs240 import agent, cli, daemon, setup  # noqa: E402
from drs240 import config as config_module  # noqa: E402
from drs240.modbus import RtuMaster  # noqa: E402

SHARED = "[modbus]\nport = simulated\nmin_interval = 0\nretries = 0\n"


def tree(shared=SHARED, **units):
    root = tempfile.mkdtemp()
    os.mkdir(os.path.join(root, "units"))
    for path, body in [("drs240.conf", shared)] + [
            (os.path.join("units", name + ".conf"), text)
            for name, text in units.items()]:
        with open(os.path.join(root, path), "w", encoding="utf-8") as handle:
            handle.write(body)
    return os.path.join(root, "drs240.conf")


def unit(slave="0x83", port=1161, more=""):
    return "[modbus]\nslave_id = %s\n[snmp]\nport = %s\n%s" % (slave, port,
                                                               more)


def refusal(path):
    try:
        config_module.load_units(path)
    except config_module.ConfigError as exc:
        return str(exc)
    return None


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append((record.levelname, record.name,
                           record.getMessage()))


captured = Capture()
logging.getLogger().addHandler(captured)
logging.getLogger().setLevel(logging.INFO)


# --------------------------------------------------------------------------
section("no unit files: refuse to start, and say what to do")
empty = tree()
for command in ("daemon", "units", "read"):
    captured.lines.clear()
    check("`%s` exits with EX_CONFIG" % command,
          cli.main(["-c", empty, command]), 78)
    check("  after one warning", [line[0] for line in captured.lines],
          ["WARNING"])
message = captured.lines[0][2]
check("it names the directory", config_module.units_dir(empty) in message,
      True)
check("and the command that fills it", "drs240 setup" in message, True)
check("the event names drs240.conf refers to can still be listed",
      cli.main(["-c", empty, "notify", "--list-events"]), 0)


section("every setting has one home")
misplaced = tree(SHARED + "slave_id = 0x80\n[ups]\nname = Everyone\n"
                 "[poll]\nstate_file = /run/drs240/state.json\n",
                 ups1=unit(more="[log]\nlevel = DEBUG\n[poll]\ninterval = 5\n"),
                 ups2=unit("0x82", 1162))
units = config_module.load_units(misplaced)
check("a unit setting in drs240.conf is not inherited",
      [(u.slave_id, u.get("ups", "name")) for u in units],
      [(0x83, "DRS-240 DC UPS"), (0x82, "DRS-240 DC UPS")])
check("  so two units cannot share a state file",
      len({u.state_file for u in units}), 2)
check("a shared setting in a unit file is not used",
      units[0].log_level, "INFO")
check("a default can still be overridden for one unit",
      [u.interval for u in units], [5.0, 10.0])
check("the strays are named, in one warning per file",
      [w.count("[") for w in units[0].warnings], [3, 1])
note(units[0].warnings[0])

section("configs that cannot work are refused by name")
for label, units_, expect in (
        ("two units on one address",
         dict(ups1=unit(), ups2=unit(port=1162)), "0x83"),
        ("two units on one port",
         dict(ups1=unit(), ups2=unit("0x82")), "1161"),
        ("an address no DRS-240 can have", dict(ups1=unit("0x84")), "0x80"),
        ("an address that is not a number", dict(ups1=unit("x")), "slave_id"),
        ("a privileged port", dict(ups1=unit(port=161)), "1024"),
        ("a community that would break snmpd.conf",
         dict(ups1=unit(more="community = a b\n")), "community"),
        ("an empty allow list", dict(ups1=unit(more="allow =\n")), "allow"),
        ("a bare percent sign",
         dict(ups1=unit(more="[ups]\nname = 50% load\n")), "%%"),
        ("a name that is not one word", {"my ups": unit()}, "file name")):
    said = refusal(tree(**units_)) or ""
    check(label, expect in said and "ups" in said, True)

# --------------------------------------------------------------------------
section("setup writes a file for each supply it finds")
sim.reset()
sim.SLAVES.add(0x82)
setup.systemctl = lambda *args: False


def run_setup(path, answers):
    """Run it with these typed in. Returns (exit status, what it printed)."""
    answers = iter(answers)
    real, out = builtins.input, io.StringIO()

    def typed(prompt):
        out.write(prompt + "\n")
        return next(answers)

    builtins.input = typed
    try:
        with contextlib.redirect_stdout(out):
            status = setup.run(config_module.load(path),
                               config_module.load_units(path),
                               RtuMaster(port="simulated", min_interval=0,
                                         retries=0))
    finally:
        builtins.input = real
    left = list(answers)
    if left:
        out.write("UNUSED ANSWERS: %r" % left)
    return status, out.getvalue()


fresh = tree()
os.rmdir(config_module.units_dir(fresh))
status, printed = run_setup(fresh, [
    # 0x83, the one as shipped, comes first: a refused name, then a good one.
    "primary ups", "primary-ups", "Main cabinet", "50% of rack A", "50Ah", "",
    # 0x82: every default but the name, after one that is taken.
    "Primary-UPS", "backup-ups", "", "", "", "1161", "",
    # SNMP, then go ahead, then start the service.
    "192.0.2.5", "s3cret", "Athens", "y", "n"])
check("finished", status, 0)
check("asked nothing more or less", "UNUSED" in printed, False)
units = config_module.load_units(fresh)
check("one unit per supply, named as asked", [u.unit for u in units],
      ["backup-ups", "primary-ups"])
check("  at the address each answered on", [u.slave_id for u in units],
      [0x82, 0x83])
check("  on a port each", [u.snmp_port for u in units], [1162, 1161])
check("  with its own details",
      [(u.get("ups", "name"), u.get("ups", "attached_devices"),
        u.get("ups", "battery_capacity_ah")) for u in units],
      [("backup-ups", "", "0"), ("Main cabinet", "50% of rack A", "50")])
check("  and the same SNMP access",
      {(u.snmp_community, tuple(u.snmp_allow), u.snmp_location)
       for u in units}, {("s3cret", ("127.0.0.1", "192.0.2.5"), "Athens")})
check("nothing landed in the wrong file",
      [w for u in units for w in u.warnings], [])
with open(units[0].unit_path, encoding="utf-8") as handle:
    check("the file still explains itself",
          "THE FILE NAME IS THE UNIT NAME" in handle.read(), True)
check("the serial number is shown, to tell them apart",
      "A1234567890B" in printed, True)

section("setup leaves alone what is already configured")
before = {u.unit_path: open(u.unit_path, encoding="utf-8").read()
          for u in units}
status, printed = run_setup(fresh, [])
check("nothing new, nothing asked", (status, "Nothing new" in printed),
      (0, True))
os.remove(units[0].unit_path)
sim.SLAVES.discard(0x83)
status, printed = run_setup(fresh, ["ups1", "", "", "", "", "", "", "", "",
                                    "n"])
units = config_module.load_units(fresh)
check("one added next to the other", [u.unit for u in units],
      ["primary-ups", "ups1"])
check("  with the same SNMP access by default",
      units[0].snmp_allow == units[1].snmp_allow
      and units[0].snmp_community == units[1].snmp_community, True)
check("the silent one is mentioned and kept",
      "primary-ups is configured but did not answer" in printed
      and open(units[0].unit_path, encoding="utf-8").read()
      == before[units[0].unit_path], True)
sim.SLAVES.clear()
status, printed = run_setup(tree(), [])
check("an empty bus creates nothing and says what to check",
      (status, "RJ45" in printed), (1, True))
sim.reset()

# --------------------------------------------------------------------------
section("the generated snmpd.conf")
cfg = config_module.load_units(fresh)[0]
text = agent.render("snmpd.conf", cfg, "/var/x")
directives = [line for line in text.splitlines()
              if line and not line.startswith("#")]
for line in ("agentaddress udp:1161", "sysName drs240-primary-ups",
             "sysLocation Athens",
             "rocommunity s3cret 127.0.0.1 -V upsonly",
             "rocommunity s3cret 192.0.2.5 -V upsonly",
             "view   upsonly  included  .1.3.6.1.2.1.25.1.1"):
    check(line[:44], line in directives, True)
check("every rocommunity is confined to the view",
      [d for d in directives if d.startswith("ro") and "-V upsonly" not in d],
      [])
check("no token left unfilled",
      [t for name in ("snmpd.conf", "snmp.conf")
       for t in agent.render(name, cfg, "/var/x").split() if "@" in t], [])

section("a helper with something to complain about still answers")
# net-snmp joins a helper's stderr to its stdout, so a warning printed there
# arrives where snmpd expects PONG and the whole subtree disappears.
for label, path in (("a typo in [ups]",
                     tree(ups1=unit(more="[ups]\nbattery_derate = lots\n"))),
                    ("a config that no longer loads", tree(ups1="nonsense"))):
    for helper in ("drs240-ups-snmp", "drs240-snmp"):
        ran = subprocess.run(
            [sys.executable, os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "bin", helper)],
            input="PING\n\n", capture_output=True, text=True, timeout=30,
            env=dict(os.environ, DRS240_CONFIG=path, DRS240_UNIT="ups1"))
        check("%s: %s" % (label, helper), (ran.stdout, ran.stderr),
              ("PONG\n", ""))

section("drs240d keeps one snmpd per unit running")
# A stand-in for snmpd: says who it is on stderr, then exits or stays up.
FAKE = ("import os, sys, time\n"
        "sys.stderr.write('unit %s conf %s\\n' % (os.environ['DRS240_UNIT'],\n"
        "    os.path.isfile(os.path.join(os.environ['SNMPCONFPATH']\n"
        "        .split(os.pathsep)[0], 'snmpd.conf'))))\n"
        "sys.stderr.flush()\n"
        "time.sleep(%s)\n")


def wait_for(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def lines_from(name):
    return [line for line in captured.lines if line[1] == name]


RealAgent = agent.Agent


def make_agent(cfg, lifetime):
    return RealAgent(cfg, conf_dir=tempfile.mkdtemp(),
                       var_dir=tempfile.mkdtemp(),
                       command=[sys.executable, "-c", FAKE.replace(
                           "time.sleep(%s)", "time.sleep(%s)" % lifetime)])


captured.lines.clear()
both = [make_agent(cfg, 60) for cfg in config_module.load_units(fresh)]
for each in both:
    each.start()
for each in both:
    name = "drs240.snmpd.%s" % each.config.unit
    check("%s: snmpd's output is logged under its unit" % each.config.unit,
          wait_for(lambda: any("unit %s conf True" % each.config.unit
                               == line[2] for line in lines_from(name))),
          True)
check("two separate processes",
      len({each.process.pid for each in both}), 2)
started = time.monotonic()
for each in both:
    each.stop()
    each.join(10)
check("both gone when told to stop",
      [each.process.poll() is not None and not each.is_alive()
       for each in both], [True, True])
check("  promptly", time.monotonic() - started < 5, True)
check("  and that is not reported as a crash",
      [line for line in captured.lines if line[0] == "ERROR"], [])

captured.lines.clear()
agent.RETRY_DELAY = 0.1
crashing = make_agent(cfg, 0)
crashing.start()
check("one that dies is reported and started again",
      wait_for(lambda: len([line for line in captured.lines
                            if line[0] == "ERROR"
                            and "exited" in line[2]]) >= 2), True)
crashing.stop()
crashing.join(10)
check("  until told to stop", crashing.is_alive(), False)

captured.lines.clear()
missing = agent.Agent(cfg, conf_dir=tempfile.mkdtemp(),
                      var_dir=tempfile.mkdtemp(), command=["/no/such/snmpd"])
missing.start()
check("no snmpd installed is an error, not a crash",
      wait_for(lambda: any("cannot start snmpd" in line[2]
                           for line in captured.lines)), True)
missing.stop()
missing.join(10)

# --------------------------------------------------------------------------
section("one process, start to stop")
sim.reset()
sim.SLAVES.add(0x82)
states = tempfile.mkdtemp()
whole = tree(**{name: unit(slave, port, "[poll]\nstate_file = %s\n"
                           % os.path.join(states, name + ".json"))
                for name, slave, port in (("primary", "0x83", 1161),
                                          ("backup", "0x82", 1162))})
units = config_module.load_units(whole)
agents, inherited = [], []


def fake_agent(cfg):
    agents.append(make_agent(cfg, 60))
    agents[-1].environment = lambda real=agents[-1].environment: (
        inherited.append(real()) or inherited[-1])
    return agents[-1]


ready = None
if os.name == "posix":
    ready = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    ready.bind(os.path.join(states, "notify"))
    ready.settimeout(0)
    os.environ["NOTIFY_SOCKET"] = os.path.join(states, "notify")


def polled():
    return all((daemon.read_state(u.state_file) or {}).get("ok")
               for u in units)


seen = {}


def stop_when_up():
    seen["polled"] = wait_for(polled)
    seen["serving"] = wait_for(lambda: all(
        a.process and a.process.poll() is None for a in agents))
    signal.raise_signal(signal.SIGTERM)


agent.Agent = fake_agent
try:
    threading.Thread(target=stop_when_up).start()
    status = daemon.main(units)
finally:
    agent.Agent = RealAgent
check("every unit was polled", seen["polled"], True)
check("every unit had its snmpd", (len(agents), seen["serving"]), (2, True))
check("one signal stopped all of it",
      (status, [a.process.poll() is None for a in agents]),
      (0, [False, False]))
if ready:
    check("systemd was told it was ready", ready.recv(64), b"READY=1")
    check("  and snmpd cannot tell it too",
          [env for env in inherited if "NOTIFY_SOCKET" in env], [])
else:
    note("sd_notify not checked: no AF_UNIX datagram sockets here")

sys.exit(finish("SERVICE"))
