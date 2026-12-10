"""以 macOS plist 为版本源，同步各平台的发行版本。"""
from __future__ import annotations

import argparse
import plistlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")


def _parts(version):
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        raise ValueError(f"无效版本号: {version}")
    return tuple(map(int, version.split('.')))


def compute_build_number(version: str, prev_build: str | None = None) -> str:
    major, minor, patch = _parts(version)
    expanded = major * 10000 + minor * 100 + patch
    candidate = major * 100 + minor * 10 + patch if minor < 10 and patch < 10 else expanded
    if prev_build and re.fullmatch(r'[0-9]+', prev_build) and int(prev_build) > 0 and candidate <= int(prev_build):
        candidate = max(int(prev_build) + 1, expanded)
    return str(candidate)


def read_current_version(root: Path = ROOT) -> tuple[str, str]:
    data = plistlib.loads((root / 'packaging/macos/Info.plist').read_bytes())
    version, build = data['CFBundleShortVersionString'], data['CFBundleVersion']
    _parts(version)
    if not isinstance(build, str) or not re.fullmatch(r'[0-9]+', build):
        raise ValueError('build 必须是纯数字')
    return version, build


def _patterns(version, build):
    return {
        'packaging/macos/Info.plist': [
            (r'(<key>CFBundleShortVersionString</key>\s*<string>)([^<]*)(</string>)', version),
            (r'(<key>CFBundleVersion</key>\s*<string>)([^<]*)(</string>)', build)],
        'app/backend/update.py': [(r'(^    return ")([^"\n]*)(", "[^"\n]*"\s*$)', version),
                                  (r'(^    return "[^"\n]*", ")([^"\n]*)("\s*$)', build)],
        'packaging/windows/pyinstaller.spec': [(r'(^APP_VERSION = ")([^"\n]*)(")', version)],
        'packaging/windows/app.iss': [(r'(^#define MyAppVersion ")([^"\n]*)(")', version)],
        'packaging/macos/INSTALL.md': [(r'(\| 版本 \| `)([^`]*)(` \|)', version)],
    }


def _render(root, version, build):
    changes, errors = {}, []
    for relative, patterns in _patterns(version, build).items():
        path = root / relative
        if relative.endswith('INSTALL.md') and not path.exists():
            continue
        original = path.read_text(encoding='utf-8')
        text = original
        for pattern, expected in patterns:
            matches = list(re.finditer(pattern, text, re.MULTILINE))
            if len(matches) != 1:
                raise ValueError(f'{relative}: 版本字段匹配数 {len(matches)}，预期 1')
            if matches[0][2] != expected:
                errors.append(f'{relative}: {matches[0][2]} != {expected}')
            text = re.sub(pattern, lambda m: m[1] + expected + m[3], text, flags=re.MULTILINE)
        changes[relative] = text
    return changes, errors


def check_version_consistency(root: Path = ROOT) -> list[str]:
    try:
        return _render(root, *read_current_version(root))[1]
    except (OSError, ValueError, KeyError) as exc:
        return [str(exc)]


def bump_version(new_version: str, *, build: str | None = None, root: Path = ROOT, dry_run: bool = False) -> dict:
    _parts(new_version)
    _, previous = read_current_version(root)
    if build is None:
        build = compute_build_number(new_version, previous)
    if not re.fullmatch(r'[0-9]+', build):
        raise ValueError('build 必须是纯数字')
    changes, _ = _render(root, new_version, build)
    if not dry_run:
        for relative, text in changes.items():
            (root / relative).write_text(text, encoding='utf-8')
    return dict(version=new_version, build=build, dry_run=dry_run, files=list(changes))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version', nargs='?')
    parser.add_argument('--build')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        if args.check:
            errors = check_version_consistency()
            if not errors and args.version is not None:
                _parts(args.version)
                version, _ = read_current_version()
                if version != args.version:
                    errors.append(f'Nexus 版本 {version} 与 Release 版本 {args.version} 不一致')
            print('\n'.join(errors) if errors else '版本一致')
            return int(bool(errors))
        if not args.version:
            parser.error('需要版本号或 --check')
        print(bump_version(args.version, build=args.build, dry_run=args.dry_run))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
