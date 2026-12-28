"""Configuration loading.

A deployment is one or more *units* -- one DRS-240 each, all on the same
RS485 bus. There is one layout whether that is one supply or four:

  drs240.conf          what the supplies share: the serial port, poll timing,
                       mail, logging
  units/<name>.conf    everything about one supply; the file name is its name

Every setting has exactly one home. One found in the wrong file is ignored
and reported, rather than being quietly inherited by every supply or quietly
doing nothing. No unit files means nothing to monitor, which is an error.
"""

import configparser
import glob
import logging
import os
import re
import stat

# Everything this project owns lives under /opt/drs240, so the config does
# too -- nothing of ours is written into /etc. Override with DRS240_CONFIG.
#
# DRS240_CONFIG names the SHARED file. It must never be pointed at a unit
# file: load() stops at the first candidate that exists, so a unit file given
# here is read *instead of* drs240.conf rather than layered on top of it, and
# everything shared -- the serial port, [poll], [smtp] -- silently reverts to
# the built-in defaults. To select one unit, use DRS240_UNIT with load_unit().
DEFAULT_CONFIG = "/opt/drs240/etc/drs240.conf"

# tmpfs, created by the service: the state files and the generated snmpd
# configuration, all of it meaningless across a reboot.
RUN_DIR = "/run/drs240"

UNIT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
SNMP_COMMUNITY = re.compile(r"[^\s\"#]+")
SNMP_SOURCE = re.compile(r"[A-Za-z0-9.:/-]+")
SNMP_PORTS = range(1024, 65536)
SLAVE_IDS = range(0x80, 0x84)


class ConfigError(Exception):
    """The configuration cannot be used. The message is for whoever fixes it."""


def default_paths():
    """Where to look, most specific first.

    Read at call time, not at import: a module-level constant would capture
    whatever the environment happened to be when the package was first
    imported, which is fine for a process started by systemd and a trap for
    anything else.
    """
    return tuple(p for p in (os.environ.get("DRS240_CONFIG") or "",
                             DEFAULT_CONFIG) if p)

DEFAULTS = {
    "modbus": {
        "port": "/dev/ttyUSB0",
        "baudrate": "115200",
        # The address a DRS-240 ships with.
        "slave_id": "0x83",
        "timeout": "0.5",
        "min_interval": "0.05",
        "retries": "2",
    },
    "poll": {
        "interval": "10",
        "settings_every": "30",
        # Blank means RUN_DIR/state-<unit>.json.
        "state_file": "",
        "stale_after": "60",
    },
    "ups": {
        # Blank means "work it out from the model the PSU reports".
        "name": "DRS-240 DC UPS",
        "attached_devices": "",
        "nominal_output_voltage": "",
        "rated_output_current": "",
        "rated_output_power": "",
        "nominal_battery_voltage": "",
        "battery_capacity_ah": "0",
        "battery_derate": "0.8",
        "low_battery_minutes": "5",
        "nominal_input_voltage": "230",
    },
    "notify": {
        "enabled": "no",
        "method": "sendmail",
        "from": "",
        "to": "",
        "subject": "[{unit}] {severity}: {title}",
        "events": "all",
        "min_interval": "60",
        "on_battery_reminder": "900",
        "retries": "5",
        "retry_backoff": "30",
        "sendmail_path": "/usr/sbin/sendmail",
        "exec": "",
    },
    "smtp": {
        "host": "",
        "port": "",
        "security": "starttls",
        "username": "",
        "password": "",
        "password_file": "",
        "timeout": "20",
        "helo": "",
    },
    "matrix": {
        "homeserver": "",
        "room": "",
        "access_token": "",
        "access_token_file": "",
    },
    "log": {
        "level": "INFO",
    },
    "snmp": {
        "port": "1161",
        "listen": "",
        "community": "drs240",
        "allow": "127.0.0.1",
        "location": "",
        "contact": "root",
    },
}


def _belongs_to_unit(section, option):
    """Settings that describe one supply, so only a unit file may set them."""
    return (section in ("ups", "snmp")
            or (section, option) in (("modbus", "slave_id"),
                                     ("poll", "state_file")))


def _belongs_to_bus(section, option):
    """Settings there is only one of, so only drs240.conf may set them.

    One serial port and one Modbus master serve every supply, and one process
    writes one log. Anything else in drs240.conf is a default that a unit file
    may override -- different mail recipients for one rack, say.
    """
    return section == "log" or (section == "modbus" and option != "slave_id")


class Config:
    def __init__(self, parser, path=None, unit=None, unit_path=None,
                 warnings=()):
        self._parser = parser
        self.path = path
        # None on the shared settings alone, which describe no supply.
        self.unit = unit
        self.unit_path = unit_path
        self.warnings = list(warnings)

    # -- typed accessors --------------------------------------------------

    def get(self, section, option):
        return self._parser.get(section, option)

    def getint(self, section, option):
        """Accepts decimal or 0x-prefixed hex, which slave IDs are written in."""
        return int(self._parser.get(section, option).strip(), 0)

    def getfloat(self, section, option):
        return self._parser.getfloat(section, option)

    # -- convenience ------------------------------------------------------

    @property
    def port(self):
        return self.get("modbus", "port")

    @property
    def baudrate(self):
        return self.getint("modbus", "baudrate")

    @property
    def slave_id(self):
        return self.getint("modbus", "slave_id")

    @property
    def timeout(self):
        return self.getfloat("modbus", "timeout")

    @property
    def min_interval(self):
        return self.getfloat("modbus", "min_interval")

    @property
    def retries(self):
        return self.getint("modbus", "retries")

    @property
    def interval(self):
        return self.getfloat("poll", "interval")

    @property
    def settings_every(self):
        return self.getint("poll", "settings_every")

    @property
    def state_file(self):
        return (self.get("poll", "state_file").strip()
                or "%s/state-%s.json" % (RUN_DIR, self.unit))

    @property
    def stale_after(self):
        return self.getfloat("poll", "stale_after")

    @property
    def snmp_port(self):
        return self.getint("snmp", "port")

    @property
    def snmp_listen(self):
        """net-snmp's agentaddress: every interface unless one is named."""
        address = self.get("snmp", "listen").strip()
        return "udp:%s%d" % (address + ":" if address else "", self.snmp_port)

    @property
    def snmp_community(self):
        return self.get("snmp", "community").strip()

    @property
    def snmp_allow(self):
        return self.get("snmp", "allow").replace(",", " ").split()

    @property
    def snmp_location(self):
        return " ".join(self.get("snmp", "location").split()) or "Unknown"

    @property
    def snmp_contact(self):
        return " ".join(self.get("snmp", "contact").split()) or "root"

    @property
    def log_level(self):
        return self.get("log", "level").upper()

    @property
    def event_interval(self):
        """How often to check the status registers for a change.

        Defaults to a fifth of the full poll interval, capped at 2 s, so
        events are noticed almost immediately without anyone having to tune
        it. Three registers per tick is negligible traffic.
        """
        try:
            raw = self.get("poll", "event_interval").strip()
        except Exception:
            raw = ""
        if raw:
            return max(0.5, float(raw))
        return max(0.5, min(2.0, self.interval / 5.0))

    # -- notification -----------------------------------------------------

    def _flag(self, section, option, default=False):
        try:
            raw = self.get(section, option).strip().lower()
        except Exception:
            return default
        if raw in ("1", "yes", "true", "on", "enabled"):
            return True
        if raw in ("0", "no", "false", "off", "disabled", ""):
            return False
        return default

    def _num(self, section, option, default, cast=float):
        try:
            raw = self.get(section, option).strip()
        except Exception:
            return default
        if not raw:
            return default
        try:
            return cast(float(raw))
        except ValueError:
            return default

    @property
    def notify_enabled(self):
        return self._flag("notify", "enabled")

    @property
    def notify_methods(self):
        """Every delivery method listed, once each. Empty for "none"."""
        listed = self.get("notify", "method").replace(",", " ").lower().split()
        return [m for m in dict.fromkeys(listed) if m != "none"]

    @property
    def notify_from(self):
        value = self.get("notify", "from").strip()
        if value:
            return value
        import getpass
        import socket
        return "%s@%s" % (getpass.getuser(), socket.getfqdn())

    @property
    def notify_to(self):
        raw = self.get("notify", "to")
        return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]

    @property
    def notify_subject(self):
        return self.get("notify", "subject") or "[{unit}] {severity}: {title}"

    @property
    def notify_events(self):
        return self.get("notify", "events")

    @property
    def notify_min_interval(self):
        return self._num("notify", "min_interval", 60.0)

    @property
    def notify_on_battery_reminder(self):
        return self._num("notify", "on_battery_reminder", 900.0)

    @property
    def notify_retries(self):
        return self._num("notify", "retries", 5, int)

    @property
    def notify_retry_backoff(self):
        return self._num("notify", "retry_backoff", 30.0)

    @property
    def sendmail_path(self):
        return self.get("notify", "sendmail_path").strip() or "/usr/sbin/sendmail"

    @property
    def notify_exec(self):
        return self.get("notify", "exec").strip()

    def _secret(self, section, option):
        """Prefer the _file setting: the config itself is world-readable."""
        path = self.get(section, option + "_file").strip()
        if path:
            try:
                with open(path, "r") as handle:
                    return handle.read().strip("\r\n")
            except OSError as exc:
                raise ConfigError("cannot read [%s] %s_file %s: %s"
                                  % (section, option, path, exc))
        return self.get(section, option)

    # -- smtp -------------------------------------------------------------

    @property
    def smtp_host(self):
        return self.get("smtp", "host").strip()

    @property
    def smtp_port(self):
        raw = self.get("smtp", "port").strip()
        return int(raw) if raw else None

    @property
    def smtp_security(self):
        return self.get("smtp", "security").strip().lower() or "starttls"

    @property
    def smtp_username(self):
        return self.get("smtp", "username").strip()

    @property
    def smtp_password(self):
        return self._secret("smtp", "password")

    @property
    def smtp_timeout(self):
        return self._num("smtp", "timeout", 20.0)

    @property
    def smtp_helo(self):
        return self.get("smtp", "helo").strip() or None

    # -- matrix -----------------------------------------------------------

    @property
    def matrix_homeserver(self):
        return self.get("matrix", "homeserver").strip()

    @property
    def matrix_room(self):
        return self.get("matrix", "room").strip()

    @property
    def matrix_access_token(self):
        return self._secret("matrix", "access_token").strip()

    def warn_about_permissions(self):
        """Secrets every user can read, as a list of complaints."""
        secrets = (("smtp", "password"), ("matrix", "access_token"))
        warnings = []
        inline = ["[%s] %s" % secret for secret in secrets
                  if self.get(*secret).strip()]
        if self.path and inline and _world_readable(self.path):
            warnings.append(
                "%s contains %s and every user can read it. Run: sudo "
                "chmod 0640 %s && sudo chgrp drs240 %s -- or move it into "
                "a file of its own and set %s_file instead."
                % (self.path, " and ".join(inline), self.path, self.path,
                   "_file and ".join(inline)))
        for section, option in secrets:
            path = self.get(section, option + "_file").strip()
            if path and _world_readable(path):
                warnings.append(
                    "every user can read [%s] %s_file. Run: sudo chmod 0640 "
                    "%s && sudo chgrp drs240 %s"
                    % (section, option, path, path))
        return warnings


def _world_readable(path):
    # Not the group's bit: 0640 root:drs240 is what lets the service read it,
    # what installing sets, and what the warnings ask for.
    try:
        return bool(os.stat(path).st_mode & stat.S_IROTH)
    except OSError:
        return False


def _layer(parser, path, misplaced, belongs_in):
    """Read one file into parser, leaving out settings that live elsewhere.

    Returns a warning naming them all, if there were any.
    """
    layer = configparser.ConfigParser()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            layer.read_file(handle)
        for section in layer.sections():
            layer.items(section)
    except configparser.InterpolationError as exc:
        raise ConfigError("%s: %s (a literal %% is written %%%%)"
                          % (path, " ".join(str(exc).split())))
    except PermissionError:
        raise ConfigError("cannot read %s: permission denied. It holds the "
                          "SNMP community or a mail password, so it is only "
                          "readable by root and the drs240 group -- use sudo."
                          % path)
    except (OSError, UnicodeDecodeError, configparser.Error) as exc:
        raise ConfigError("cannot read %s: %s" % (path, exc))
    strays = []
    for section in layer.sections():
        for option in list(layer.options(section)):
            if misplaced(section, option):
                layer.remove_option(section, option)
                strays.append("[%s] %s" % (section, option))
    parser.read_dict({name: dict(layer.items(name, raw=True))
                      for name in layer.sections()})
    if not strays:
        return []
    return ["%s: ignoring settings that belong in %s: %s"
            % (path, belongs_in, ", ".join(strays))]


def load(path=None, overlay=None, unit=None):
    """The shared settings, with one unit's file layered on top if given."""
    parser = configparser.ConfigParser()
    parser.read_dict(DEFAULTS)
    warnings = []

    candidates = [path] if path else list(default_paths())
    used = next((c for c in candidates if os.path.isfile(c)), None)
    if path and used is None:
        raise FileNotFoundError(path)
    if used:
        warnings += _layer(parser, used, _belongs_to_unit,
                           os.path.join(units_dir(used), "<name>.conf"))
    if overlay:
        warnings += _layer(parser, overlay, _belongs_to_bus,
                           used or DEFAULT_CONFIG)
    return Config(parser, used, unit, overlay, warnings)


def units_dir(base_path=None):
    return os.path.join(
        os.path.dirname(os.path.abspath(base_path or DEFAULT_CONFIG)), "units")


def no_units_message(base_path=None):
    directory = units_dir(base_path)
    return ("no unit config files in %s, so there is no UPS to monitor. Run "
            "`sudo drs240 setup` to detect the connected supplies and create "
            "them, or copy %s to %s and edit it."
            % (directory,
               os.path.join(os.path.dirname(directory), "unit.conf.dist"),
               os.path.join(directory, "ups1.conf")))


def _validate(cfg):
    """Refuse what would otherwise fail later, further away and less clearly."""
    def bad(what):
        raise ConfigError("%s: %s" % (cfg.unit_path, what))

    if not UNIT_NAME.fullmatch(cfg.unit):
        bad("the file name is the unit's name, and may only contain letters, "
            "digits, - and _")
    for section, option, allowed, hint in (
            ("modbus", "slave_id", SLAVE_IDS, "0x80 to 0x83"),
            ("snmp", "port", SNMP_PORTS, "1024 to 65535")):
        try:
            value = cfg.getint(section, option)
        except ValueError:
            value = None
        if value not in allowed:
            bad("[%s] %s = %s must be %s"
                % (section, option, cfg.get(section, option), hint))
    if not SNMP_COMMUNITY.fullmatch(cfg.snmp_community):
        bad("[snmp] community must be set, without spaces, quotes or #")
    if not cfg.snmp_allow or not all(SNMP_SOURCE.fullmatch(source)
                                     for source in cfg.snmp_allow):
        bad("[snmp] allow must list the addresses that may query this UPS")


def load_units(path=None):
    """Every configured unit, sorted by name. Empty if there are none."""
    base = load(path)
    units = []
    for overlay in sorted(glob.glob(os.path.join(
            glob.escape(units_dir(base.path)), "*.conf"))):
        name = os.path.basename(overlay)[:-len(".conf")]
        cfg = load(base.path, overlay=overlay, unit=name)
        _validate(cfg)
        # Two supplies on one address answer over each other, and two agents
        # on one port leave the second silently unbound. Neither failure says
        # what it is, so catch the cause here instead.
        for other in units:
            for what, mine, theirs in (
                    ("[modbus] slave_id = 0x%02X", cfg.slave_id,
                     other.slave_id),
                    ("[snmp] port = %d", cfg.snmp_port, other.snmp_port)):
                if mine == theirs:
                    raise ConfigError(
                        "%s and %s both set %s; each UPS needs its own"
                        % (other.unit_path, overlay, what % mine))
        units.append(cfg)
    return units


def load_unit(name=None):
    """One unit's layered config, chosen by name or by $DRS240_UNIT.

    What every per-supply process wants: the shared file with that unit's
    settings applied, exactly as the poller sees it. The name can be left out
    only when there is a single unit, so nothing ever guesses which supply was
    meant.
    """
    wanted = name or os.environ.get("DRS240_UNIT") or ""
    units = load_units()
    if not units:
        raise ConfigError(no_units_message())
    if not wanted and len(units) == 1:
        return units[0]
    for cfg in units:
        if cfg.unit == wanted:
            return cfg
    raise ConfigError("%s; configured: %s"
                      % ("no unit named %r" % wanted if wanted
                         else "which unit? Set DRS240_UNIT",
                         ", ".join(c.unit for c in units)))


def unit_logger(component, unit=None):
    """A logger whose name carries the unit, so every line names the PSU.

    Nothing that polls a supply should have to remember to put the unit in
    the message: the logger name does it, and the log format already prints
    the name.
    """
    return logging.getLogger("drs240.%s%s" % (component,
                                              "." + unit if unit else ""))
