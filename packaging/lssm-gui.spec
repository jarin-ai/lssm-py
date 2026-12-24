# RPM spec for lssm-gui.  Build it with packaging/build.sh rpm, which creates
# the source tarball and passes app_version / app_release.
%{!?app_version: %global app_version 0.0.0}
%{!?app_release: %global app_release 1}

Name:           lssm-gui
Version:        %{app_version}
Release:        %{app_release}%{?dist}
Summary:        Desktop app to manage systemd services and user scripts
License:        MIT
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

# Present on Fedora; on other build hosts build.sh passes --nodeps.
BuildRequires:  python3-devel
BuildRequires:  desktop-file-utils

Requires:       python3 >= 3.10
Requires:       systemd
Requires:       procps-ng
# Either GUI toolkit is enough; GTK 4 comes first so it is the default pick.
Requires:       ((python3-gobject and gtk4) or python3-pyqt6 or python3-pyside6)
# Interactive script runs in the GTK frontend.
Recommends:     (vte291-gtk4 if gtk4)
# pkexec for service actions, sudo for "Run as Admin".
Recommends:     polkit
Recommends:     sudo

%description
A desktop app (GTK 4 or Qt 6) for monitoring, managing and inspecting systemd
services, and for registering and running your own shell scripts.  It is a
graphical port of lssm-tui and shares its config files and audit log format.

%prep
%autosetup -n %{name}-%{version}

%build
# Nothing to build: pure Python.

%install
./packaging/install.sh %{buildroot}
%if %{defined py_byte_compile}
%py_byte_compile %{python3} %{buildroot}%{_datadir}/lssm-py
%endif

%check
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.lssm.ServiceManager.desktop
fi
python3 -m unittest discover -s tests -t . -q

%files
%license LICENSE
%doc README.md
%{_bindir}/lssm-gui
%{_datadir}/lssm-py/
%{_datadir}/applications/io.github.lssm.ServiceManager.desktop

%changelog
* Thu Dec 10 2026 lssm-gui packager - %{app_version}-%{app_release}
- Package built from the lssm-py source tree
