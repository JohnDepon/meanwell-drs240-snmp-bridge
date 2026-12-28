"""Event notification by email and Matrix.

Three delivery methods, any number of which can be used at once:

  sendmail   hand the message to the local MTA (/usr/sbin/sendmail)
  smtp       talk to a remote SMTP server directly
  matrix     post it to a Matrix room

  [notify]
  method = smtp, matrix

Each method delivers on its own thread. Nothing here can stall the poll loop,
which matters more than usual: the event most worth sending is an AC failure,
and that is exactly when the network is most likely to be down too. Failed
sends are retried with an exponential backoff spanning roughly fifteen minutes
by default, which is long enough to outlast a switch rebooting on its own UPS.
"""

import email.utils
import hashlib
import html
import http.client
import json
import logging
import os
import queue
import re
import smtplib
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

from .config import ConfigError, unit_logger
from . import events as ev
from . import registers as R
from . import upsmib

log = logging.getLogger("drs240.notify")

MAX_QUEUE = 200

# Units that run package upgrades unattended. needrestart is wired into apt as
# a DPkg::Post-Invoke hook, so when it restarts this daemon after a library
# update, the upgrade run that triggered it is still going: one of these units
# is active, and will be for the startup mail of the replacement process too.
#
# A unit's cgroup directory exists only while that unit is running, and
# /sys/fs/cgroup is world-readable, so this works from an unprivileged daemon.
# The dpkg lock would be the obvious thing to test instead, but it is
# root-owned and we deliberately do not run as root.
#
# Exactly one unit belongs in this list, and the two obvious additions are
# both traps:
#
#   unattended-upgrades.service  NEVER add this. Despite the name it is not
#       the upgrade run; it is a permanently active unit whose job is to run
#       unattended-upgrade-shutdown --wait-for-signal and hold off poweroff
#       until a pending upgrade finishes. It has been "active" since the last
#       boot, so its cgroup always exists, and including it suppressed every
#       restart mail unconditionally -- a silent blind spot, found only by
#       reading the journal after a deliberate restart.
#
#   apt-daily.service  Only refreshes metadata and downloads, never installs,
#       so it cannot be what restarted us. Including it would widen the quiet
#       window for nothing.
#
# apt-daily-upgrade.service is the one that actually installs, is a true
# oneshot whose cgroup exists only while it runs, and was active across both
# restarts in the incident this was written for. Anything added here must be
# checked the same way: `systemctl is-active` it on an idle machine first. A
# unit that is active when nothing is upgrading does not narrow the window,
# it removes the notifications altogether.
UPGRADE_UNITS = (
    "apt-daily-upgrade.service",
)
CGROUP_SYSTEM_SLICE = "/sys/fs/cgroup/system.slice"

# Only these two are sent on a restart, and only these two are worth
# suppressing. Nothing about the supply itself is ever withheld.
RESTART_EVENTS = frozenset(("startup", "shutdown"))


def upgrade_in_progress(slice_dir=CGROUP_SYSTEM_SLICE):
    """Name of the upgrade unit currently running, or None.

    Used to tell "the machine patched itself and systemd bounced me" apart
    from "something went wrong". Both look identical from inside the process:
    a clean SIGTERM, then a clean start.
    """
    for unit in UPGRADE_UNITS:
        if os.path.isdir(os.path.join(slice_dir, unit)):
            return unit
    return None


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def _fmt(value, unit, fmt="%.2f"):
    if value is None:
        return "-"
    return (fmt % value) + " " + unit


def _signed(value, unit, fmt="%+.2f"):
    """Battery current with an explicit sign: + into the battery, - out."""
    if value is None:
        return "-"
    return (fmt % value) + " " + unit


def _wrap(text, width=74):
    """Wrap a sentence for a plain-text mail body."""
    import textwrap
    return textwrap.wrap(text, width=width) or [""]


def _duration(seconds):
    seconds = int(seconds or 0)
    if seconds < 60:
        return "%d s" % seconds
    if seconds < 3600:
        return "%d m %02d s" % (seconds // 60, seconds % 60)
    return "%d h %02d m" % (seconds // 3600, (seconds % 3600) // 60)


def render_intro(event):
    """What happened, in paragraphs, before any numbers.

    Whoever is reading this may not know the difference between float and
    absorption, and should not need to in order to act on it.
    """
    return [text for text in (ev.explain(event.name), event.detail) if text]


def render_body(event, profile, hostname):
    """apcupsd-style plain text: what happened, then the full picture."""
    lines = [event.title, "=" * len(event.title), ""]
    for paragraph in render_intro(event):
        lines.extend(_wrap(paragraph))
        lines.append("")
    lines.append(render_details(event, profile, hostname))
    lines.append("")
    lines.append("-- ")
    lines.append("drs240 Modbus-to-SNMP bridge on %s" % hostname)
    return "\n".join(lines) + "\n"


def render_details(event, profile, hostname):
    """The event and every reading, as an aligned table."""
    state = event.state or {}
    info = state.get("info", {})
    m = state.get("measurements", {})
    status = state.get("status", {})
    ups = state.get("ups", {})

    profile.resolve(info.get("model"))
    charge = None
    minutes = None
    if state.get("ok"):
        charge = upsmib.estimate_charge(m.get("vbat"),
                                        profile.nominal_battery_voltage,
                                        status)
        minutes = upsmib.estimate_minutes(charge, m.get("iout"),
                                          profile.battery_capacity_ah,
                                          profile.battery_derate)
    summary = upsmib.describe(state, profile)

    lines = []
    lines.append("%-18s %s" % ("Time:", email.utils.formatdate(
        event.timestamp, localtime=True)))
    lines.append("%-18s %s" % ("Event:", event.name))
    lines.append("%-18s %s" % ("Severity:", event.severity.upper()))
    lines.append("%-18s %s %s" % ("Device:",
                                  info.get("manufacturer", "?"),
                                  info.get("model", "?")))
    if info.get("serial"):
        lines.append("%-18s %s" % ("Serial:", info["serial"]))
    # Two DRS-240s on one bus are the same model with the same firmware, so
    # without this the only thing telling the mails apart is the serial.
    if state.get("unit"):
        lines.append("%-18s %s" % ("Unit:", state["unit"]))
    lines.append("%-18s %s" % ("Monitored by:", hostname))
    lines.append("")

    if not state.get("ok"):
        lines.append("No readings available: the bridge cannot reach the "
                     "power supply.")
        if state.get("error"):
            lines.append("%-18s %s" % ("Reason:", state["error"]))
    else:
        lines.append("%-18s %s" % ("AC input:", _fmt(m.get("vin"), "V", "%.1f")))
        lines.append("%-18s %s   %s   %s"
                     % ("DC output:", _fmt(m.get("vout"), "V"),
                        _fmt(m.get("iout"), "A"),
                        _fmt(m.get("pout"), "W", "%.1f")))
        # Plain state first, charger terminology in the brackets after it:
        # "charging (constant current, bulk stage)". Derived from the unit's
        # own decoded stage rather than the sign of the current, so it can
        # never contradict itself -- in float the charger pushes a small
        # maintenance current into an already-full battery, which is not
        # "charging". The sign on the current carries direction.
        label = R.charge_mode_label(status.get("charge_mode"))
        lines.append("%-18s %s   %s%s"
                     % ("Battery:", _fmt(m.get("vbat"), "V"),
                        _signed(m.get("ibat"), "A"),
                        "   %s" % label if label else ""))
        lines.append("%-18s %s" % ("Battery status:", summary["battery_status"]))
        if charge is not None:
            lines.append("%-18s %d %%" % ("Charge:", charge))
        if minutes is not None:
            lines.append("%-18s %d min (estimated)" % ("Runtime left:", minutes))
        lines.append("%-18s %s" % ("Output source:", summary["output_source"]))
        lines.append("%-18s %s" % ("Internal temp:",
                                   _fmt(m.get("temperature_internal"), "C",
                                        "%.1f")))
        lines.append("%-18s %s" % ("Battery temp:",
                                   _fmt(m.get("temperature_battery"), "C",
                                        "%.1f")))
        if ups.get("seconds_on_battery"):
            lines.append("%-18s %s" % ("Time on battery:",
                                       _duration(ups["seconds_on_battery"])))
        if ups.get("input_line_bads"):
            lines.append("%-18s %d since monitoring started"
                         % ("AC failures:", ups["input_line_bads"]))
        lines.append("")
        lines.append("%-18s %s" % ("Status:", status.get("message", "?")))
        lines.append("%-18s %s"
                     % ("Alarms:", ", ".join(summary["alarms"]) or "none"))
    return "\n".join(lines)


def render_subject(template, event, hostname, info, log=log):
    fields = {
        "unit": (event.state or {}).get("unit", ""),
        "event": event.name,
        "title": event.title,
        "severity": event.severity.upper(),
        "hostname": hostname,
        "model": info.get("model", "DRS-240"),
        "serial": info.get("serial", ""),
    }
    try:
        return template.format(**fields)
    except (KeyError, IndexError, ValueError) as exc:
        log.warning("subject template %r is invalid (%s); using a default",
                    template, exc)
        return "[%s] %s: %s" % (fields["unit"], fields["severity"],
                                fields["title"])


# --------------------------------------------------------------------------
# Transports
# --------------------------------------------------------------------------

# The daemon runs sandboxed; the CLI does not. If DNS works from a shell but
# not here, the sandbox is almost always the reason, and "Temporary failure in
# name resolution" points nowhere useful.
DNS_HINT = (". If the name resolves fine from a shell, check "
            "RestrictAddressFamilies in `systemctl cat drs240d` -- it must "
            "include AF_INET.")


class DeliveryError(Exception):
    pass


class SendmailTransport:
    """Hand the message to the local MTA. No credentials, no network here."""

    def __init__(self, path="/usr/sbin/sendmail"):
        self.path = path

    def describe(self):
        return "sendmail (%s)" % self.path

    def check(self):
        if not os.path.exists(self.path):
            raise DeliveryError(
                "%s does not exist. Install an MTA (postfix, msmtp-mta, "
                "nullmailer) or switch [notify] method to smtp." % self.path)

    def send(self, message):
        self.check()
        try:
            # -t: take recipients from the headers. -i: a lone dot is data.
            result = subprocess.run(
                [self.path, "-t", "-i"],
                input=message.as_bytes(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            raise DeliveryError("could not run %s: %s" % (self.path, exc))
        if result.returncode != 0:
            raise DeliveryError(
                "%s exited %d: %s" % (self.path, result.returncode,
                                      result.stderr.decode(errors="replace").strip()))


class SmtpTransport:
    def __init__(self, host, port=None, security="starttls", username=None,
                 password=None, timeout=20, helo=None):
        self.host = host
        self.security = (security or "none").lower()
        if self.security not in ("none", "starttls", "ssl"):
            raise DeliveryError(
                "[smtp] security must be none, starttls or ssl, not %r"
                % security)
        self.port = port or {"ssl": 465, "starttls": 587, "none": 25}[self.security]
        self.username = username or None
        self.password = password
        self.timeout = timeout
        self.helo = helo

    def describe(self):
        auth = " as %s" % self.username if self.username else ""
        return "smtp %s:%d (%s)%s" % (self.host, self.port, self.security, auth)

    def check(self):
        if not self.host:
            raise DeliveryError("[smtp] host is not set")
        if self.username and self.password is None:
            raise DeliveryError(
                "[smtp] username is set but no password or password_file is")

    def send(self, message):
        self.check()
        try:
            if self.security == "ssl":
                server = smtplib.SMTP_SSL(self.host, self.port,
                                          timeout=self.timeout,
                                          local_hostname=self.helo)
            else:
                server = smtplib.SMTP(self.host, self.port,
                                      timeout=self.timeout,
                                      local_hostname=self.helo)
            try:
                server.ehlo()
                if self.security == "starttls":
                    server.starttls()
                    server.ehlo()
                if self.username:
                    server.login(self.username, self.password or "")
                server.send_message(message)
            finally:
                try:
                    server.quit()
                except Exception:
                    pass
        except socket.gaierror as exc:
            raise DeliveryError("%s: %s%s" % (self.describe(), exc, DNS_HINT))
        except (smtplib.SMTPException, OSError, socket.error) as exc:
            raise DeliveryError("%s: %s" % (self.describe(), exc))


class MatrixTransport:
    """Post to a room through the client-server API, as an ordinary account.

    ponytail: no end-to-end encryption, which would need libolm and a key
    store. The room has to be an unencrypted one.
    """

    TIMEOUT = 20
    HINTS = {
        "M_FORBIDDEN": " -- is the account in the room, and allowed to post?",
        "M_UNKNOWN_TOKEN": " -- the access token has expired or was logged "
                           "out; docs/NOTIFICATIONS.md shows how to get one "
                           "that lasts",
    }

    def __init__(self, homeserver, room, token):
        self.homeserver = homeserver.rstrip("/")
        self.room = room
        self.token = token

    def describe(self):
        return "matrix %s" % self.homeserver

    def check(self):
        url = urllib.parse.urlsplit(self.homeserver)
        if url.scheme not in ("https", "http") or not url.netloc:
            raise DeliveryError(
                "[matrix] homeserver must be a URL such as "
                "https://matrix.example.org, not %r" % self.homeserver)
        if not self.room.startswith("!"):
            raise DeliveryError(
                "[matrix] room must be the room's internal ID, which starts "
                "with !, not %r. Element shows it in the room's settings, "
                "under Advanced." % self.room)
        # Checked here because http.client would put a bad one in its error
        # message, and so in the log.
        if not re.fullmatch(r"[!-~]+", self.token):
            raise DeliveryError("[matrix] access_token or access_token_file "
                                "must be set, to a token without spaces")

    def send(self, content):
        self.check()
        data = json.dumps(content).encode()
        # The last part is the transaction ID. The server posts each one only
        # once, so a retry after a lost answer does not repeat the message.
        # Every message carries its unit and time, so no two are the same.
        url = "%s/_matrix/client/v3/rooms/%s/send/m.room.message/%s" % (
            self.homeserver, urllib.parse.quote(self.room, safe=""),
            hashlib.sha256(data).hexdigest())
        request = urllib.request.Request(url, data=data, method="PUT", headers={
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            # Cloudflare, in front of many servers, refuses urllib's own.
            "User-Agent": "drs240-bridge",
        })
        try:
            with urllib.request.urlopen(request, timeout=self.TIMEOUT) as reply:
                answer = reply.read(65536)
        except urllib.error.HTTPError as exc:
            raise DeliveryError("%s: %s" % (self.describe(), self._why(exc)))
        except (OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise DeliveryError("%s: %s%s" % (
                self.describe(), reason,
                DNS_HINT if isinstance(reason, socket.gaierror) else ""))
        if b'"event_id"' not in answer:
            raise DeliveryError(
                "%s: something answered, but not a Matrix homeserver. Check "
                "[matrix] homeserver." % self.describe())

    def _why(self, exc):
        """The server's own reason for refusing, if it gave one."""
        try:
            error = json.loads(exc.read(65536))
            code = error["errcode"]
            return "HTTP %d %s: %s%s" % (exc.code, code, error.get("error"),
                                         self.HINTS.get(code, ""))
        except (OSError, http.client.HTTPException, ValueError, KeyError,
                TypeError):
            return "HTTP %d %s" % (exc.code, exc.reason)


def build_transport(config, method):
    if method == "matrix":
        return MatrixTransport(config.matrix_homeserver, config.matrix_room,
                               config.matrix_access_token)
    if method in ("sendmail", "smtp") and not config.notify_to:
        raise DeliveryError("[notify] to is empty, so there is nobody to mail")
    if method == "sendmail":
        return SendmailTransport(config.sendmail_path)
    if method == "smtp":
        return SmtpTransport(
            host=config.smtp_host,
            port=config.smtp_port,
            security=config.smtp_security,
            username=config.smtp_username,
            password=config.smtp_password,
            timeout=config.smtp_timeout,
            helo=config.smtp_helo,
        )
    raise DeliveryError("[notify] method can list smtp, sendmail and matrix, "
                        "or be none; not %r" % method)


# --------------------------------------------------------------------------
# Service
# --------------------------------------------------------------------------

class Channel:
    """One delivery method, with a queue and a thread of its own.

    Its own, so that a mail server that is down and being retried for fifteen
    minutes does not hold up Matrix, nor the other way round.
    """

    def __init__(self, service, method):
        config = service.config
        self.service = service
        self.config = config
        self.log = service.log
        self.method = method
        self.to = ("room %s" % config.matrix_room if method == "matrix"
                   else ", ".join(config.notify_to))
        self.transport = None
        self.setup_error = None
        self._queue = queue.Queue(maxsize=MAX_QUEUE)
        self._thread = None
        self._stop = threading.Event()
        try:
            self.transport = build_transport(config, method)
            self.transport.check()
        # ValueError: a port that is not a number, a password file that is
        # not text. Wrong settings for one method must not stop the others,
        # let alone the monitoring.
        except (DeliveryError, ConfigError, ValueError) as exc:
            self.setup_error = str(exc)

    def describe(self):
        if self.setup_error:
            return "MISCONFIGURED %s: %s" % (self.method, self.setup_error)
        return "%s -> %s" % (self.transport.describe(), self.to)

    def start(self):
        if self.setup_error:
            return
        self._thread = threading.Thread(target=self._run,
                                        name="drs240-notify-" + self.method,
                                        daemon=True)
        self._thread.start()

    def finish(self):
        """Ask the thread to end once it has sent what is queued."""
        if self._thread is not None:
            self._queue.put(None)

    def join(self, timeout):
        if self._thread is not None:
            self._thread.join(timeout)
            self._stop.set()

    def submit(self, event):
        if self.setup_error:
            self.log.error("not sending %s by %s: %s", event.name, self.method,
                           self.setup_error)
            return
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            self.log.error("%s notification queue is full; dropping %s",
                           self.method, event.name)

    def build(self, event):
        return (self.service.build_matrix(event) if self.method == "matrix"
                else self.service.build_message(event))

    def send_now(self, event):
        """Synchronous send, for `drs240 notify --test`."""
        if self.setup_error:
            raise DeliveryError(self.setup_error)
        self.transport.send(self.build(event))

    def _run(self):
        while True:
            event = self._queue.get()
            if event is None:
                return
            try:
                self._deliver_with_retries(event)
            except Exception:
                self.log.exception("unexpected failure delivering %s by %s",
                                   event.name, self.method)

    def _deliver_with_retries(self, event):
        message = self.build(event)
        delay = self.config.notify_retry_backoff
        attempts = self.config.notify_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                self.transport.send(message)
                self.log.info("sent %s notification to %s", event.name, self.to)
                return
            except DeliveryError as exc:
                if attempt == attempts:
                    self.log.error("giving up on %s after %d attempts: %s",
                                   event.name, attempts, exc)
                    return
                self.log.warning("attempt %d/%d to send %s failed (%s); "
                                 "retrying in %ds", attempt, attempts,
                                 event.name, exc, delay)
                # An AC failure often takes the network with it, so wait it
                # out rather than discarding the one message that matters.
                if self._stop.wait(delay):
                    return
                delay = min(delay * 2, 600)


class NotificationService:
    """What to send and when: filter, de-duplication and a command hook."""

    def __init__(self, config, hostname=None):
        self.config = config
        # One service per supply, so every line it writes names that supply.
        self.log = unit_logger("notify", config.unit)
        self.hostname = hostname or socket.gethostname()
        self.profile = upsmib.UpsProfile.from_config(config)
        self.suppressed = 0
        self._last_sent = {}
        self._selected = self._parse_filter(config.notify_events)
        # Made even when disabled, so --test works before turning it on.
        self.channels = [Channel(self, method)
                         for method in config.notify_methods]
        self.enabled = config.notify_enabled and bool(self.channels)

        if self.enabled:
            for channel in self.channels:
                if channel.setup_error:
                    self.log.error("%s notification is misconfigured: %s",
                                   channel.method, channel.setup_error)

    # -- configuration ----------------------------------------------------

    def _parse_filter(self, raw):
        raw = (raw or "all").strip().lower()
        if raw in ("", "all", "*"):
            return None                         # everything
        names = {n.strip() for n in raw.replace(",", " ").split() if n.strip()}
        unknown = names - ev.ALL_EVENT_NAMES
        if unknown:
            self.log.warning("[notify] events lists unknown event name(s): %s. "
                        "Known names: %s",
                        ", ".join(sorted(unknown)),
                        ", ".join(sorted(ev.ALL_EVENT_NAMES)))
        return names & ev.ALL_EVENT_NAMES

    def wants(self, event):
        if self._selected is None:
            return True
        return event.name in self._selected

    def describe(self):
        if not self.config.notify_enabled:
            return "disabled"
        if not self.channels:
            return "disabled (method = none)"
        return "; ".join(channel.describe() for channel in self.channels)

    # -- lifecycle --------------------------------------------------------

    def start(self):
        if self.enabled:
            for channel in self.channels:
                channel.start()

    def stop(self, timeout=30):
        """Let the queues drain so a shutdown event still gets out."""
        for channel in self.channels:
            channel.finish()
        deadline = time.monotonic() + timeout       # for all of them together
        for channel in self.channels:
            channel.join(max(0, deadline - time.monotonic()))

    # -- submission -------------------------------------------------------

    def submit(self, event):
        # The command hook runs for every event regardless of the filter, so
        # it can act on things you would not want a message about.
        if self.config.notify_exec:
            self._run_hook(event)

        if not self.enabled:
            return
        if not self.wants(event):
            self.log.debug("event %s is not in the notify filter", event.name)
            return
        if event.name in RESTART_EVENTS:
            upgrading = upgrade_in_progress()
            if upgrading:
                self.suppressed += 1
                self.log.info(
                    "not sending %s: %s is running, so this restart is the "
                    "package manager replacing a library, not a fault",
                    event.name, upgrading)
                return

        now = time.monotonic()
        last = self._last_sent.get(event.name)
        if last is not None and now - last < self.config.notify_min_interval:
            self.suppressed += 1
            self.log.info("suppressing repeat %s (last sent %ds ago, minimum %ds)",
                     event.name, now - last, self.config.notify_min_interval)
            return
        self._last_sent[event.name] = now
        for channel in self.channels:
            channel.submit(event)

    def _run_hook(self, event):
        env = dict(os.environ)
        state = event.state or {}
        m = state.get("measurements", {})
        env.update({
            # Which supply this is about, so one hook script can serve several.
            "DRS240_UNIT": self.config.unit or "",
            "DRS240_EVENT": event.name,
            "DRS240_TITLE": event.title,
            "DRS240_SEVERITY": event.severity,
            "DRS240_HOSTNAME": self.hostname,
            "DRS240_MODEL": state.get("info", {}).get("model", ""),
            "DRS240_OK": "1" if state.get("ok") else "0",
            "DRS240_VIN": "" if m.get("vin") is None else "%.1f" % m["vin"],
            "DRS240_VBAT": "" if m.get("vbat") is None else "%.2f" % m["vbat"],
            "DRS240_IBAT": "" if m.get("ibat") is None else "%.2f" % m["ibat"],
            "DRS240_SECONDS_ON_BATTERY":
                str(state.get("ups", {}).get("seconds_on_battery", 0)),
        })
        try:
            subprocess.Popen([self.config.notify_exec, event.name], env=env,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             start_new_session=True)
            self.log.info("ran %s %s", self.config.notify_exec, event.name)
        except (OSError, subprocess.SubprocessError) as exc:
            self.log.error("could not run %s: %s", self.config.notify_exec, exc)

    # -- messages ---------------------------------------------------------

    def build_message(self, event):
        info = (event.state or {}).get("info", {})
        message = EmailMessage()
        message["From"] = self.config.notify_from
        message["To"] = ", ".join(self.config.notify_to)
        message["Subject"] = render_subject(self.config.notify_subject, event,
                                            self.hostname, info, log=self.log)
        message["Date"] = email.utils.formatdate(event.timestamp,
                                                 localtime=True)
        message["Message-ID"] = email.utils.make_msgid(domain=self.hostname)
        message["Auto-Submitted"] = "auto-generated"
        message["X-DRS240-Event"] = event.name
        message["X-DRS240-Severity"] = event.severity
        if event.severity == ev.CRITICAL:
            message["X-Priority"] = "1"
            message["Importance"] = "High"
        message.set_content(render_body(event, self.profile, self.hostname))
        return message

    def build_matrix(self, event):
        """The same content as a mail, laid out for a chat client."""
        subject = render_subject(self.config.notify_subject, event,
                                 self.hostname, (event.state or {}).get(
                                     "info", {}), log=self.log)
        intro = render_intro(event)
        details = render_details(event, self.profile, self.hostname)
        return {
            # Not m.notice, the type meant for bots: Matrix's default push
            # rules keep notices silent, which defeats an alert.
            "msgtype": "m.text",
            "body": "\n\n".join([subject] + intro + [details]),
            "format": "org.matrix.custom.html",
            "formatted_body": "<p><strong>%s</strong></p>%s<pre><code>%s"
                              "</code></pre>" % (
                html.escape(subject),
                "".join("<p>%s</p>" % html.escape(text) for text in intro),
                html.escape(details)),
        }
