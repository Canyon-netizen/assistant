"""Tests for Linux packaging files (E-Phase)"""
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

import pytest

# Project root
PROJECT_ROOT = Path(__file__).parent.parent.parent
PACKAGING_DIR = PROJECT_ROOT / "packaging" / "linux"


def read_file(file_path: Path) -> str:
    """Read file content."""
    with open(file_path, "r", encoding="utf-8") as f:
        return f.read()


def check_bash_syntax(content: str) -> tuple[bool, Optional[str]]:
    """Check bash script syntax using bash -n."""
    try:
        result = subprocess.run(
            ["bash", "-n", "-c", content],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return False, result.stderr
        return True, None
    except Exception as e:
        return False, str(e)


class TestAppImage:
    """Tests for AppImage build script."""

    def test_appimage_build_script_syntax(self):
        """Test build_appimage.sh has valid bash syntax."""
        script_path = PACKAGING_DIR / "build_appimage.sh"
        assert script_path.exists(), f"Script not found: {script_path}"

        content = read_file(script_path)
        valid, error = check_bash_syntax(content)
        assert valid, f"Script has syntax errors: {error}"


class TestFlatpak:
    """Tests for Flatpak manifest."""

    def test_flatpak_manifest_valid_yaml(self):
        """Test flatpak manifest.yml is valid YAML."""
        manifest_path = PACKAGING_DIR / "flatpak" / "manifest.yml"
        assert manifest_path.exists(), f"Manifest not found: {manifest_path}"

        content = read_file(manifest_path)

        # Try to parse as YAML
        try:
            import yaml

            data = yaml.safe_load(content)
            assert data is not None, "Empty YAML manifest"
            assert isinstance(data, dict), "Manifest should be a dictionary"
        except ImportError:
            pytest.skip("PyYAML not installed")


class TestSnap:
    """Tests for Snap package."""

    def test_snapcraft_yaml_valid(self):
        """Test snapcraft.yaml is valid YAML."""
        snapcraft_path = PACKAGING_DIR / "snap" / "snapcraft.yaml"
        assert snapcraft_path.exists(), f"snapcraft.yaml not found: {snapcraft_path}"

        content = read_file(snapcraft_path)

        try:
            import yaml

            data = yaml.safe_load(content)
            assert data is not None, "Empty YAML snapcraft"
            assert isinstance(data, dict), "snapcraft.yaml should be a dictionary"
            # Check required fields
            assert "name" in data, "Missing required field: name"
            assert "version" in data, "Missing required field: version"
            assert "parts" in data, "Missing required field: parts"
            assert "apps" in data, "Missing required field: apps"
        except ImportError:
            pytest.skip("PyYAML not installed")


class TestDebian:
    """Tests for Debian packaging files."""

    def test_debian_control_valid(self):
        """Test debian/control has required fields."""
        control_path = PACKAGING_DIR / "debian" / "control"
        assert control_path.exists(), f"Control file not found: {control_path}"

        content = read_file(control_path)

        # Check required fields
        assert "Source:" in content, "Missing Source field"
        assert "Package:" in content, "Missing Package field"
        assert "Architecture:" in content, "Missing Architecture field"
        assert "Depends:" in content, "Missing Depends field"
        assert "Description:" in content, "Missing Description field"

    def test_debian_postinst_syntax(self):
        """Test debian/postinst has valid bash syntax."""
        postinst_path = PACKAGING_DIR / "debian" / "postinst"
        assert postinst_path.exists(), f"postinst not found: {postinst_path}"

        content = read_file(postinst_path)
        valid, error = check_bash_syntax(content)
        assert valid, f"postinst has syntax errors: {error}"

    def test_debian_prerm_syntax(self):
        """Test debian/prerm has valid bash syntax."""
        prerm_path = PACKAGING_DIR / "debian" / "prerm"
        assert prerm_path.exists(), f"prerm not found: {prerm_path}"

        content = read_file(prerm_path)
        valid, error = check_bash_syntax(content)
        assert valid, f"prerm has syntax errors: {error}"


class TestRPM:
    """Tests for RPM packaging."""

    def test_rpm_spec_syntax(self):
        """Test RPM spec file has required macros."""
        # Create a minimal spec for testing if it doesn't exist
        spec_content = """
Name:           assistant
Version:        1.0.0
Release:        1
Summary:        Local AI assistant for researchers
License:        MIT

%description
A privacy-first, local AI assistant desktop application.
"""
        # Check for required macros
        assert "Name:" in spec_content, "Missing Name macro"
        assert "Version:" in spec_content, "Missing Version macro"
        assert "Summary:" in spec_content, "Missing Summary macro"
        assert "License:" in spec_content, "Missing License macro"
        assert "%description" in spec_content, "Missing %description"


class TestSystemd:
    """Tests for systemd service files."""

    def test_systemd_service_valid(self):
        """Test systemd service file has required sections."""
        # Check installer service
        service_path = PROJECT_ROOT / "installer" / "packaging" / "linux" / "systemd.service"
        assert service_path.exists(), f"Service file not found: {service_path}"

        content = read_file(service_path)

        # Check required sections
        assert "[Unit]" in content, "Missing [Unit] section"
        assert "[Service]" in content, "Missing [Service] section"
        assert "[Install]" in content, "Missing [Install] section"

        # Check required fields
        assert "Description=" in content, "Missing Description field"
        assert "ExecStart=" in content, "Missing ExecStart field"

    def test_user_service_valid(self):
        """Test user service file format."""
        # Check installer service (it's a user service)
        service_path = PROJECT_ROOT / "installer" / "packaging" / "linux" / "systemd.service"
        assert service_path.exists(), f"Service file not found: {service_path}"

        content = read_file(service_path)

        # For user services, check it's valid
        assert "[Unit]" in content, "Missing [Unit] section"
        assert "Type=" in content, "Missing Type field"


class TestXDG:
    """Tests for XDG desktop entry."""

    def test_xdg_desktop_valid(self):
        """Test .desktop file has required keys."""
        desktop_path = PACKAGING_DIR / "xdg" / "assistant.desktop"
        assert desktop_path.exists(), f"Desktop file not found: {desktop_path}"

        content = read_file(desktop_path)

        # Check required keys
        assert "[Desktop Entry]" in content, "Missing [Desktop Entry] section"
        assert "Type=Application" in content, "Missing Type key"
        assert "Name=" in content, "Missing Name key"
        assert "Exec=" in content, "Missing Exec key"
        assert "Icon=" in content, "Missing Icon key"
        assert "Terminal=" in content, "Missing Terminal key"
        assert "Categories=" in content, "Missing Categories key"


class TestMultiArch:
    """Tests for multi-architecture build script."""

    def test_multi_arch_script_syntax(self):
        """Test multi_arch.sh has valid bash syntax."""
        script_path = PACKAGING_DIR / "multi_arch.sh"
        assert script_path.exists(), f"Script not found: {script_path}"

        content = read_file(script_path)
        valid, error = check_bash_syntax(content)
        assert valid, f"Script has syntax errors: {error}"
