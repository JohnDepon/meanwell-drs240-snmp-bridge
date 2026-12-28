#!/bin/bash
# Install the DRS-240 Modbus-to-SNMP bridge on a Raspberry Pi (or any Debian).
#
#   sudo ./install.sh               install, or upgrade
#   sudo ./install.sh --uninstall   remove all of it, your configuration too
#
# What it sets up:
#   drs240d.service   the whole system in one service, enabled at boot: it
#                     polls every supply over Modbus and runs one snmpd per
#                     supply, each presenting it as an RFC 1628 UPS
#   drs240            the command line tool
#
# It does not decide which supplies you have. `sudo drs240 setup` detects them
# afterwards and writes a config file for each; until there is one the service
# refuses to start and says so.
#
# Everything this project owns lives under /opt/drs240 -- code, config, and
# snmpd's persistent directory. The only things written outside that tree are
# the systemd unit file, the /usr/local/bin/drs240 symlink, and -- if
# needrestart is installed -- one file in /etc/needrestart/conf.d, which is
# the only place it reads overrides from.
# /etc/snmp, /var/lib/snmp, /usr/share/snmp and the Pi's own snmpd
# are not touched, so the Pi keeps reporting itself as an ordinary Linux host
# on port 161 and LibreNMS sees it as a separate device.
#
# Re-running it is safe and is the normal way to upgrade: everything under
# /opt/drs240 is replaced wholesale except drs240.conf and your unit files.
# The current templates are always written alongside as *.dist so you can diff
# against them.

set -euo pipefail

PREFIX=/opt/drs240
CONF_DIR=$PREFIX/etc
CONF=$CONF_DIR/drs240.conf
UNIT_DIR=$CONF_DIR/units
VAR_DIR=$PREFIX/var/snmpd
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# A mistyped option must not install, or remove, anything.
case "$*" in
    ""|--uninstall) ;;
    *) echo "Usage: sudo ./install.sh [--uninstall]" >&2; exit 2 ;;
esac

if [[ $EUID -ne 0 ]]; then
    echo "Run this with sudo." >&2
    exit 1
fi

# Two installers for one set of files would leave dpkg's records wrong.
if [[ "$(dpkg-query -W -f '${db:Status-Status}' drs240-bridge 2>/dev/null)" == installed ]]; then
    echo "The drs240-bridge package is installed here. Use that instead:" >&2
    echo "  upgrade   sudo apt install ./drs240-bridge_<version>_all.deb" >&2
    echo "  remove    sudo apt purge drs240-bridge" >&2
    exit 1
fi

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33m    %s\033[0m\n' "$*"; }

# Everything the rest of this script creates, in reverse. Safe to run again if
# it stops half way.
if [[ "$*" == --uninstall ]]; then
    say "Stopping and removing the service"
    if [[ -f /etc/systemd/system/drs240d.service ]]; then
        systemctl disable --now drs240d.service
    fi
    # The .d directory is what `systemctl edit drs240d` makes.
    rm -rf /etc/systemd/system/drs240d.service /etc/systemd/system/drs240d.service.d
    systemctl daemon-reload
    # Or a service that had failed stays listed as "not-found failed".
    systemctl reset-failed drs240d.service 2>/dev/null || true

    say "Removing the program, its configuration and its user"
    rm -rf "$PREFIX"
    rm -f /usr/local/bin/drs240 /etc/needrestart/conf.d/drs240.conf
    if id -u drs240 >/dev/null 2>&1; then
        userdel drs240
    fi
    # userdel usually takes the group with it; login.defs decides.
    if getent group drs240 >/dev/null; then
        groupdel drs240
    fi
    echo "Done. Nothing is left in $PREFIX."

    # Lines the documentation has people add by hand, for AppArmor or msmtp.
    leftovers=$(grep -rlsIF "$PREFIX" /etc || true)
    if [[ -n "$leftovers" ]]; then
        warn "These files of yours still mention $PREFIX:"
        printf '      %s\n' "$leftovers"
    fi
    echo "The python3-serial, snmpd and snmp packages stay: other software may"
    echo "use them. In LibreNMS, delete the UPS devices yourself."
    exit 0
fi

say "Checking dependencies"
missing=()
python3 -c 'import serial' 2>/dev/null || missing+=(python3-serial)
command -v snmpd >/dev/null || missing+=(snmpd)
command -v snmpwalk >/dev/null || missing+=(snmp)
if [[ ${#missing[@]} -gt 0 ]]; then
    echo "Installing: ${missing[*]}"
    apt-get update
    apt-get install -y "${missing[@]}"
else
    echo "python3-serial, snmpd and snmp are present."
fi

say "Creating the drs240 service user"
if ! getent group drs240 >/dev/null; then
    groupadd --system drs240
fi
if ! id -u drs240 >/dev/null 2>&1; then
    useradd --system --gid drs240 --groups dialout \
            --home-dir /nonexistent --shell /usr/sbin/nologin drs240
    echo "Created user drs240 (member of dialout)."
else
    usermod -aG dialout drs240
    echo "User drs240 already exists; ensured dialout membership."
fi

say "Installing the program to $PREFIX"
mkdir -p "$PREFIX"
# Removed first rather than merged over: a file that was renamed or dropped
# upstream would otherwise stay behind and go on being imported.
rm -rf "$PREFIX/drs240" "$PREFIX/bin" "$PREFIX/mibs" \
       "$PREFIX/docs" "$PREFIX/librenms" "$PREFIX/tests" "$PREFIX/examples"
cp -r "$SRC/drs240" "$SRC/bin" "$SRC/mibs" "$SRC/README.md" "$SRC/docs" \
      "$SRC/librenms" "$SRC/tests" "$SRC/examples" "$PREFIX/"
chmod 0755 "$PREFIX"/bin/*
chmod 0755 "$PREFIX/librenms/apply-to-librenms.sh" "$PREFIX/examples/drs240-event.sh"
find "$PREFIX" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
ln -sf "$PREFIX/bin/drs240" /usr/local/bin/drs240
echo "Installed. 'drs240' is on your PATH."

say "Configuration in $CONF_DIR"
mkdir -p "$UNIT_DIR"
chmod 0755 "$CONF_DIR" "$UNIT_DIR"
cp "$SRC/etc/drs240.conf" "$CONF.dist"
cp "$SRC/etc/unit.conf.dist" "$CONF_DIR/unit.conf.dist"
chmod 0644 "$CONF.dist" "$CONF_DIR/unit.conf.dist"
if [[ -f "$CONF" ]]; then
    echo "$CONF exists; leaving it alone."
    echo "The current defaults are in $CONF.dist if you want to diff."
else
    cp "$SRC/etc/drs240.conf" "$CONF"
    chmod 0644 "$CONF"
    echo "Wrote $CONF, the settings every UPS shares."
fi

# If a password or token has been put in it, it should not be world-readable.
# The service runs as drs240, so 0640 root:drs240 still serves it.
if grep -qE '^[[:space:]]*(password|access_token)[[:space:]]*=[[:space:]]*[^[:space:]]' "$CONF" 2>/dev/null; then
    chmod 0640 "$CONF"
    chgrp drs240 "$CONF"
    warn "$CONF holds a password or token, so it is now 0640 root:drs240."
    warn "Consider password_file or access_token_file, a 0600 file, instead."
fi

shopt -s nullglob
unit_files=("$UNIT_DIR"/*.conf)
shopt -u nullglob
if [[ ${#unit_files[@]} -gt 0 ]]; then
    # They hold the SNMP community. Same reasoning as the password above.
    chmod 0640 "${unit_files[@]}"
    chgrp drs240 "${unit_files[@]}"
    echo "Configured units, left as they are:"
    printf '  %s\n' "${unit_files[@]}"
fi

# snmpd rewrites its persistent state at start-up and shutdown, and
# ProtectSystem=strict makes /opt read-only, so the service grants this one
# path with ReadWritePaths=.
mkdir -p "$VAR_DIR"
chown -R drs240:drs240 "$VAR_DIR"
chmod 0750 "$VAR_DIR"

# AppArmor on Debian/Ubuntu confines snmpd to its own config and data paths,
# and none of ours are in that profile.
if [[ -d /etc/apparmor.d ]] && aa-status --enabled 2>/dev/null; then
    if [[ -f /etc/apparmor.d/usr.sbin.snmpd ]]; then
        warn "AppArmor is enforcing a profile on snmpd."
        warn "If the journal shows snmpd failing to start, add these lines to"
        warn "/etc/apparmor.d/local/usr.sbin.snmpd and reload apparmor:"
        warn "    /run/drs240/** r,"
        warn "    $VAR_DIR/** rw,"
        warn "    $PREFIX/bin/* ix,"
        warn "    $PREFIX/drs240/** r,"
        warn "    $CONF_DIR/** r,"
    fi
fi

# needrestart would otherwise restart drs240d after every library upgrade. A
# restart during a mains failure sends no onbattery mail -- see the comments in
# the file itself for that and for the trade-off.
if [[ -d /etc/needrestart ]]; then
    say "Telling needrestart to leave drs240d alone"
    mkdir -p /etc/needrestart/conf.d
    cp "$SRC/etc/needrestart/drs240.conf" /etc/needrestart/conf.d/drs240.conf
    chmod 0644 /etc/needrestart/conf.d/drs240.conf
    echo "Installed /etc/needrestart/conf.d/drs240.conf."
    echo "Library updates now need a reboot, or a restart you run yourself."
fi

say "Installing and enabling the service"
cp "$SRC/systemd/drs240d.service" /etc/systemd/system/drs240d.service
chmod 0644 /etc/systemd/system/drs240d.service
systemctl daemon-reload
systemctl enable drs240d.service
echo "drs240d.service will start at every boot."

if [[ ${#unit_files[@]} -gt 0 ]]; then
    cat <<EOF

$(printf '\033[1m==> Next step\033[0m')

  Restart the service to run what was just installed:
         sudo systemctl restart drs240d

  Connected another UPS? sudo drs240 setup

EOF
    exit 0
fi

cat <<EOF

$(printf '\033[1m==> Next steps\033[0m')

  No UPS is configured yet, and the service will not start until one is.

  1. Connect the supplies, then detect and configure them:
         sudo drs240 setup
     It asks a few questions about each one it finds, writes
     $UNIT_DIR/<name>.conf and starts the service.
     Nothing found? See $PREFIX/docs/WIRING.md.
     Adapter not on /dev/ttyUSB0? Set [modbus] port in
     $CONF first.

  2. Check the readings:
         sudo drs240 units
         sudo drs240 ups

  3. Patch LibreNMS and add each UPS as its own device, on its own port:
         see $PREFIX/librenms/README.md

  4. Turn on email or Matrix alerts for power events (off by default):
         edit the [notify] section of $CONF, then
         sudo drs240 notify --test
         see $PREFIX/docs/NOTIFICATIONS.md

  To check the installation with no hardware attached:
         python3 $PREFIX/tests/run_all.py

EOF
