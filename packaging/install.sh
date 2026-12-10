#!/bin/sh
# Install lssm-gui into a staging root, with the layout both packages share:
#
#   /usr/bin/lssm-gui                                        launcher
#   /usr/share/lssm-py/lssm/...                              Python package (private, not on sys.path)
#   /usr/share/applications/io.github.lssm.ServiceManager.desktop
#
# Usage: packaging/install.sh DESTDIR
# Used by build.sh (Debian) and by the RPM spec's %install.  Run from anywhere.
set -eu

[ $# -eq 1 ] || { echo "Usage: $0 DESTDIR" >&2; exit 2; }
dest=$1
src=$(cd "$(dirname "$0")/.." && pwd)
appdir=/usr/share/lssm-py

# Python sources only: no __pycache__, no tests.
(cd "$src" && find lssm -name '*.py' -type f) | sort | while read -r f; do
    install -D -m 0644 "$src/$f" "$dest$appdir/$f"
done

# The launcher points at the private copy of the package.  The absolute
# interpreter path follows Debian and Fedora policy (no /usr/bin/env), and -s
# keeps ~/.local site-packages from shadowing system modules.
install -d -m 0755 "$dest/usr/bin"
cat > "$dest/usr/bin/lssm-gui" <<EOF
#!/usr/bin/python3 -s
"""Launcher for lssm-gui (Linux systemctl manager, GTK or Qt GUI)."""

import sys

sys.path.insert(0, "$appdir")

from lssm.__main__ import main  # noqa: E402

sys.exit(main())
EOF
chmod 0755 "$dest/usr/bin/lssm-gui"

install -D -m 0644 "$src/packaging/io.github.lssm.ServiceManager.desktop" \
    "$dest/usr/share/applications/io.github.lssm.ServiceManager.desktop"
