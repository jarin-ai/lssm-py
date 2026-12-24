#!/bin/sh
# Build installable lssm-gui packages into dist/.
#
#   packaging/build.sh deb     Debian / Ubuntu / Mint package (needs dpkg-deb)
#   packaging/build.sh rpm     Fedora / RHEL / openSUSE package (needs rpmbuild)
#   packaging/build.sh all     both (the default)
#
# Environment overrides:
#   PKG_RELEASE   package revision (default 1)
#   MAINTAINER    "Name <email>" for the .deb (default: from git config)
set -eu

src=$(cd "$(dirname "$0")/.." && pwd)
name=lssm-gui
version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$src/lssm/__init__.py")
release=${PKG_RELEASE:-1}
build=$src/build
dist=$src/dist

[ -n "$version" ] || { echo "Cannot read __version__ from lssm/__init__.py" >&2; exit 1; }

default_maintainer() {
    gname=$(git -C "$src" config user.name 2>/dev/null || true)
    gmail=$(git -C "$src" config user.email 2>/dev/null || true)
    if [ -n "$gname" ] && [ -n "$gmail" ]; then
        echo "$gname <$gmail>"
    else
        echo "lssm-gui packager <root@localhost>"
    fi
}

need() {
    command -v "$1" >/dev/null 2>&1 || { echo "Error: '$1' not found. $2" >&2; exit 1; }
}

build_deb() {
    need dpkg-deb "Install it with: sudo apt install dpkg"
    maintainer=${MAINTAINER:-$(default_maintainer)}
    stage=$build/deb/${name}_${version}-${release}_all
    rm -rf "$stage"
    mkdir -p "$stage/DEBIAN" "$dist"

    "$src/packaging/install.sh" "$stage"

    doc=$stage/usr/share/doc/$name
    install -d -m 0755 "$doc"
    gzip -9n < "$src/README.md" > "$doc/README.md.gz"
    # Machine-readable copyright file; Debian calls the MIT license "Expat".
    holder=$(sed -n 's/^Copyright (c) //p' "$src/LICENSE")
    {
        echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
        echo "Upstream-Name: lssm-py"
        echo
        echo "Files: *"
        echo "Copyright: $holder"
        echo "License: Expat"
        echo
        echo "License: Expat"
        sed -n '/^Permission is hereby granted/,$p' "$src/LICENSE" | sed 's/^$/./; s/^/ /'
    } > "$doc/copyright"
    {
        echo "$name ($version-$release) unstable; urgency=medium"
        echo
        echo "  * Package built from the lssm-py source tree."
        echo
        echo " -- $maintainer  $(LC_ALL=C date -R)"
    } | gzip -9n > "$doc/changelog.Debian.gz"
    chmod 0644 "$doc"/*

    size=$(du -sk --exclude=DEBIAN "$stage" | cut -f1)
    cat > "$stage/DEBIAN/control" <<EOF
Package: $name
Version: $version-$release
Architecture: all
Maintainer: $maintainer
Installed-Size: $size
Depends: python3 (>= 3.10), systemd, procps, python3-gi | python3-pyqt6, gir1.2-gtk-4.0 | python3-pyqt6
Recommends: gir1.2-vte-3.91, pkexec | policykit-1, sudo
Section: admin
Priority: optional
Description: desktop app to manage systemd services and user scripts
 A GTK 4 or Qt 6 desktop app for monitoring, managing and inspecting systemd
 services, and for registering and running your own shell scripts.  It is a
 graphical port of lssm-tui and shares its config files and audit log format.
 .
 The GTK frontend is installed by default; installing python3-pyqt6 instead
 also satisfies the dependencies and enables the Qt frontend.
EOF

    # Byte-compile on install and clean up on removal, as dh_python3 would.
    cat > "$stage/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = configure ] && command -v py3compile >/dev/null 2>&1; then
    py3compile -p lssm-gui /usr/share/lssm-py
fi
EOF
    cat > "$stage/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
if command -v py3clean >/dev/null 2>&1; then
    py3clean -p lssm-gui
else
    find /usr/share/lssm-py -type d -name __pycache__ -prune -exec rm -rf {} +
fi
EOF
    chmod 0755 "$stage/DEBIAN/postinst" "$stage/DEBIAN/prerm"

    # Normalise permissions regardless of the umask of the build user.
    find "$stage" -type d -exec chmod 0755 {} +
    dpkg-deb --root-owner-group -Zxz --build "$stage" "$dist/${name}_${version}-${release}_all.deb"
}

build_rpm() {
    need rpmbuild "On Fedora: sudo dnf install rpm-build python3-devel desktop-file-utils. On Debian/Ubuntu: sudo apt install rpm"
    top=$build/rpm
    rm -rf "$top"
    mkdir -p "$top/SOURCES" "$top/SPECS" "$dist"

    # Source tarball from the working tree (uncommitted changes included).
    tarroot=$name-$version
    (cd "$src" && tar --exclude=__pycache__ --exclude='*.py[cod]' \
        --transform "s,^,$tarroot/," -czf "$top/SOURCES/$tarroot.tar.gz" \
        lssm packaging tests README.md LICENSE)
    cp "$src/packaging/$name.spec" "$top/SPECS/"

    # Off an RPM-based distro the BuildRequires can't be checked against the
    # rpm database, so skip that check; the files themselves are the same.
    nodeps=
    rpm -q rpm >/dev/null 2>&1 || nodeps=--nodeps

    rpmbuild -bb $nodeps \
        --define "_topdir $top" \
        --define "app_version $version" \
        --define "app_release $release" \
        "$top/SPECS/$name.spec"
    find "$top/RPMS" -name '*.rpm' -exec cp {} "$dist/" \;
}

case ${1:-all} in
    deb) build_deb ;;
    rpm) build_rpm ;;
    all) build_deb; build_rpm ;;
    *) echo "Usage: $0 [deb|rpm|all]" >&2; exit 2 ;;
esac

echo "Packages in $dist:"
ls -1 "$dist"
