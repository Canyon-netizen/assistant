#!/bin/bash
# Multi-architecture build script for Assistant
# Usage: ./multi_arch.sh [x86_64|aarch64|arm64]

set -euo pipefail

# Configuration
VERSION="${VERSION:-1.0.0}"
ARCH="${ARCH:-$(uname -m)}"

# Map uname -m to our architecture names
case "$(uname -m)" in
    x86_64)
        ARCH="x86_64"
        ;;
    aarch64|arm64)
        ARCH="aarch64"
        ;;
    *)
        ARCH="${ARCH:-x86_64}"
        ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUTPUT_DIR="${SCRIPT_DIR}/dist/linux-${ARCH}"
DIST_DIR="${SCRIPT_DIR}/dist"

echo "=== Building Assistant v${VERSION} for ${ARCH} ==="

# Create output directory
mkdir -p "${OUTPUT_DIR}"

# Track build status
BUILD_SUCCESS=()

# Step 1: Build AppImage
echo "=== Step 1: Building AppImage ==="
if [ -f "${SCRIPT_DIR}/build_appimage.sh" ]; then
    if env VERSION="${VERSION}" ARCH="${ARCH}" bash "${SCRIPT_DIR}/build_appimage.sh" 2>&1; then
        # Find and move AppImage
        APPIMAGE=$(find "${DIST_DIR}" -maxdepth 1 -name "assistant-*-${ARCH}.AppImage" -type f 2>/dev/null | head -1)
        if [ -n "${APPIMAGE}" ] && [ -f "${APPIMAGE}" ]; then
            mv "${APPIMAGE}" "${OUTPUT_DIR}/"
            echo "Moved AppImage to ${OUTPUT_DIR}/"
            BUILD_SUCCESS+=("appimage")
        else
            # Check for tarball fallback
            TARBALL=$(find "${DIST_DIR}" -maxdepth 1 -name "assistant-*-${ARCH}.tar.gz" -type f 2>/dev/null | head -1)
            if [ -n "${TARBALL}" ] && [ -f "${TARBALL}" ]; then
                mv "${TARBALL}" "${OUTPUT_DIR}/"
                echo "Moved tarball to ${OUTPUT_DIR}/"
                BUILD_SUCCESS+=("appimage")
            else
                echo "WARNING: AppImage build completed but no artifact found"
            fi
        fi
    else
        echo "WARNING: AppImage build failed, continuing with other formats"
    fi
else
    echo "WARNING: build_appimage.sh not found, skipping AppImage"
fi

# Step 2: Build .deb package
echo "=== Step 2: Building .deb package ==="
if [ -d "${SCRIPT_DIR}/debian" ]; then
    if command -v dpkg-deb >/dev/null 2>&1; then
        DEB_DIR="${DIST_DIR}/assistant-${VERSION}-${ARCH}"
        mkdir -p "${DEB_DIR}/DEBIAN"

        # Copy control files
        if [ -f "${SCRIPT_DIR}/debian/control" ]; then
            sed "s/\${VERSION}/${VERSION}/g" "${SCRIPT_DIR}/debian/control" > "${DEB_DIR}/DEBIAN/control"
        fi

        # Copy postinst and prerm
        if [ -f "${SCRIPT_DIR}/debian/postinst" ]; then
            cp "${SCRIPT_DIR}/debian/postinst" "${DEB_DIR}/DEBIAN/postinst"
            chmod 755 "${DEB_DIR}/DEBIAN/postinst"
        fi
        if [ -f "${SCRIPT_DIR}/debian/prerm" ]; then
            cp "${SCRIPT_DIR}/debian/prerm" "${DEB_DIR}/DEBIAN/prerm"
            chmod 755 "${DEB_DIR}/DEBIAN/prerm"
        fi

        # Copy application files
        mkdir -p "${DEB_DIR}/usr/bin"
        mkdir -p "${DEB_DIR}/usr/share/applications"
        mkdir -p "${DEB_DIR}/usr/share/icons/hicolor/256x256/apps"

        if [ -d "${DIST_DIR}/assistant" ]; then
            cp -r "${DIST_DIR}/assistant"/* "${DEB_DIR}/usr/share/assistant/" 2>/dev/null || true
        fi

        # Copy desktop file
        if [ -f "${SCRIPT_DIR}/xdg/assistant.desktop" ]; then
            cp "${SCRIPT_DIR}/xdg/assistant.desktop" "${DEB_DIR}/usr/share/applications/"
        fi

        # Build the package
        if dpkg-deb --build --root-owner-group "${DEB_DIR}" "${OUTPUT_DIR}/assistant_${VERSION}_${ARCH}.deb" 2>&1; then
            echo "Built .deb package"
            BUILD_SUCCESS+=("deb")
        else
            echo "WARNING: .deb build failed"
        fi
    else
        echo "WARNING: dpkg-deb not available, skipping .deb"
    fi
else
    echo "WARNING: debian directory not found, skipping .deb"
fi

# Step 3: Build .rpm package
echo "=== Step 3: Building .rpm package ==="
if command -v rpmbuild >/dev/null 2>&1; then
    RPM_BUILD_DIR="${DIST_DIR}/rpmbuild"
    mkdir -p "${RPM_BUILD_DIR}/"{BUILD,RPMS,SOURCES,SPECS,SRPMS}

    # Create SPEC file
    cat > "${RPM_BUILD_DIR}/SPECS/assistant.spec" << SPEC_EOF
Name:           assistant
Version:        ${VERSION}
Release:        1%{?dist}
Summary:        Local AI assistant for researchers
License:        MIT
URL:            https://github.com/assistant/assistant
BuildArch:      ${ARCH}

%description
A privacy-first, local AI assistant desktop application for researchers.
Features include paper search, citation management, PDF parsing, and
integration with local LLM models.

%prep
# No-op for binary distribution

%build
# No-op for binary distribution

%install
mkdir -p %{buildroot}/usr/bin
mkdir -p %{buildroot}/usr/share/applications
mkdir -p %{buildroot}/usr/share/icons/hicolor/256x256/apps
mkdir -p %{buildroot}/etc/assistant

# Copy application
%if 0%{?rhel} || 0%{?fedora}
cp -r %{_builddir}/assistant/* %{buildroot}/usr/share/assistant/ 2>/dev/null || true
%endif

# Copy desktop file
cp packaging/linux/xdg/assistant.desktop %{buildroot}/usr/share/applications/

%files
%defattr(-,root,root,-)
/usr/share/assistant/
/usr/share/applications/assistant.desktop
%config(noreplace) /etc/assistant/

%post
# Update desktop database
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications 2>/dev/null || true
fi

# Update icon cache
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor 2>/dev/null || true
fi

%preun
# Stop service on removal
if [ \$1 -eq 0 ]; then
    systemctl --user stop assistant.service 2>/dev/null || true
fi

%postun
if [ \$1 -ge 1 ]; then
    systemctl --user daemon-reload 2>/dev/null || true
fi
SPEC_EOF

    # Try to build RPM
    if rpmbuild --target "${ARCH}" --define "_topdir ${RPM_BUILD_DIR}" -bb "${RPM_BUILD_DIR}/SPECS/assistant.spec" 2>&1; then
        # Find and move RPM
        RPM_FILE=$(find "${RPM_BUILD_DIR}/RPMS" -name "assistant-*.rpm" -type f 2>/dev/null | head -1)
        if [ -n "${RPM_FILE}" ] && [ -f "${RPM_FILE}" ]; then
            mv "${RPM_FILE}" "${OUTPUT_DIR}/"
            echo "Built .rpm package"
            BUILD_SUCCESS+=("rpm")
        fi
    else
        echo "WARNING: .rpm build failed"
    fi
else
    echo "WARNING: rpmbuild not available, skipping .rpm"
fi

# Step 4: Generate checksums
echo "=== Step 4: Generating checksums ==="
if [ -d "${OUTPUT_DIR}" ] && [ "$(ls -A "${OUTPUT_DIR}" 2>/dev/null)" ]; then
    cd "${OUTPUT_DIR}"
    sha256sum * > "SHA256SUMS"
    echo "Generated SHA256SUMS"
else
    echo "WARNING: No artifacts to checksum"
fi

# Step 5: List output
echo "=== Build Complete ==="
echo "Output directory: ${OUTPUT_DIR}"
echo "Artifacts:"
if [ -d "${OUTPUT_DIR}" ]; then
    ls -la "${OUTPUT_DIR}"
else
    echo "  (empty)"
fi

echo ""
echo "Build summary:"
if [ ${#BUILD_SUCCESS[@]} -gt 0 ]; then
    echo "  Successful: ${BUILD_SUCCESS[*]}"
else
    echo "  No packages built successfully"
fi

echo "=== Done ==="
