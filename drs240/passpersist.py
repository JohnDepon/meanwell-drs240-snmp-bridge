"""net-snmp ``pass_persist`` back end.

snmpd starts this, keeps it running, and speaks a small line protocol over
stdin/stdout. We only ever read the daemon's state file here -- no serial
access, no writes -- so snmpd needs no special privileges and restarting it
cannot disturb the Modbus bus.

The same server drives two different object trees: the UPS-MIB view served by
each supply's snmpd, and the enterprise tree. Which one is in use
is decided by the ``builder`` passed to :func:`serve`.
"""

import configparser
import logging
import logging.handlers
import os
import sys
import time

from . import oids, upsmib
from .config import Config, DEFAULTS, load_unit, unit_logger
from .daemon import read_state

log = logging.getLogger("drs240.passpersist")

# A walk asks for every OID in turn; re-reading and re-parsing the state file
# for each one is wasteful, so hold it briefly.
CACHE_TTL = 1.0


def oid_to_string(oid):
    return "." + ".".join(str(part) for part in oid)


def string_to_oid(text):
    return tuple(int(part) for part in text.strip().strip(".").split("."))


class Responder:
    def __init__(self, state_file, builder, stale_after=60.0, log=log):
        self.state_file = state_file
        self.builder = builder
        self.stale_after = stale_after
        # One helper serves one unit, so its lines have to name that unit.
        self.log = log
        self._rows = []
        self._loaded_at = 0.0

    def rows(self):
        now = time.monotonic()
        if now - self._loaded_at > CACHE_TTL:
            state = read_state(self.state_file, self.stale_after,
                               log=self.log)
            try:
                self._rows = self.builder(state)
            except Exception:
                self.log.exception("failed to build the object tree")
                self._rows = []
            self._loaded_at = now
        return self._rows

    def get(self, oid):
        for row in self.rows():
            if row[0] == oid:
                return row
        return None

    def getnext(self, oid):
        for row in self.rows():
            if row[0] > oid:
                return row
        return None


def _emit(out, result):
    if result is None:
        out.write("NONE\n")
    else:
        oid, snmp_type, value = result
        out.write("%s\n%s\n%s\n" % (oid_to_string(oid), snmp_type, value))
    out.flush()


def serve(state_file, builder, stale_after=60.0, stdin=None, stdout=None,
          log=log):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    responder = Responder(state_file, builder, stale_after, log=log)

    while True:
        line = stdin.readline()
        if not line:
            return 0
        command = line.strip().lower()

        if command == "":
            continue
        if command == "ping":
            stdout.write("PONG\n")
            stdout.flush()
            continue
        if command in ("quit", "exit"):
            return 0

        if command in ("get", "getnext"):
            oid_line = stdin.readline()
            if not oid_line:
                return 0
            try:
                oid = string_to_oid(oid_line)
            except ValueError:
                _emit(stdout, None)
                continue
            try:
                result = (responder.get(oid) if command == "get"
                          else responder.getnext(oid))
            except Exception:
                log.exception("failed to answer %s %s", command,
                              oid_line.strip())
                result = None
            _emit(stdout, result)
            continue

        if command == "set":
            stdin.readline()  # OID
            stdin.readline()  # type and value
            stdout.write("not-writable\n")
            stdout.flush()
            continue

        _emit(stdout, None)


def configure_logging():
    """Send warnings to syslog, never to stderr. Call before anything can log.

    net-snmp points a pass_persist helper's stderr at the same pipe as its
    stdout, so a line logged there is read as an answer. One warning at
    start-up arrives where snmpd expects PONG, and it drops the whole subtree
    without saying why.
    """
    handler = logging.NullHandler()
    if os.path.exists("/dev/log"):
        try:
            handler = logging.handlers.SysLogHandler(address="/dev/log")
            handler.ident = "drs240: "
        except OSError:
            pass
    logging.basicConfig(level=logging.WARNING, handlers=[handler],
                        format="%(levelname)s %(name)s: %(message)s")


def helper_config():
    """The config for the helper snmpd just started, whatever state it is in.

    snmpd renders a helper that exits as an empty subtree, so an unusable
    config is logged and answered with defaults rather than raised. drs240d
    checks the config before it starts snmpd, so getting here means the file
    was broken since.
    """
    configure_logging()
    try:
        return load_unit()
    except Exception as exc:
        log.error("%s; serving defaults", exc)
        parser = configparser.ConfigParser()
        parser.read_dict(DEFAULTS)
        return Config(parser, unit=os.environ.get("DRS240_UNIT"))


def main_enterprise(config):
    """Serve the enterprise tree at .1.3.6.1.4.1.8072.9999.9999.240."""
    configure_logging()
    unit_log = unit_logger("passpersist", config.unit)
    return serve(config.state_file, oids.build, config.stale_after,
                 log=unit_log)


def main_ups(config, agent_version="drs240"):
    """Serve UPS-MIB (RFC 1628) at .1.3.6.1.2.1.33.

    Anything that goes wrong setting up falls back to defaults rather than
    exiting. snmpd reports a pass_persist helper that died as "No Such
    Instance" on the whole subtree, which looks like a wiring or ACL problem
    and sends you hunting in the wrong place -- so the agent always comes up,
    and complains in the log instead.
    """
    configure_logging()
    unit_log = unit_logger("passpersist", config.unit)
    try:
        profile = upsmib.UpsProfile.from_config(config, agent_version)
    except Exception:
        unit_log.exception("could not read the [ups] config section; "
                           "serving UPS-MIB with default ratings")
        profile = upsmib.UpsProfile(agent_version=agent_version)

    def builder(state):
        # A fresh profile each time would re-resolve ratings on every poll;
        # resolving once here keeps the walk cheap but still picks up the
        # model as soon as the bridge has read it.
        return upsmib.build(state, profile)

    return serve(config.state_file, builder, config.stale_after,
                 log=unit_log)
