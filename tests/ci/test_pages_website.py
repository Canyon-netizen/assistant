"""GitHub Pages 官网静态产物、双语一致性与部署工作流契约测试。"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parents[2]
WEBSITE = ROOT / "website"
PAGES_WF = ROOT / ".github" / "workflows" / "pages.yml"


def test_pages_workflow_builds_website_and_preserves_d8_contract():
    doc = yaml.safe_load(PAGES_WF.read_text(encoding="utf-8"))
    assert isinstance(doc, dict) and "deploy" in doc["jobs"]

    on_block = doc.get(True, doc.get("on", {}))
    assert "workflow_dispatch" in on_block
    push_cfg = on_block["push"]
    assert push_cfg["branches"] == ["main"]
    assert "website/**" in push_cfg["paths"]
    assert "docs/**" in push_cfg["paths"]

    perms = doc.get("permissions") or {}
    assert perms.get("pages") == "write"
    assert perms.get("id-token") == "write"

    steps = doc["jobs"]["deploy"]["steps"]
    runs = "\n".join(str(step.get("run", "")) for step in steps)
    assert "website/." in runs
    assert ".nojekyll" in runs
    assert "test -f _site/index.html" in runs
    assert not re.search(r"\$\{\{\s*github\.event\.", runs)


def test_website_required_files_and_local_asset_links():
    required = [
        WEBSITE / "index.html",
        WEBSITE / "styles.css",
        WEBSITE / "app.js",
        WEBSITE / "i18n.js",
        WEBSITE / "404.html",
        WEBSITE / "assets" / "icon.svg",
        WEBSITE / "assets" / "og-card.svg",
    ]
    for path in required:
        assert path.is_file(), f"缺少官网文件: {path.relative_to(ROOT)}"

    html = (WEBSITE / "index.html").read_text(encoding="utf-8")
    assert 'data-theme="light"' in html
    assert "nexus_site_theme" in html
    assert "nexus_site_lang" in html

    # 验证所有相对路径引用（./...）都能落到 website/ 下的真实文件，兼容 GitHub Pages 子路径部署
    rel_refs = re.findall(r'(?:href|src)="(\./[^"#?]+)"', html)
    assert rel_refs, "index.html 应使用相对路径引用静态资源以兼容 GitHub Pages 子路径"
    for ref in rel_refs:
        target = (WEBSITE / ref[2:]).resolve()
        assert target.is_file(), f"相对资源引用悬空: {ref}"

    css = (WEBSITE / "styles.css").read_text(encoding="utf-8")
    arch_badge_block = re.search(r"\.arch-badge\s*\{([^}]*)\}", css)
    assert arch_badge_block and "white-space: nowrap" in arch_badge_block.group(1), (
        ".arch-badge 必须设置 white-space: nowrap 防止层级标签折成两行"
    )
    assert "grid-template-columns: 76px" not in css, (
        ".arch-layer 第一列宽度不得回归过窄的 76px"
    )


def test_website_i18n_parity_and_helpers_via_node():
    from tests.nodeenv import find_node

    node = find_node()
    if not node:
        pytest.skip("本机未安装 node，跳过 JS 契约校验")

    script = r"""
import assert from 'node:assert/strict';
import { I18N, REPO_CONFIG } from './website/i18n.js';
import { detectOS, formatBytes, parseReleaseAssets, resolveKey } from './website/app.js';

function collectKeys(obj, prefix = '') {
  const keys = [];
  for (const [k, v] of Object.entries(obj)) {
    const next = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      keys.push(...collectKeys(v, next));
    } else {
      keys.push(next);
    }
  }
  return keys.sort();
}

const zhKeys = collectKeys(I18N.zh);
const enKeys = collectKeys(I18N.en);
assert.deepEqual(zhKeys, enKeys, 'zh 与 en 的 i18n 键集合必须完全一致');
assert.equal(I18N.zh.pipeline.stages.length, 7);
assert.equal(I18N.en.pipeline.stages.length, 7);
assert.equal(I18N.zh.hero.previewTabs.length, I18N.en.hero.previewTabs.length);
assert.equal(I18N.zh.capabilities.domains.length, I18N.en.capabilities.domains.length);

assert.equal(detectOS('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)', 'MacIntel'), 'macos');
assert.equal(detectOS('Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'Win32'), 'windows');
assert.equal(detectOS('Mozilla/5.0 (X11; Linux x86_64)', 'Linux x86_64'), 'linux');
assert.equal(formatBytes(189062412), '180 MB');
assert.equal(resolveKey(I18N.zh, 'nav.download'), '下载安装');

const parsed = parseReleaseAssets({
  tag_name: 'v1.2.0',
  published_at: '2026-12-05T10:00:00Z',
  html_url: 'https://github.com/Canyon-netizen/assistant/releases/tag/v1.2.0',
  assets: [
    { name: 'ResearchAssistant-1.2.0.dmg', size: 200000000, browser_download_url: 'https://example.test/app.dmg' },
    { name: 'ResearchAssistant-1.2.0-windows-x64.msi', size: 175000000, browser_download_url: 'https://example.test/app.msi' },
    { name: 'assistant-1.2.0-x86_64.tar.gz', size: 500000000, browser_download_url: 'https://example.test/app.tar.gz' },
  ],
}, REPO_CONFIG.fallbackRelease);

assert.equal(parsed.tag, 'v1.2.0');
assert.equal(parsed.publishedAt, '2026-12-05');
assert.equal(parsed.isLive, true);
assert.equal(parsed.assets.macos.url, 'https://example.test/app.dmg');
assert.equal(parsed.assets.windowsMsi.url, 'https://example.test/app.msi');
assert.equal(parsed.assets.linux.url, 'https://example.test/app.tar.gz');

const native = parseReleaseAssets({
  tag_name: 'v2.2.0',
  html_url: 'https://example.test/release',
  assets: [
    { name: 'AssistantSetup.exe', size: 1, browser_download_url: 'https://example.test/legacy.exe' },
    { name: 'Nexus-2.2.0-windows-x64.exe', size: 1, browser_download_url: 'https://example.test/native.exe' },
    { name: 'Nexus-2.2.0-macos-app.tar.gz', size: 1, browser_download_url: 'https://example.test/macos.tar.gz' },
  ],
});
assert.equal(native.assets.windowsPrimary.url, 'https://example.test/native.exe');
assert.equal(native.assets.windowsPortable.name, '');
assert.equal(native.assets.linux.url, 'https://example.test/release');

console.log(JSON.stringify({ ok: true, keyCount: zhKeys.length }));
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node 契约校验失败:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["ok"] is True and payload["keyCount"] > 50
