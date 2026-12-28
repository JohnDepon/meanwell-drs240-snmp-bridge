# MEAN WELL DRS-240 → Modbus → SNMP → LibreNMS

A bridge that polls MEAN WELL DRS-240 (or DRS-480) supplies over Modbus RTU
and presents each one as a standard **RFC 1628 UPS** over SNMP, so LibreNMS
detects them as UPSs on its own and discovers every sensor with its built-in
modules. No custom OIDs to add by hand.

**One to four supplies share one RS485 bus and one USB adapter**, each
appearing in LibreNMS as its own UPS device. One command detects what is
connected and configures it, and one service runs all of it:

```bash
sudo apt install ./drs240-bridge_*.deb     # from the Releases page
sudo drs240 setup
```

The layout is the same for one supply as for four: a file per UPS, plus one
for what they share. See [Configuration](#configuration).

Built for DRS-240-24s on a Raspberry Pi with a Waveshare USB-to-RS485
adapter, but nothing here is specific to that combination.

- **Wiring and pinout:** [`docs/WIRING.md`](docs/WIRING.md) · [wiring diagram](docs/wiring-diagram.md) (viewable here; [print version](docs/wiring-diagram.html))
- **Email and Matrix alerts on power events:** [`docs/NOTIFICATIONS.md`](docs/NOTIFICATIONS.md)
- **LibreNMS patch and setup:** [`librenms/README.md`](librenms/README.md)
- **How the PSU maps onto UPS-MIB:** [`docs/UPS-MIB.md`](docs/UPS-MIB.md)
- **Modbus register reference:** [`docs/REGISTERS.md`](docs/REGISTERS.md)

## How it fits together

```
 DRS-240 "ups1" 0x83 ─┐                 ┌─────────────────────────────────┐
 DRS-240 "ups2" 0x82 ─┼─RS485──> USB ──>│ drs240d.service                 │
 (Modbus RTU,         │        adapter  │                                 │
  115200 8N1)         ┘   /dev/ttyUSB0  │ poller: one process, one Modbus │
                                        │ master, one thread per supply   │
                                        │      │                          │
                                        │      ▼  /run/drs240/            │
                                        │ state-ups1.json state-ups2.json │
                                        │      │                │         │
                                        │      ▼                ▼         │
┌──────────────────┐                    │ snmpd :1161      snmpd :1162    │
│ snmpd.service    │                    │ "I am a UPS"     "I am a UPS"   │
│ :161, the Pi's   │                    └──────┬────────────────┬─────────┘
│ own, UNTOUCHED   │                           │                │
└──────┬───────────┘                           │                │
 LibreNMS device                        LibreNMS device   LibreNMS device
 "raspberrypi"                          "drs240-ups1"     "drs240-ups2"
 OS: linux                              OS: meanwell-drs  OS: meanwell-drs
                                        type: power       type: power
```

One LibreNMS device per supply, plus the Pi itself. The Pi keeps its CPU,
memory, disk and interface graphs; each UPS gets its own voltage, current,
load, charge, runtime, battery state and alarms.

**`drs240d.service` is the whole system.** It polls every supply and runs an
snmpd for each, so starting, stopping or restarting it does so to all of it:

```bash
sudo systemctl restart drs240d
```

It is enabled at boot by the installer. An snmpd that dies is logged and
started again without disturbing the poller or the other supplies.

Only the poller touches the serial port. The agents answer from its state
files, so an SNMP walk costs no bus traffic at all.

If a PSU goes quiet, its agent keeps answering and reports
`upsBatteryStatus = unknown`, `upsOutputSource = other` and a single
`upsAlarmCommunicationsLost` — the same thing a real UPS agent does when it
loses its serial link. One supply going silent does not affect the others.

## Several supplies on one bus

This is background: `drs240 setup` handles all of it except strapping the
addresses.

### Why there is one poller

The obvious reading of "run one instance per PSU" does not work, and it is
worth being explicit about why before you try it.

Modbus RTU has exactly one master per bus. Two `drs240d` processes would both
`open("/dev/ttyUSB0")` — pyserial takes no exclusive lock unless asked — and
each would keep its own `min_interval` timer. Nothing would arbitrate the
50 ms request spacing the DRS-240 manual specifies, so the two would transmit
over each other. The failure is not a clean error: you get intermittent CRC
mismatches, responses attributed to the wrong slave, and readings that are
occasionally just wrong. Retries paper over enough of it to make the whole
thing look like bad wiring.

So the bus stays owned by one process. What multiplies is everything above it
— one poller thread, one state file, one snmpd and one LibreNMS device per
supply. The snmpd has to multiply because LibreNMS identifies a device by its
sysObjectID, sysName and UPS-MIB, and an snmpd process has only one of each.

`RtuMaster` holds a lock across the whole transaction including its retry
loop, keeps `min_interval` on the instance, and takes the slave address per
call, so sharing one instance is what makes the spacing correct *between*
supplies as well as within one. That is the entire mechanism: no broker, no
queue.

### Addresses

The slave ID is `0x8X` with X = 0–3, strapped on CN1 A0/A1 — so **a bus holds
at most four DRS-240s** and there is no `0x84`. Supplies ship with CN1
unconnected, which reads `0x83`, so every one after the first has to be
strapped before it joins the bus. Two at the same address collide on every
poll and give you CRC errors rather than anything that says "duplicate
address". [`docs/WIRING.md`](docs/WIRING.md) has the strapping table and the
bus topology.

### What this does not do

- **No second serial port.** Every unit shares the one master and the one
  `[modbus] port` in `drs240.conf`. Two adapters would want one master per
  port; nothing here is shaped wrongly for that, it just is not written.
- **No fair scheduling.** A supply that stops answering holds the bus lock for
  `timeout × (retries + 1)` — 1.5 s with the shipped defaults — on every one
  of its polls, delaying the other units' fast event tick by that much. Two
  healthy supplies never notice. If you expect one to be absent for long
  stretches, lower `retries` in `drs240.conf`; it applies to the whole bus.

## Email and Matrix alerts, without waiting for a poller

Independently of LibreNMS, the bridge watches each supply's status registers
every two seconds and tells you the moment something changes — mains lost,
mains back, battery low, overload, comms lost — the way apcupsd does. By local
sendmail, a remote SMTP server, a Matrix room, or several of them at once:
`method = smtp, matrix` with an `[smtp]` and a `[matrix]` block.

```ini
[notify]
enabled = yes
method = sendmail
from = drs240@example.org
to = ops@example.org
```

```bash
sudo drs240 notify           # what is configured, and whether it works
sudo drs240 notify --test    # send one by each method now, don't wait for an outage
```

The subject starts with the unit's name, so messages from two identical
supplies can be told apart. Each unit has its own event detector and its own dedup
window, so a mains failure on one does not suppress the other's.

Failed sends retry with a backoff spanning about fifteen minutes, because the
event most worth sending is the one most likely to have taken the network with
it. One method being down does not hold up the others. There is also an apcupsd-style `exec` hook for running a script on an
event — [`examples/drs240-event.sh`](examples/drs240-event.sh) shuts the
machine down cleanly when the battery is depleted, and uses `$DRS240_UNIT` so
only the supply actually feeding the Pi can trigger it.

Installing also stops `needrestart` from restarting `drs240d` after a
library upgrade, which on a stock Ubuntu box would otherwise happen monthly. A
restart that lands during a mains failure sends no mail about it, because the
outage was already under way when monitoring began. The cost is that library
fixes, including those for the snmpd processes it runs, wait for a reboot or a
restart you run yourself. The uptime LibreNMS shows is unaffected either way:
the agents serve `hrSystemUptime`, the machine's own.

Full details, SMTP and Matrix recipes and the event list: [`docs/NOTIFICATIONS.md`](docs/NOTIFICATIONS.md).

## What LibreNMS discovers

Per supply: voltage (battery, output, input) · current (battery, output) ·
output power · percentage load · battery temperature · charge remaining ·
time on battery · estimated runtime · battery status · output source ·
self-test result · alarm count. All from LibreNMS's stock `rfc1628` modules.

Plus three things RFC 1628 has no object for, via the optional discovery file:
internal ambient temperature, charger stage (CC / CV / float / full), and
whether the Modbus link itself is healthy.

## Requirements

- Raspberry Pi, or any Debian/Ubuntu
- `snmpd`, Python 3.7+ and `python3-serial`, which installing brings in
- A USB RS485 adapter
- LibreNMS you can drop three files into (see the note on upgrades in
  [`librenms/README.md`](librenms/README.md))

## Install

Download the `.deb` from the
[latest release](https://github.com/JohnDepon/meanwell-drs240-snmp-bridge/releases/latest)
to the Pi, and in the same directory:

```bash
sudo apt install ./drs240-bridge_*.deb
```

Or install from a copy of this directory instead, not as well:

```bash
sudo ./install.sh
```

Both do the same. Installing asks nothing and assumes nothing about what is
connected. It installs the program, creates an unprivileged `drs240` user in
`dialout`, and enables `drs240d.service` at boot. **The service will not start
until at least one UPS is configured**, and says so in the journal if you try.

Everything lives under `/opt/drs240` — code, config, and each agent's
persistent directory. The only things written outside that tree are the
`drs240d.service` unit file, the `drs240` symlink on the PATH and
`/etc/needrestart/conf.d/drs240.conf`. The package puts the first two under
`/usr/lib/systemd/system` and `/usr/bin`, `install.sh` under
`/etc/systemd/system` and `/usr/local/bin`.
`/etc/snmp`, `/var/lib/snmp`, `/usr/share/snmp` and the Pi's own snmpd are
left exactly as they are, so the Pi goes on reporting itself as an ordinary
Linux host on port 161.

One runtime path stays outside on purpose: the readings and the generated
snmpd configuration go in `/run/drs240`, which is tmpfs. On `/opt` the
readings alone would be a few hundred thousand SD-card writes a day for files
that are meaningless across a reboot.

To upgrade, install the newer `.deb`, or re-run `install.sh` from the newer
copy. Either replaces everything under `/opt/drs240` except `drs240.conf` and
your unit files, and writes the current templates beside them as `*.dist` to
diff against. The package restarts the service for you; after `install.sh`,
run `sudo systemctl restart drs240d`.

To move from `install.sh` to the package, just install the package. It takes
over and keeps your configuration.

To remove it all again, see [Uninstall](#uninstall).

### Set up the supplies

With them wired and powered:

```bash
sudo drs240 setup
```

```
Scanning /dev/ttyUSB0 ...
  0x83  new: DRS-240-24  serial 250100000001  output 27.4 V 4.1 A, battery 27.4 V
  0x82  new: DRS-240-24  serial 250100000002  output 27.4 V 0.9 A, battery 27.4 V
Not all there? Two supplies on one address cannot be told apart; every one
after the first needs its address strapped on CN1. See docs/WIRING.md.

0x83  DRS-240-24  serial 250100000001  output 27.4 V 4.1 A, battery 27.4 V
  Short name, used in logs, mail and SNMP [ups1]: primary-ups
  Description [primary-ups]: Rack A DC UPS
  What does it power? (optional): Switch and router
  Battery capacity in Ah (0 = unknown, no runtime estimate) [0]: 50
  SNMP port [1161]:
...
SNMP access
  Address of your SNMP poller, e.g. LibreNMS [127.0.0.1]: 192.0.2.5
  SNMP community [drs240]:
  Location (optional): Athens

This will create:
  /opt/drs240/etc/units/primary-ups.conf
  /opt/drs240/etc/units/backup-ups.conf
  Go ahead? [Y/n]:
```

It writes one file per supply and offers to start the service. Run it again
after connecting another: it asks only about supplies that are new, and never
changes an existing file.

Fewer lines than supplies? The missing ones are still on the factory `0x83`
together. Strap CN1 on all but one — [`docs/WIRING.md`](docs/WIRING.md).
Nothing at all? Swap A+ and B−; reversed RS485 polarity fails silently and is
by far the most common cause.

### Check it

```bash
sudo drs240 units                      # what is configured
sudo drs240 --unit primary-ups ups     # the UPS view LibreNMS will see
snmpwalk -v2c -c drs240 localhost:1161 .1.3.6.1.2.1.33
```

Then patch LibreNMS and add each supply as its own device, on its own port —
[`librenms/README.md`](librenms/README.md).

`sudo` because the unit files hold the SNMP community and are readable only by
root and the `drs240` group. Everything also works before you have wired
anything, against the simulated PSU in `tests/`:

```bash
python3 /opt/drs240/tests/run_all.py
```

## Configuration

Two kinds of file, and every setting belongs in exactly one of them:

| File | Holds |
|---|---|
| `/opt/drs240/etc/drs240.conf` | What the supplies share: serial port, poll timing, mail, Matrix, logging. Nothing about an individual UPS, even if there is only one. |
| `/opt/drs240/etc/units/<name>.conf` | Everything about one UPS: its address, name, battery, and SNMP port, community and allowed addresses. |

A setting in the wrong file is ignored, with a warning in the log naming the
file it belongs in. Apply changes with `sudo systemctl restart drs240d`.

```ini
# units/primary-ups.conf
[modbus]
# 0x83 unless you have strapped CN1
slave_id = 0x83

[ups]
name = Rack A DC UPS
# without this there is no runtime estimate
battery_capacity_ah = 50

[snmp]
# a different one for each UPS
port = 1161
community = drs240
allow = 127.0.0.1, 192.0.2.5
```

`battery_capacity_ah` is the one the PSU cannot tell you. Leave it at 0 and
`upsEstimatedMinutesRemaining` is omitted from that supply's walk entirely
rather than guessed at. Comments go on a line of their own; after a value they
become part of it.

**The file name is the unit name.** `primary-ups.conf` is the unit
`primary-ups` in log lines, in mail subjects, in `$DRS240_UNIT` in the exec
hook, in `--unit primary-ups`, and as the sysName `drs240-primary-ups`. Letters,
digits, `-` and `_`. To rename a unit, rename the file and restart the
service; keep its `[snmp] port` and LibreNMS will carry on with the same
device.

**To write one by hand**, start from the commented template:

```bash
sudo install -m 0640 -g drs240 /opt/drs240/etc/unit.conf.dist \
    /opt/drs240/etc/units/ups1.conf
sudo nano /opt/drs240/etc/units/ups1.conf
sudo systemctl restart drs240d
```

**To remove a UPS**, delete its file and restart the service.

`[poll]`, `[notify]`, `[smtp]` and `[matrix]` settings in `drs240.conf` are
defaults, and can be repeated in a unit file to change them for that UPS only — a different
`to =` for one rack, for example.

**There are no snmpd files to edit.** The service generates each agent's
configuration from its unit file every time it starts, in
`/run/drs240/snmpd/<name>/`. Anything `[snmp]` does not cover, such as SNMPv3
users, goes in `/opt/drs240/etc/snmpd.local.conf` as ordinary net-snmp
directives, which every agent reads:

```
createUser drs240ro SHA-256 "<auth pass>" AES "<priv pass>"
rouser drs240ro priv -V upsonly
```

## Commands

| Command | Does |
|---|---|
| `drs240 setup` | Detect the connected supplies and create a unit file for each new one |
| `drs240 units` | List the configured units, their addresses and ports |
| `drs240 probe` | Scan all four slave IDs and report what answers, changing nothing |
| `drs240 probe --dump` | Also dump every documented register, both function codes |
| `drs240 read` | Read one supply directly and print it, once |
| `drs240 ups` | Show the UPS-MIB view, including active alarms |
| `drs240 notify` | Show the email and Matrix setup and whether it will work |
| `drs240 notify --test` | Send a test message now, by each method |
| `drs240 notify --preview` | Print the messages instead of sending them |
| `drs240 notify --list-events` | Every event name you can filter on |
| `drs240 ups --walk` | Print every UPS-MIB OID with its value |
| `drs240 walk` | Same for the bridge's own enterprise tree |
| `drs240 oids` | List the enterprise tree with descriptions |
| `drs240 json` | Print one supply's state file |
| `drs240 set <param> <value> --yes` | Write a parameter to one supply |
| `drs240 daemon` | Run the poller and the agents in the foreground; what the service runs |

Everything that talks to one supply — `read`, `ups`, `json`, `set`, `walk`,
`notify` — takes `-u` / `--unit NAME`, and requires it once more than one unit
is configured. It refuses to guess rather than read or write the wrong supply.
`setup`, `units`, `probe`, `oids` and `daemon` work across the whole bus and
never need it.

`probe`, `read` and `set` open the serial port themselves, so stop `drs240d`
first — two masters on one bus will collide. `setup` offers to do that for
you, and starts it again afterwards.

### Writing settings

```bash
sudo systemctl stop drs240d
sudo drs240 --unit primary-ups set vout 27.6 --yes
sudo systemctl start drs240d
```

It refuses without `--yes`. **The DRS-240 commits parameter writes to EEPROM
immediately by default**, so do not script this on a short interval.

`set` cannot change a supply's Modbus address — that is strapped on CN1, not
stored in a register. [`docs/WIRING.md`](docs/WIRING.md) has the table.

## Tests

`tests/` carries a simulated DRS-240-24 and eight suites — Modbus framing and
scaling, the poller and enterprise tree, the UPS-MIB presentation, event
detection with delivery to a real SMTP conversation and a small Matrix server, the multi-unit
sharing boundary, setup and the service itself, and the packaging. No hardware
required:

```bash
python3 tests/run_all.py
```

The multi-unit suite is the one worth knowing about: config layering, derived
state file paths, two pollers on one shared master with separate counters and
detectors, one supply failing without taking the other down, and both polling
concurrently from threads. The simulator answers a set of addresses
(`sim.SLAVES`) rather than a single one.

The Modbus CRC is checked against every worked frame printed in sections
5.4.2 and 5.4.3 of MEAN WELL's instruction manual.

## Troubleshooting

**`drs240d` will not start: "no unit config files in ...".** No UPS has been
configured yet. Run `sudo drs240 setup`, or write a file by hand — see
[Configuration](#configuration). Other refusals work the same way: two units
on one address or one port, or a value that cannot be right, stop the service
with exit status 78 and one line naming the file. systemd does not retry
those, since starting again cannot fix a config file.

```bash
journalctl -u drs240d -n 20
```

**The log says "ignoring settings that belong in ...".** The settings it lists
are in the wrong file and have no effect there. Move them to the file named.

**`drs240 probe` finds nothing.** Swap A+ and B−. Then check the adapter is
switched to RS485, the PSU has power, and you are on the right device node
(`dmesg | grep ttyUSB`).

**`drs240 probe` finds fewer supplies than you connected.** The missing ones
are sharing an address — almost always two still at the factory `0x83`. Strap
CN1 on all but one; see [`docs/WIRING.md`](docs/WIRING.md). A collision does
not announce itself, it just makes one or both stop answering cleanly.

**One unit polls fine, another logs `commfail` constantly.** That supply's
stub off the bus, its termination, or its address. Every log line about a
supply is tagged with the unit, in the logger name rather than the message, so
nothing can leave it out: `drs240.daemon.ups2`, `drs240.device.ups2`,
`drs240.notify.ups2`, `drs240.snmpd.ups2`. Lines about the bus itself —
`drs240.modbus` — carry no unit, because one master serves every supply.

A failure that keeps repeating is only warned about once a minute, with the
run length (`poll failed: ... (37 in a row)`), and the repeats in between go
to `debug`. A supply that is simply unplugged used to produce one identical
pair of lines per poll until nothing else was readable. Recovery says so:
`polling recovered after 37 failed polls`.

**Probe works, `drs240 read` gives Modbus exception 0x02.** Illegal data
address — the firmware disagrees with the register map. Run
`drs240 probe --dump` and compare against [`docs/REGISTERS.md`](docs/REGISTERS.md),
which explains where the manual contradicts itself and which reading its own
worked examples support.

**Readings are out by a factor of ten.** The PSU reports its own scaling and
the bridge uses it, then sanity-checks the result against the model's nominal
voltage and logs a warning if it looks wrong. `drs240 read` prints the factors
it decoded.

**`drsPollErrors` climbing but polls still succeed.** Marginal RS485. Enable
the adapter's 120 Ω terminator, add one across RJ45 pins 6–7 at the far end of
the bus, or shorten the cable. `level = DEBUG` in
`/opt/drs240/etc/drs240.conf` logs every retry. With several supplies, check
whether the errors are spread across units — the bus — or concentrated in one,
which points at that supply's stub.

**LibreNMS detects the device as `linux`.** You added it on port 161, not one
of the agent ports. See [`librenms/README.md`](librenms/README.md) §6.

**A UPS does not answer SNMP.** `journalctl -u drs240d | grep snmpd` shows
what its agent said, under the unit's name. `Error opening specified endpoint`
means something else already has that port: `sudo ss -lunp | grep 1161`. From
another host, check that its address is in that unit's `[snmp] allow`. On
Debian with AppArmor enforcing, snmpd needs several extra paths allowed — the
installer prints them, and they are repeated in the LibreNMS README.

**Mail works from `drs240 notify --test` but the daemon logs "Temporary
failure in name resolution".** The CLI runs as you, unsandboxed; the daemon
runs under systemd. `RestrictAddressFamilies` in `drs240d.service` has to
include `AF_INET` or `getaddrinfo()` cannot reach the resolver, and the error
says nothing about why. The shipped unit lists `AF_UNIX AF_INET AF_INET6
AF_NETLINK`; if yours has been tightened, that is the line to put back.

**`snmpd[...]: Connection from UDP: ...` on every LibreNMS poll.** net-snmp
built with libwrap logs each incoming request at `LOG_INFO`. The UPS agents
run with `-LEw`, so only warnings and above are logged. For the Pi's own
snmpd, `sudo systemctl edit snmpd` and set an `ExecStart` with `-LOw`, or drop
the `-Lsd` from `/etc/default/snmpd`.

**Hundreds of "Cannot find module" / "Cannot adopt OID" lines, or "Cannot
rename /var/lib/snmp/snmpd.conf".** Those come from an snmpd that was not
given its `snmp.conf`, which is where MIB loading is disabled and the
persistent directory is set. The UPS agents always are, so look for another
one: an snmpd started by hand, or with `-C -c <file>`, which suppresses
*every* default config file.

**`drs240d` is `enabled` but does not start after a reboot, yet `systemctl
start` works by hand.** Ask the journal what happened during that boot:

```bash
journalctl -b -u drs240d
```

No entries at all means the unit was never started — the job was either not
queued (check `systemctl is-enabled drs240d`) or was discarded.
systemd discards jobs to break ordering cycles, and says so once at the top of
the boot:

```bash
journalctl -b | grep -i "ordering cycle"
```

Entries ending in a failure mean the opposite problem — it started and died,
and the log says why. To stay clear of cycles `drs240d` is not ordered after
`multi-user.target`, because a unit that is `WantedBy=` a target must not also
be `After=` it, and it does not wait for `network-online.target`.

**`could not open port /dev/ttyUSB0: Operation not permitted`.** That is
EPERM, not EACCES, so it is the device cgroup rather than `dialout`
membership. `DeviceAllow=char-ttyUSB` resolves the group name through
`/proc/devices` when the unit starts, and systemd drops entries it cannot
resolve — so booting with the adapter unplugged leaves the node denied until a
restart. `drs240d.service` pulls in `modprobe@usbserial.service` first, which
is the workaround `systemd.resource-control(5)` documents.

**`snmpd[...]: could not open netlink socket` repeating in syslog.** systemd
sandboxing is blocking `AF_NETLINK`, which net-snmp's `ipaddress_linux`
module needs to enumerate the host's addresses. Find out which daemon it is
first — the PID is in the log line:

```bash
systemctl status <pid>
```

If it is `drs240d`, its `RestrictAddressFamilies=` has lost `AF_NETLINK`.
Re-run `install.sh` and restart it.

If it is the Pi's own `snmpd`, that is a Debian packaging issue, not
something this project introduced. Fix it with a drop-in rather than editing
the shipped unit:

```bash
sudo systemctl edit snmpd
```

```ini
[Service]
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
```

```bash
sudo systemctl restart snmpd
```

The messages are noise either way — snmpd carries on serving everything else
— but they fill the log.

## Uninstall

If you installed the package:

```bash
sudo apt purge drs240-bridge
```

If you used `install.sh`, from a copy of this directory:

```bash
sudo ./install.sh --uninstall
```

Either stops the service and removes everything that installing and
`drs240 setup` created: the service, `/opt/drs240`, the `drs240` command, the
needrestart override and the `drs240` user. **Your configuration goes too,
without asking.** `apt remove` instead of `apt purge` keeps it, or copy it
first:

```bash
sudo cp -a /opt/drs240/etc ~/drs240-etc
```

Three things stay:

- the `python3-serial`, `snmpd` and `snmp` packages, since something else may
  use them;
- lines you added to other files by hand, for example for AppArmor.
  `sudo grep -rl /opt/drs240 /etc` finds them, and `install.sh` lists them;
- LibreNMS, usually on another machine: delete the UPS devices there.

If mail is on, expect one last "Monitoring stopped".

## Where the numbers come from

Register addresses, scaling, bit definitions and timing are from the MEAN WELL
*DRS Series Instruction Manual* (`DRS-240,480-E`) section 5.4; the RJ45 and
CN1 pinouts and the model ratings are from the DRS-240 datasheet.
`drs240/registers.py` cites the specific section for anything non-obvious.

The vendor documents are not redistributed here — they are not ours to
publish, and they get revised. Fetch them from the source:

| Document | Where |
|---|---|
| DRS Series instruction manual (the register map) | [meanwell.com](https://www.meanwell.com/Upload/PDF/DRS-240,480.pdf) |
| DRS-240 datasheet (pinouts, ratings) | [meanwell.com](https://www.meanwell.com/Upload/PDF/DRS-240/DRS-240-spec.pdf) |
| DRS-240 product page, all variants | [meanwell.com](https://www.meanwell.com/webapp/product/search.aspx?prod=DRS-240) |
| Waveshare USB TO RS232/485 (C) wiki | [waveshare.com](https://www.waveshare.com/wiki/USB_TO_RS232/485_(C)) |

Check the revision date against what you read here before trusting a register
address: `drs240 probe --dump` is the tiebreaker, and
[`docs/REGISTERS.md`](docs/REGISTERS.md) records where the manual contradicts
itself.

Every estimate in the UPS presentation — state of charge, runtime — is
documented as an estimate in [`docs/UPS-MIB.md`](docs/UPS-MIB.md), with the
curve and the formula written out.

## Layout

```
drs240/          the package
  modbus.py      Modbus RTU master (pyserial only, no pymodbus), thread-safe
  registers.py   register map, scaling, status bit decoding
  device.py      high-level device: read_all(), probe(), factor sanity check
  daemon.py      what drs240d.service runs: poll loop, fast event tick, state
                 files, UPS counters; one thread per unit, one shared master
  agent.py       one snmpd per unit, configured from the unit file and
                 watched; *.conf.in beside it are its templates
  setup.py       `drs240 setup`: detect the supplies, write their unit files
  events.py      edge-triggered event detection
  notify.py      delivery over SMTP, sendmail and Matrix, plus the exec hook
  upsmib.py      RFC 1628 presentation
  oids.py        the bridge's own enterprise tree
  passpersist.py net-snmp pass_persist, serves either tree
  config.py      drs240.conf plus the unit files, and which holds what
  cli.py         drs240 [--unit NAME] <subcommand>
bin/             entry points installed to /opt/drs240/bin
etc/
  drs240.conf    settings shared by every supply
  unit.conf.dist template for units/<name>.conf, one per supply
  needrestart/   keeps library upgrades from restarting the service
systemd/         drs240d.service, the only one
mibs/            MEANWELL-DRS-MIB.txt
librenms/        the LibreNMS patch: OS definition, discovery, icon, setup
examples/        an event hook script to adapt
tests/           simulated PSU and eight test suites
docs/            wiring, registers, UPS-MIB mapping, wiring diagram
install.sh       installer, and uninstaller with --uninstall
packaging/       builds the .deb: packaging/build-deb.sh, on any Debian
LICENSE          GNU GPL v3
```

## License

Copyright (C) 2026 JohnDepon

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either **version 3** of the License, or (at your option) any later
version.

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

You should have received a copy of the GNU General Public License along with
this program. If not, see <https://www.gnu.org/licenses/>. The full text is in
[`LICENSE`](LICENSE).

LibreNMS is GPLv3 as well, so the OS definition, discovery file and icon under
`librenms/` are licence-compatible with it if you ever want to send them
upstream.

The MEAN WELL and Waveshare documents this was written from are **not**
covered by that licence and are not redistributed here — see the table above
for where to fetch them.
