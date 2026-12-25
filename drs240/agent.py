"""The snmpd processes: one per supply, started and watched by drs240d.

LibreNMS takes sysObjectID, sysName and UPS-MIB from an agent as a whole, and
an snmpd process has exactly one of each, so every supply needs a process of
its own on a port of its own. Running them as children of the poller is what
lets one systemd service cover the whole system.

Their configuration is generated from the unit file at every start, so the
port, community and allowed addresses are set in one place and cannot drift.
"""

import os
import subprocess
import threading
import time

from . import config as config_module
from .config import unit_logger

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_DIR = os.path.join(config_module.RUN_DIR, "snmpd")
# snmpd's own persistent state: its engine ID and SNMPv3 users. Has to survive
# a reboot, and must never be shared between two agents.
VAR_DIR = "/opt/drs240/var/snmpd"
# Raw net-snmp directives for every agent, in snmpd.local.conf. Optional.
EXTRA_DIR = "/opt/drs240/etc"

# -LEw   warnings and above. Plain -Le adds LOG_INFO, at which net-snmp built
#        with libwrap reports "Connection from UDP: ..." for every request.
# -I -   leave these modules out. smux wants TCP port 199, which is privileged;
#        the mteTrigger pair is event monitoring nothing here uses. Debian's
#        own snmpd.service disables the same three.
#
# Deliberately not `-C -c <file>`: -C suppresses snmp.conf along with
# everything else, and that is where MIB loading is turned off. SNMPCONFPATH
# replaces the search path instead, so the host's /etc/snmp is still not read.
COMMAND = ("/usr/sbin/snmpd", "-f", "-LEw",
           "-I", "-smux,mteTrigger,mteTriggerConf")

RETRY_DELAY = 5.0
MAX_RETRY_DELAY = 60.0


def render(name, config, var_dir):
    """Fill in one of the snmpd templates for this unit."""
    with open(os.path.join(HERE, name + ".in"), encoding="utf-8") as handle:
        text = handle.read()
    for token, value in (
            ("@UNIT@", config.unit),
            ("@UNIT_FILE@", config.unit_path or ""),
            ("@LISTEN@", config.snmp_listen),
            ("@LOCATION@", config.snmp_location),
            ("@CONTACT@", config.snmp_contact),
            ("@VAR_DIR@", var_dir),
            ("@ACCESS@", "\n".join(
                "rocommunity %s %s -V upsonly" % (config.snmp_community, source)
                for source in config.snmp_allow))):
        text = text.replace(token, value)
    return text


class Agent(threading.Thread):
    """Keeps one unit's snmpd running until told to stop."""

    def __init__(self, config, conf_dir=CONF_DIR, var_dir=VAR_DIR,
                 command=COMMAND):
        super().__init__(name="snmpd-%s" % config.unit)
        self.config = config
        self.conf_dir = os.path.join(conf_dir, config.unit)
        self.var_dir = os.path.join(var_dir, config.unit)
        self.command = list(command)
        self.log = unit_logger("snmpd", config.unit)
        self.stop_event = threading.Event()
        self.process = None

    def write_config(self):
        os.makedirs(self.conf_dir, exist_ok=True)
        os.makedirs(self.var_dir, mode=0o750, exist_ok=True)
        for name in ("snmpd.conf", "snmp.conf"):
            # Holds the community, and /run/drs240 is world-readable.
            fd = os.open(os.path.join(self.conf_dir, name),
                         os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(render(name, self.config, self.var_dir))

    def environment(self):
        return dict(
            os.environ,
            # The pass_persist helpers inherit this from snmpd. It is how they
            # know whose state file to read.
            DRS240_UNIT=self.config.unit,
            SNMPCONFPATH=os.pathsep.join((self.conf_dir, EXTRA_DIR)),
            # The library looks here before snmp.conf's persistentDir.
            SNMP_PERSISTENT_DIR=self.var_dir)

    def run(self):
        delay = RETRY_DELAY
        while not self.stop_event.is_set():
            started = time.monotonic()
            problem = self._run_once()
            # systemd signals the whole service at once, so snmpd can be gone
            # a moment before our own stop arrives. That is not a crash.
            if self.stop_event.wait(1.0):
                break
            if time.monotonic() - started > MAX_RETRY_DELAY:
                delay = RETRY_DELAY
            self.log.error("%s; starting it again in %.0fs", problem, delay)
            self.stop_event.wait(delay)
            delay = min(delay * 2, MAX_RETRY_DELAY)

    def _run_once(self):
        """Run snmpd until it exits. Returns what to say about that."""
        try:
            self.write_config()
            self.process = subprocess.Popen(
                self.command, env=self.environment(),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, errors="replace")
        except OSError as exc:
            return "cannot start snmpd: %s" % exc
        if self.stop_event.is_set():  # stop() ran before there was a process
            self.process.terminate()
        self.log.info("snmpd serving this UPS on %s, to %s",
                      self.config.snmp_listen,
                      ", ".join(self.config.snmp_allow))
        # Relayed rather than inherited, so the lines name their unit.
        for line in self.process.stdout:
            if line.strip():
                self.log.warning("%s", line.rstrip())
        return "snmpd exited with status %d" % self.process.wait()

    def stop(self):
        self.stop_event.set()
        if self.process is not None:
            self.process.terminate()
