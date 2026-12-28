"""The daemon behind drs240d.service: every poller and every SNMP agent.

Talks Modbus to each PSU on its own schedule and drops the result in a JSON
state file per unit. The SNMP agents (agent.py) are child processes that only
read those files, so they never need the serial port and one that crashes and
is restarted cannot disturb the bus.
"""

import errno
import json
import logging
import os
import signal
import socket
import stat
import tempfile
import threading
import time

from .config import unit_logger
from .device import DRS240
from .modbus import ModbusError, RtuMaster
from . import agent, notify, upsmib
from . import events as ev

log = logging.getLogger("drs240.daemon")

STATE_VERSION = 2

# How often a failure that keeps repeating is logged again, in seconds. A bus
# that is down fails every cycle; one line a minute keeps it visible without
# burying everything else in the journal.
REPEAT_WARNING_EVERY = 60.0

# manufacturer, model, serial, mfr_date, mfr_location, firmware -- what
# read_info() asks for. Fewer than this means the link mangled some of them.
IDENT_REGISTERS = 6


def write_state_atomic(path, state):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".drs240-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(state, handle, separators=(",", ":"), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        # Readable by anyone: `drs240 ups` and the extend script use it too.
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_state(path, stale_after=60.0, log=log):
    """Read the state file. Returns ``None`` if it is missing or unreadable."""
    try:
        with open(path, "r") as handle:
            state = json.load(handle)
    except (OSError, ValueError) as exc:
        if not (isinstance(exc, OSError) and exc.errno == errno.ENOENT):
            log.debug("state file %s unreadable: %s", path, exc)
        return None
    state["age"] = max(0.0, time.time() - state.get("ts", 0))
    if state["age"] > stale_after:
        state["ok"] = False
        state.setdefault("error", "state file is stale (%.0fs old)" % state["age"])
    return state


class UpsTracker:
    """Counters that only make sense across polls, for the UPS-MIB view.

    upsSecondsOnBattery, upsInputLineBads and upsAlarmTime are all "since
    something happened" values; a single Modbus read cannot produce them.
    Everything here is in-memory and restarts at zero with the daemon, which
    matches Counter32 semantics and is documented for the rest.
    """

    def __init__(self, log=log):
        self.log = log
        self.started = time.monotonic()
        self.on_battery_since = None
        self.input_line_bads = 0
        self._was_on_battery = False
        self._alarm_times = {}

    def _timeticks(self):
        """Centiseconds since the daemon started."""
        return int((time.monotonic() - self.started) * 100)

    def update(self, state):
        status = state.get("status", {})
        ok = bool(state.get("ok"))

        on_battery = bool(
            ok and (status.get("ups_mode") or status.get("discharging")
                    or status.get("ac_fail"))
        )
        if on_battery and not self._was_on_battery:
            self.on_battery_since = time.monotonic()
            self.input_line_bads += 1
            self.log.info("switched to battery (AC failure #%d)", self.input_line_bads)
        elif not on_battery and self._was_on_battery:
            self.log.info("back on mains after %ds on battery",
                     int(time.monotonic() - (self.on_battery_since or 0)))
            self.on_battery_since = None
        self._was_on_battery = on_battery

        seconds_on_battery = 0
        if self.on_battery_since is not None:
            seconds_on_battery = int(time.monotonic() - self.on_battery_since)

        # Stamp each alarm the first time we see it, and forget it when it
        # clears, so upsAlarmTime reports when the condition actually started.
        batt_status = upsmib.battery_status(state, upsmib.UpsProfile())
        active = {upsmib.ALARM_NAMES.get(a, str(a))
                  for a in upsmib.active_alarms(state, batt_status)}
        now = self._timeticks()
        for name in active:
            self._alarm_times.setdefault(name, now)
        for name in list(self._alarm_times):
            if name not in active:
                del self._alarm_times[name]

        state["ups"] = {
            "seconds_on_battery": seconds_on_battery,
            "input_line_bads": self.input_line_bads,
            "alarm_times": dict(self._alarm_times),
            "uptime_ticks": now,
        }
        return state


class Poller:
    def __init__(self, config, notifier=None, master=None):
        self.config = config
        self.unit = config.unit
        # Every log line a unit produces says which PSU it is about, and it
        # does so through the logger name rather than the message, so no call
        # site can forget. Each layer keeps its own component name: a line
        # from "drs240.device.ups2" says both which supply and which layer.
        self.log = unit_logger("daemon", self.unit)
        self.ups = UpsTracker(log=unit_logger("ups", self.unit))
        self.detector = ev.EventDetector(
            on_battery_reminder=config.notify_on_battery_reminder)
        self.notifier = notifier
        self._last_full = 0.0
        # A caller running several units passes one master for the whole bus.
        # RtuMaster serialises itself and holds min_interval on the instance,
        # so sharing it is what keeps the DRS-240's 50 ms request spacing
        # honoured between units as well as within one.
        self.master = master or RtuMaster(
            port=config.port,
            baudrate=config.baudrate,
            timeout=config.timeout,
            min_interval=config.min_interval,
            retries=config.retries,
            log=unit_logger("modbus", self.unit),
        )
        self.device = DRS240(self.master, slave_id=config.slave_id,
                             log=unit_logger("device", self.unit))
        self.stop_event = threading.Event()
        self.poll_errors = 0
        self.polls = 0
        self._connected = False
        self._cycle = 0
        # A dead bus fails every poll. Logging each one in full turns the
        # journal into one repeated line and buries whatever did change, so
        # repeats are summarised instead -- see _log_poll_failure.
        self._last_error = None
        self._last_error_logged = 0.0
        self._errors_since_ok = 0

    def stop(self, *_args):
        self.log.info("stopping")
        self.stop_event.set()

    def _base_state(self):
        return {
            "version": STATE_VERSION,
            "ts": time.time(),
            "unit": self.unit,
            "port": self.config.port,
            "slave_id": self.device.slave_id,
            "poll_errors": self.poll_errors,
            "polls": self.polls,
        }

    def _log_poll_failure(self, exc, what="poll"):
        """Log a failed poll without repeating the same line every cycle.

        The first failure is logged at once. While the same error keeps
        coming back it is repeated at most once a REPEAT_WARNING_EVERY, with
        the run length, so a bus that is simply down stays visible without
        drowning everything else.
        """
        self._errors_since_ok += 1
        message = str(exc)
        now = time.monotonic()
        if (message != self._last_error
                or now - self._last_error_logged >= REPEAT_WARNING_EVERY):
            if self._errors_since_ok > 1:
                self.log.warning("%s failed: %s (%d in a row)",
                                 what, exc, self._errors_since_ok)
            else:
                self.log.warning("%s failed: %s", what, exc)
            self._last_error_logged = now
        else:
            self.log.debug("%s failed again: %s", what, exc)
        self._last_error = message

    def _note_poll_ok(self):
        if self._last_error is None:
            return
        self.log.info("polling recovered after %d failed %s (last: %s)",
                      self._errors_since_ok,
                      "poll" if self._errors_since_ok == 1 else "polls",
                      self._last_error)
        self._last_error = None
        self._errors_since_ok = 0

    def poll_once(self):
        state = self._base_state()
        try:
            if not self._connected:
                self.device.connect()
                self._connected = True
                info = self.device.info
                # Corrupted identification reads leave these empty, and
                # "connected to   (serial )" reads like a supply with a blank
                # nameplate rather than a link that is mangling frames.
                nameplate = " ".join(
                    part for part in (info.get("manufacturer"),
                                      info.get("model")) if part)
                self.log.info("connected to %s (serial %s) at slave 0x%02X on %s",
                              nameplate or "an unidentified supply",
                              info.get("serial") or "unreadable",
                              self.device.slave_id, self.config.port)
                if self.device.info_reads_ok < IDENT_REGISTERS:
                    self.log.warning(
                        "only %d of %d identification reads came back clean; "
                        "the link is corrupting frames -- see docs/WIRING.md",
                        self.device.info_reads_ok, IDENT_REGISTERS)

            include_settings = (self._cycle % max(1, self.config.settings_every)) == 0
            data = self.device.read_all(include_settings=include_settings)
            if not include_settings:
                previous = read_state(self.config.state_file,
                                      stale_after=float("inf"),
                                      log=self.log) or {}
                data["settings"] = previous.get("settings", {})

            state.update(data)
            state["ok"] = True
            state["error"] = None
            self.polls += 1
            state["polls"] = self.polls
            self._note_poll_ok()
        except (ModbusError, OSError) as exc:
            self.poll_errors += 1
            self._connected = False
            self.master.close()
            self._log_poll_failure(exc)
            state["ok"] = False
            state["error"] = str(exc)
            state["poll_errors"] = self.poll_errors
            # Keep the last known identification so SNMP still names the unit.
            state["info"] = dict(self.device.info)
            state["measurements"] = {}
            state["status"] = {}
            state["settings"] = {}
        self._cycle += 1
        self._last_full = time.monotonic()
        return self.ups.update(state)

    def poll_status(self, previous):
        """Fast tick: the three status words plus the battery block.

        Four transactions instead of the eight a full poll costs. The battery
        is included because upsBatteryStatus is derived from its voltage, so
        leaving it stale would mean detecting battlow against a reading up to
        a whole poll interval old. The output and input measurements are
        carried over and keep their own timestamp; any event triggers a full
        refresh before the notification is rendered.
        """
        state = self._base_state()
        try:
            if not self._connected:
                return self.poll_once()
            measurements = dict(previous.get("measurements", {}))
            status = self.device.read_status_only()
            measurements.update(self.device.read_battery())
            state.update({
                "info": dict(self.device.info),
                "measurements": measurements,
                "settings": dict(previous.get("settings", {})),
                "status": status,
            })
            state["partial"] = True
            state["measurements_ts"] = previous.get("measurements_ts",
                                                    previous.get("ts"))
            state["ok"] = True
            state["error"] = None
            self._note_poll_ok()
        except (ModbusError, OSError) as exc:
            self.poll_errors += 1
            self._connected = False
            self.master.close()
            self._log_poll_failure(exc, "status poll")
            state["ok"] = False
            state["error"] = str(exc)
            state["poll_errors"] = self.poll_errors
            state["info"] = dict(self.device.info)
            state["measurements"] = {}
            state["status"] = {}
            state["settings"] = {}
        return self.ups.update(state)

    def refresh_measurements(self, state):
        """Re-read everything before an event is reported.

        The fast tick carries the output and input readings over from the last
        full poll, which is fine for a quiet bus but wrong in a notification:
        an AC failure would be mailed with the mains voltage from before it
        failed. Three extra transactions, and only when something actually
        happened.
        """
        try:
            state["measurements"] = self.device.read_measurements()
            now = time.time()
            state["ts"] = now
            state["measurements_ts"] = now
            state["partial"] = False
        except (ModbusError, OSError) as exc:
            self.log.warning("could not refresh readings for the event (%s); "
                        "reporting the last full poll instead", exc)
        return state

    def _dispatch(self, state):
        events = self.detector.detect(state)
        if not events:
            return state

        if state.get("partial") and state.get("ok"):
            state = self.refresh_measurements(state)
            # The events hold a reference to the state they were detected
            # from; repoint them so the notification renders the fresh one.
            for event in events:
                event.state = state

        for event in events:
            self.log.info("event: %s (%s)", event.name, event.title)
            if self.notifier is not None:
                self.notifier.submit(event)
        return state

    def _write(self, state):
        try:
            write_state_atomic(self.config.state_file, state)
        except OSError as exc:
            self.log.error("cannot write %s: %s", self.config.state_file, exc)

    def run(self):
        interval = self.config.interval
        tick = min(self.config.event_interval, interval)
        self.log.info("polling %s (slave 0x%02X) every %.1fs, checking for events "
                 "every %.1fs, into %s",
                 self.config.port, self.device.slave_id, interval, tick,
                 self.config.state_file)

        state = self.poll_once()
        state["measurements_ts"] = state["ts"]
        if self.notifier is not None:
            self.notifier.submit(self.detector.startup_event(state))
        state = self._dispatch(state)
        self._write(state)

        while not self.stop_event.is_set():
            if self.stop_event.wait(tick):
                break
            started = time.monotonic()
            if started - self._last_full >= interval:
                state = self.poll_once()
                state["measurements_ts"] = state["ts"]
            else:
                state = self.poll_status(state)
            state = self._dispatch(state)
            self._write(state)

        if self.notifier is not None:
            self.notifier.submit(self.detector.shutdown_event(state))
        self.master.close()


def _guard(poller):
    """A poller thread that dies silently would leave a stale state file."""
    try:
        poller.run()
    except Exception:
        poller.log.exception("polling stopped")


def _tell_systemd_ready():
    """Type=notify: `systemctl start` waits for this.

    Without it a start that is refused for want of a usable config would still
    look successful from the command line.
    """
    # Taken out of the environment because snmpd would inherit it, and
    # Debian's build reports itself ready too.
    address = os.environ.pop("NOTIFY_SOCKET", None)
    if not address:
        return
    if address.startswith("@"):  # abstract namespace
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"READY=1", address)


def main(configs):
    """Poll every configured unit and serve each one over SNMP.

    One thread and one notifier per PSU, one RtuMaster for the bus. The bus is
    the reason this is a single process: Modbus RTU has exactly one master,
    and two processes with a master each would open /dev/ttyUSB0 twice and
    interleave frames with nothing to arbitrate the 50 ms spacing.
    """
    first = configs[0]
    master = RtuMaster(
        port=first.port,
        baudrate=first.baudrate,
        timeout=first.timeout,
        min_interval=first.min_interval,
        retries=first.retries,
        log=logging.getLogger("drs240.modbus"),
    )

    agents = [agent.Agent(config) for config in configs]
    pollers, notifiers, warned = [], [], set()
    for config in configs:
        for warning in config.warn_about_permissions():
            if warning not in warned:
                warned.add(warning)
                log.warning("%s", warning)

        notifier = notify.NotificationService(config)
        notifier.start()
        poller = Poller(config, notifier=notifier, master=master)
        poller.log.info("slave 0x%02X into %s, notifications: %s",
                        poller.device.slave_id, config.state_file,
                        notifier.describe())
        pollers.append(poller)
        notifiers.append(notifier)

    def stop_all(*_args):
        for each in pollers + agents:
            each.stop()

    signal.signal(signal.SIGTERM, stop_all)
    signal.signal(signal.SIGINT, stop_all)

    threads = [threading.Thread(target=_guard, args=(poller,),
                                name="drs240-%s" % poller.unit)
               for poller in pollers]
    # The config has been accepted, which is all a start can promise: a supply
    # that does not answer is reported, not fatal. Before the agents, so none
    # of them inherits the socket.
    _tell_systemd_ready()
    for thread in threads + agents:
        thread.start()
    try:
        # join() with a timeout, in a loop: a bare join() would be the only
        # thing the main thread is doing, and signals only arrive there.
        for thread in threads:
            while thread.is_alive():
                thread.join(0.5)
    finally:
        for notifier in notifiers:
            # Give the queue a chance to drain so the shutdown mail gets out.
            notifier.stop()
        for each in agents:
            each.stop()
            each.join(10)
        master.close()
    return 0
