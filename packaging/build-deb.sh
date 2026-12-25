#!/bin/bash
# Build the Debian package from this source tree.
#
#   packaging/build-deb.sh [output directory]
#
# Needs nothing but dpkg-deb, so any Debian, Ubuntu or Raspberry Pi OS will do.
# The version is the one in drs240/__init__.py.
#
# The layout is install.sh's, except that a package belongs in /usr: the unit
# file is in /usr/lib/systemd/system and the command in /usr/bin.

set -euo pipefail

OUT="$(cd "${1:-.}" && pwd)"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

VERSION=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' drs240/__init__.py)
ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT
APP=$ROOT/opt/drs240

mkdir -p "$APP/etc/units" "$ROOT/DEBIAN" "$ROOT/usr/bin" \
         "$ROOT/usr/lib/systemd/system" "$ROOT/usr/share/doc/drs240-bridge" \
         "$ROOT/etc/needrestart/conf.d"
cp -r drs240 bin mibs README.md docs librenms tests examples "$APP/"
# The vendors' PDFs are not ours to distribute. See .gitignore.
find "$APP" \( -name __pycache__ -o -name '*.pdf' \) -prune -exec rm -rf {} +
cp etc/drs240.conf "$APP/etc/drs240.conf.dist"
cp etc/unit.conf.dist "$APP/etc/unit.conf.dist"
cp etc/needrestart/drs240.conf "$ROOT/etc/needrestart/conf.d/drs240.conf"
cp systemd/drs240d.service "$ROOT/usr/lib/systemd/system/"
cp LICENSE "$ROOT/usr/share/doc/drs240-bridge/copyright"
ln -s /opt/drs240/bin/drs240 "$ROOT/usr/bin/drs240"

echo /etc/needrestart/conf.d/drs240.conf > "$ROOT/DEBIAN/conffiles"
cp packaging/postinst packaging/prerm packaging/postrm "$ROOT/DEBIAN/"
sed -e "s/@VERSION@/$VERSION/" -e "s/@SIZE@/$(du -sk "$ROOT" | cut -f1)/" \
    packaging/control > "$ROOT/DEBIAN/control"

# Whatever the umask or the checkout made of them.
chmod -R u=rwX,go=rX "$ROOT"
chmod 0755 "$ROOT"/DEBIAN/p* "$APP"/bin/*

# xz, because Ubuntu's default of zstd cannot be read by Debian 11.
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT"
