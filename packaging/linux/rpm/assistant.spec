%global python3_min_version 3.10

Name:           assistant
Version:        1.0.0
Release:        1%{?dist}
Summary:        Local AI-powered research assistant desktop application
License:        Proprietary
URL:            https://github.com/assistant/assistant
BuildArch:      x86_64 aarch64

Requires:       python3 >= %{python3_min_version}
Requires:       python3-tkinter
Requires:       libX11
Recommends:     ollama

%description
Assistant is a local AI-powered research assistant desktop application
for scientists. It provides paper search, citation management,
PDF parsing, and experiment tracking with privacy-first design.

%prep
%setup -q

%build
# No compilation needed for Python application

%install
%__python3 setup.py install --root=%{buildroot} --prefix=/usr

# Create directories
install -dmode 0755 %{buildroot}%{_bindir}
install -dmode 0755 %{buildroot}%{_libdir}/assistant
install -dmode 0755 %{buildroot}%{_datadir}/applications
install -dmode 0755 %{buildroot}%{_datadir}/icons/hicolor/256x256/apps
install -dmode 0755 %{buildroot}%{_datadir}/icons/hicolor/128x128/apps
install -dmode 0755 %{buildroot}%{_datadir}/icons/hicolor/64x64/apps
install -dmode 0755 %{buildroot}%{_datadir}/icons/hicolor/48x48/apps
install -dmode 0755 %{buildroot}%{_datadir}/icons/hicolor/32x32/apps
install -dmode 0755 %{buildroot}%{_datadir}/icons/hicolor/16x16/apps
install -dmode 0755 %{buildroot}%{_datadir}/pixmaps
install -dmode 0755 %{buildroot}%{_sysconfdir}/assistant
install -dmode 0755 %{buildroot}%{_sharedstate}/assistant
install -dmode 0755 %{buildroot}%{_localstatedir}/log/assistant
install -dmode 0755 %{buildroot}%{_unitdir}
install -dmode 0755 %{buildroot}%{_userunitdir}

# Install application
%{__install} -m 0755 assistant %{buildroot}%{_bindir}/assistant
%{__install} -m 0755 assistant-daemon %{buildroot}%{_bindir}/assistant-daemon
cp -r app/* %{buildroot}%{_libdir}/assistant/
cp -r core/* %{buildroot}%{_libdir}/assistant/
cp -r skills/* %{buildroot}%{_libdir}/assistant/
cp -r memory/* %{buildroot}%{_libdir}/assistant/
cp -r agents/* %{buildroot}%{_libdir}/assistant/
cp -r db/* %{buildroot}%{_libdir}/assistant/
cp -r prompts/* %{buildroot}%{_libdir}/assistant/
cp -r workflows/* %{buildroot}%{_libdir}/assistant/

# Install desktop file
%{__install} -m 0644 packaging/linux/debian/assistant.desktop %{buildroot}%{_datadir}/applications/assistant.desktop

# Install icons
%{__install} -m 0644 packaging/linux/icons/256x256.png %{buildroot}%{_datadir}/icons/hicolor/256x256/apps/assistant.png
%{__install} -m 0644 packaging/linux/icons/128x128.png %{buildroot}%{_datadir}/icons/hicolor/128x128/apps/assistant.png
%{__install} -m 0644 packaging/linux/icons/64x64.png %{buildroot}%{_datadir}/icons/hicolor/64x64/apps/assistant.png
%{__install} -m 0644 packaging/linux/icons/48x48.png %{buildroot}%{_datadir}/icons/hicolor/48x48/apps/assistant.png
%{__install} -m 0644 packaging/linux/icons/32x32.png %{buildroot}%{_datadir}/icons/hicolor/32x32/apps/assistant.png
%{__install} -m 0644 packaging/linux/icons/16x16.png %{buildroot}%{_datadir}/icons/hicolor/16x16/apps/assistant.png
%{__install} -m 0644 packaging/linux/icons/256x256.png %{buildroot}%{_datadir}/pixmaps/assistant.png

# Install systemd service files
%{__install} -m 0644 packaging/linux/systemd/assistant.service %{buildroot}%{_unitdir}/assistant.service
%{__install} -m 0644 packaging/linux/systemd/assistant.user.service %{buildroot}%{_userunitdir}/assistant.service

# Install default config
%{__install} -m 0644 config/default.yaml %{buildroot}%{_sysconfdir}/assistant/config.yaml

%post
# Reload systemd daemon
systemctl daemon-reload

# Enable and start service (system-level)
%systemd_post assistant.service

# Update desktop database
update-desktop-database %{_datadir}/applications || true

# Update icon cache
gtk-update-icon-cache -f -t %{_datadir}/icons/hicolor || true

%preun
%systemd_preun assistant.service

%postun
%systemd_postun_with_restart assistant.service

# Reload systemd after removal
systemctl daemon-reload

%files
%{_bindir}/assistant
%{_bindir}/assistant-daemon
%dir %{_libdir}/assistant
%{_libdir}/assistant/app
%{_libdir}/assistant/core
%{_libdir}/assistant/skills
%{_libdir}/assistant/memory
%{_libdir}/assistant/agents
%{_libdir}/assistant/db
%{_libdir}/assistant/prompts
%{_libdir}/assistant/workflows
%{_datadir}/applications/assistant.desktop
%{_datadir}/icons/hicolor/256x256/apps/assistant.png
%{_datadir}/icons/hicolor/128x128/apps/assistant.png
%{_datadir}/icons/hicolor/64x64/apps/assistant.png
%{_datadir}/icons/hicolor/48x48/apps/assistant.png
%{_datadir}/icons/hicolor/32x32/apps/assistant.png
%{_datadir}/icons/hicolor/16x16/apps/assistant.png
%{_datadir}/pixmaps/assistant.png
%{_unitdir}/assistant.service
%{_userunitdir}/assistant.service
%config(noreplace) %{_sysconfdir}/assistant/config.yaml
%dir %{_sysconfdir}/assistant
%dir %{_sharedstate}/assistant
%dir %{_localstatedir}/log/assistant

%changelog
* Thu Sep 25 2025 Assistant Team <team@assistant.local> - 1.0.0-1
- Initial RPM package release
- System-level and user-level systemd service support
- Desktop integration with icons and .desktop file
