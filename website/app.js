import { I18N, REPO_CONFIG } from "./i18n.js";

/**
 * Resolve a dot-delimited key path from a dictionary object.
 */
export function resolveKey(dict, path) {
  return path.split(".").reduce((acc, part) => (acc && part in acc ? acc[part] : undefined), dict);
}

/**
 * Format bytes into human-readable MB / GB strings.
 */
export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "";
  const mb = bytes / (1024 * 1024);
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
  return `${Math.round(mb)} MB`;
}

/**
 * Detect user OS family from userAgent / platform strings.
 */
export function detectOS(ua = "", platform = "") {
  const combined = `${platform} ${ua}`.toLowerCase();
  if (combined.includes("mac") || combined.includes("darwin")) return "macos";
  if (combined.includes("win")) return "windows";
  if (combined.includes("linux") || combined.includes("x11")) return "linux";
  return "unknown";
}

/**
 * Parse a GitHub Release API payload into normalized installer asset entries.
 */
export function parseReleaseAssets(releasePayload, fallback = REPO_CONFIG.fallbackRelease) {
  if (!releasePayload || !Array.isArray(releasePayload.assets)) {
    return { ...fallback, isLive: false };
  }
  const assets = releasePayload.assets;
  const releaseUrl = releasePayload.html_url || fallback.releaseUrl;
  const empty = { name: "", sizeBytes: 0, url: releaseUrl };
  const pick = (predicate) => {
    const found = assets.find((a) => a && typeof a.name === "string" && predicate(a.name.toLowerCase()));
    if (!found) return empty;
    return {
      name: found.name,
      sizeBytes: Number(found.size) || 0,
      url: found.browser_download_url || releaseUrl,
    };
  };
  const windowsNative = pick((n) => /^nexus-\d+\.\d+\.\d+-windows-x64\.exe$/.test(n));
  const windowsMsi = pick((n) => n.endsWith(".msi"));
  const windowsExe = pick((n) => n.endsWith(".exe"));
  const linuxImage = pick((n) => n.endsWith(".appimage"));

  const tag = typeof releasePayload.tag_name === "string" && releasePayload.tag_name.trim()
    ? releasePayload.tag_name.trim()
    : fallback.tag;
  const publishedAt = typeof releasePayload.published_at === "string"
    ? releasePayload.published_at.slice(0, 10)
    : fallback.publishedAt;

  return {
    tag,
    version: tag.replace(/^v/i, ""),
    publishedAt,
    releaseUrl,
    isLive: true,
    assets: {
      macos: pick((n) => n.endsWith(".dmg")),
      windowsPrimary: [windowsNative, windowsMsi].find((asset) => asset.name) ?? windowsExe,
      windowsMsi,
      windowsExe,
      windowsPortable: pick((n) => n.includes("windows") && n.endsWith(".zip")),
      linux: linuxImage.name ? linuxImage : pick((n) => n.endsWith(".tar.gz") && !n.includes("macos")),
    },
  };
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function initWebsite() {
  if (typeof document === "undefined") return;

  const state = {
    lang: document.documentElement.dataset.lang === "en" ? "en" : "zh",
    theme: document.documentElement.dataset.theme === "dark" ? "dark" : "light",
    os: detectOS(navigator.userAgent || "", navigator.platform || ""),
    previewTabIndex: 0,
    stageIndex: 0,
    skillDomain: "all",
    codeTabIndex: 0,
    release: { ...REPO_CONFIG.fallbackRelease, isLive: false },
  };

  const els = {
    headerVersion: document.getElementById("header-version-pill"),
    langToggle: document.getElementById("lang-toggle"),
    langLabel: document.getElementById("lang-toggle-label"),
    themeToggle: document.getElementById("theme-toggle"),
    themeLabel: document.getElementById("theme-toggle-label"),
    themeSun: document.getElementById("theme-icon-sun"),
    themeMoon: document.getElementById("theme-icon-moon"),
    mobileMenuBtn: document.getElementById("mobile-menu-btn"),
    mobileDrawer: document.getElementById("mobile-drawer"),
    heroPrimaryLink: document.getElementById("hero-primary-download"),
    heroPrimaryLabel: document.getElementById("hero-primary-download-label"),
    heroReleaseMeta: document.getElementById("hero-release-meta"),
    previewTabs: document.getElementById("preview-tabs"),
    previewBody: document.getElementById("preview-body"),
    heroStats: document.getElementById("hero-stats"),
    pipelineRail: document.getElementById("pipeline-rail"),
    pipelinePanel: document.getElementById("pipeline-panel"),
    bentoGrid: document.getElementById("bento-grid"),
    domainFilters: document.getElementById("domain-filters"),
    skillTagsGrid: document.getElementById("skill-tags-grid"),
    archStack: document.getElementById("arch-stack"),
    compareTable: document.getElementById("compare-table"),
    releaseSyncStatus: document.getElementById("release-sync-status"),
    allReleasesLink: document.getElementById("all-releases-link"),
    sizeMac: document.getElementById("size-macos"),
    sizeWin: document.getElementById("size-windows"),
    sizeLinux: document.getElementById("size-linux"),
    dlMac: document.getElementById("dl-macos"),
    dlWin: document.getElementById("dl-windows"),
    dlWinMsi: document.getElementById("dl-windows-msi"),
    dlWinZip: document.getElementById("dl-windows-zip"),
    dlLinux: document.getElementById("dl-linux"),
    codeTabs: document.getElementById("code-tabs"),
    quickstartCode: document.getElementById("quickstart-code"),
    releaseList: document.getElementById("release-list"),
    pyramidLevels: document.getElementById("pyramid-levels"),
  };

  function dict() {
    return I18N[state.lang] || I18N.zh;
  }

  function applyTheme(nextTheme, persist = true) {
    state.theme = nextTheme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = state.theme;
    if (persist) {
      try {
        localStorage.setItem("nexus_site_theme", state.theme);
      } catch (_err) {}
    }
    const t = dict();
    if (els.themeSun && els.themeMoon) {
      els.themeSun.toggleAttribute("hidden", state.theme !== "dark");
      els.themeMoon.toggleAttribute("hidden", state.theme === "dark");
    }
    if (els.themeLabel) {
      els.themeLabel.textContent = state.theme === "dark" ? t.nav.themeLight : t.nav.themeDark;
    }
    if (els.themeToggle) {
      els.themeToggle.setAttribute("aria-label", t.nav.themeToggleAria);
    }
  }

  function applyStaticCopy() {
    const t = dict();
    document.documentElement.lang = state.lang === "en" ? "en" : "zh-CN";
    document.documentElement.dataset.lang = state.lang;
    document.title = t.meta.title;
    const metaDesc = document.querySelector('meta[name="description"]');
    if (metaDesc) metaDesc.setAttribute("content", t.meta.description);

    document.querySelectorAll("[data-i18n]").forEach((node) => {
      const value = resolveKey(t, node.dataset.i18n);
      if (typeof value === "string") {
        node.textContent = value;
      }
    });

    if (els.langLabel) {
      els.langLabel.textContent = state.lang === "zh" ? "EN" : "中文";
    }
    if (els.langToggle) {
      els.langToggle.setAttribute("aria-label", t.nav.langToggleAria);
    }
    if (els.mobileMenuBtn) {
      els.mobileMenuBtn.setAttribute("aria-label", t.nav.menuAria);
    }
    applyTheme(state.theme, false);
  }

  function renderHeroPreview() {
    const t = dict();
    const tabs = t.hero.previewTabs;
    const current = tabs[state.previewTabIndex] || tabs[0];

    if (els.previewTabs) {
      els.previewTabs.innerHTML = tabs
        .map(
          (tab, idx) => `
          <button type="button" class="preview-tab ${idx === state.previewTabIndex ? "is-active" : ""}"
            role="tab" aria-selected="${idx === state.previewTabIndex}" data-preview-idx="${idx}">
            <span>${escapeHtml(tab.label)}</span>
            <span class="preview-tab-badge mono">${escapeHtml(tab.badge)}</span>
          </button>`
        )
        .join("");
    }

    if (els.previewBody) {
      const sidebarHtml = `
        <aside class="preview-sidebar">
          <div class="preview-sidebar-title">${escapeHtml(current.sidebarTitle)}</div>
          ${current.sidebarItems
            .map(
              (item) => `
              <div class="preview-nav-item ${item.active ? "is-active" : ""}">
                <strong>${escapeHtml(item.title)}</strong>
                <span>${escapeHtml(item.meta)}</span>
              </div>`
            )
            .join("")}
        </aside>`;

      let detailHtml = "";
      if (current.checks) {
        detailHtml = `
          <div class="preview-checks">
            ${current.checks
              .map(
                (chk) => `
                <div class="check-row">
                  <span class="check-badge ${escapeHtml(chk.status)}">${escapeHtml(chk.badge)}</span>
                  <div class="check-content">
                    <strong>${escapeHtml(chk.source)}</strong>
                    <p>${escapeHtml(chk.detail)}</p>
                  </div>
                </div>`
              )
              .join("")}
          </div>`;
      } else if (current.metrics) {
        detailHtml = `
          <div class="table-scroll">
            <table class="preview-metrics-table">
              <thead>
                <tr>
                  <th>Configuration</th>
                  <th>Score</th>
                  <th>Latency</th>
                  <th>Delta</th>
                </tr>
              </thead>
              <tbody>
                ${current.metrics
                  .map(
                    (row) => `
                    <tr>
                      <td><strong>${escapeHtml(row.name)}</strong></td>
                      <td class="mono">${escapeHtml(row.score)}</td>
                      <td class="mono">${escapeHtml(row.latency)}</td>
                      <td><span class="${row.tone === "good" ? "delta-good" : "delta-neutral"}">${escapeHtml(row.delta)}</span></td>
                    </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;
      } else if (current.pools) {
        detailHtml = `
          <div class="pool-list">
            ${current.pools
              .map(
                (pool) => `
                <div class="pool-row">
                  <div class="pool-row-top">
                    <strong>${escapeHtml(pool.name)}</strong>
                    <span class="pool-row-meta">
                      <span>${escapeHtml(pool.meta)}</span>
                      <span class="check-badge verified">${escapeHtml(pool.state)}</span>
                    </span>
                  </div>
                  <div class="pool-bar" aria-hidden="true">
                    <div class="pool-bar-fill" style="width:${Number(pool.pct) || 0}%"></div>
                  </div>
                </div>`
              )
              .join("")}
          </div>`;
      }

      els.previewBody.innerHTML = `
        ${sidebarHtml}
        <div class="preview-main">
          <div class="preview-main-head">
            <h3>${escapeHtml(current.panelHeader)}</h3>
            <span class="pill-tag mono">${escapeHtml(current.panelTag)}</span>
          </div>
          <div class="preview-excerpt">
            <div class="preview-excerpt-label mono">${escapeHtml(current.excerptLabel)}</div>
            <p>${escapeHtml(current.excerptText)}</p>
          </div>
          ${detailHtml}
        </div>`;
    }
  }

  function renderStats() {
    const t = dict();
    if (!els.heroStats) return;
    els.heroStats.innerHTML = t.hero.stats
      .map(
        (stat) => `
        <div class="stat-card">
          <div class="stat-value">${escapeHtml(stat.value)}</div>
          <div class="stat-label">${escapeHtml(stat.label)}</div>
          <div class="stat-sub">${escapeHtml(stat.sub)}</div>
        </div>`
      )
      .join("");
  }

  function renderPipeline() {
    const t = dict();
    const stages = t.pipeline.stages;
    const current = stages[state.stageIndex] || stages[0];

    if (els.pipelineRail) {
      els.pipelineRail.innerHTML = stages
        .map(
          (st, idx) => `
          <button type="button" class="stage-pill ${idx === state.stageIndex ? "is-active" : ""}"
            role="tab" aria-selected="${idx === state.stageIndex}" data-stage-idx="${idx}">
            <span class="stage-step mono">${escapeHtml(st.step)}</span>
            <span class="stage-short">${escapeHtml(st.short)}</span>
          </button>`
        )
        .join("");
    }

    if (els.pipelinePanel) {
      els.pipelinePanel.innerHTML = `
        <div>
          <div class="stage-panel-head">
            <span class="stage-number mono">${escapeHtml(current.step)}</span>
            <h3>${escapeHtml(current.title)}</h3>
          </div>
          <p class="stage-summary">${escapeHtml(current.summary)}</p>
          <ul class="stage-highlights">
            ${current.highlights.map((h) => `<li>${escapeHtml(h)}</li>`).join("")}
          </ul>
        </div>
        <div class="stage-side">
          <div class="stage-box">
            <div class="stage-box-label">${escapeHtml(t.pipeline.skillsLabel)}</div>
            <div class="chip-wrap">
              ${current.skills.map((s) => `<span class="chip mono">${escapeHtml(s)}</span>`).join("")}
            </div>
          </div>
          <div class="stage-box">
            <div class="stage-box-label">${escapeHtml(t.pipeline.commandLabel)}</div>
            <pre class="stage-cmd"><code>${escapeHtml(current.command)}</code></pre>
          </div>
        </div>`;
    }
  }

  function renderCapabilities() {
    const t = dict();
    if (els.bentoGrid) {
      els.bentoGrid.innerHTML = t.capabilities.bento
        .map(
          (card) => `
          <article class="bento-card">
            <div class="bento-tag mono">${escapeHtml(card.tag)}</div>
            <h3>${escapeHtml(card.title)}</h3>
            <p>${escapeHtml(card.desc)}</p>
            <div class="bento-pills">
              ${card.pills.map((p) => `<span class="bento-pill">${escapeHtml(p)}</span>`).join("")}
            </div>
          </article>`
        )
        .join("");
    }

    renderSkillsExplorer();
  }

  function renderSkillsExplorer() {
    const t = dict();
    const domains = t.capabilities.domains;

    if (els.domainFilters) {
      els.domainFilters.innerHTML = [
        `<button type="button" class="domain-btn ${state.skillDomain === "all" ? "is-active" : ""}" role="tab" aria-selected="${state.skillDomain === "all"}" data-domain="all">${escapeHtml(t.capabilities.allDomainsLabel)}</button>`,
        ...domains.map(
          (d) =>
            `<button type="button" class="domain-btn ${state.skillDomain === d.id ? "is-active" : ""}" role="tab" aria-selected="${state.skillDomain === d.id}" data-domain="${escapeHtml(d.id)}">${escapeHtml(d.label)}</button>`
        ),
      ].join("");
    }

    if (els.skillTagsGrid) {
      const items =
        state.skillDomain === "all"
          ? domains.flatMap((d) => d.items.slice(0, 4))
          : (domains.find((d) => d.id === state.skillDomain) || domains[0]).items;

      els.skillTagsGrid.innerHTML = items
        .map((skill) => `<span class="skill-tag mono">${escapeHtml(skill)}</span>`)
        .join("");
    }
  }

  function renderArchitecture() {
    const t = dict();
    const d = t.architecture.diagramLabels;
    const layers = [
      { code: "L1 · UI", title: d.layer1Title, sub: d.layer1Sub },
      { code: "L2 · CORE", title: d.layer2Title, sub: d.layer2Sub },
      { code: "L3 · EXEC", title: d.layer3Title, sub: d.layer3Sub },
      { code: "L4 · DATA", title: d.layer4Title, sub: d.layer4Sub },
    ];

    if (els.archStack) {
      els.archStack.innerHTML = layers
        .map(
          (layer) => `
          <div class="arch-layer">
            <div class="arch-badge mono">${escapeHtml(layer.code)}</div>
            <strong>${escapeHtml(layer.title)}</strong>
            <span>${escapeHtml(layer.sub)}</span>
          </div>`
        )
        .join("");
    }

    if (els.compareTable) {
      els.compareTable.innerHTML = `
        <thead>
          <tr>${t.architecture.compareHeaders.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr>
        </thead>
        <tbody>
          ${t.architecture.compareRows
            .map(
              (row) => `
              <tr class="${row.highlight ? "is-highlight" : ""}">
                <td>${escapeHtml(row.name)}</td>
                <td>${escapeHtml(row.mode)}</td>
                <td>${escapeHtml(row.depth)}</td>
                <td>${escapeHtml(row.diff)}</td>
              </tr>`
            )
            .join("")}
        </tbody>`;
    }
  }

  function renderDownloads() {
    const t = dict();
    const rel = state.release;

    if (els.headerVersion) els.headerVersion.textContent = rel.tag;
    if (els.heroReleaseMeta) els.heroReleaseMeta.textContent = rel.publishedAt
      ? `${t.hero.releaseMetaPrefix} ${rel.tag} · ${rel.publishedAt}`
      : t.download.releaseFallbackPrefix;

    if (els.releaseSyncStatus) {
      els.releaseSyncStatus.textContent = rel.isLive
        ? `${t.download.releaseLivePrefix} ${rel.tag} (${rel.publishedAt})`
        : t.download.releaseFallbackPrefix;
    }
    if (els.allReleasesLink) {
      els.allReleasesLink.href = rel.releaseUrl || REPO_CONFIG.releasesUrl;
    }

    // Highlight OS card & wire smart Hero CTA
    document.querySelectorAll(".download-card").forEach((card) => {
      card.classList.toggle("is-recommended", card.dataset.os === state.os);
    });

    if (els.dlMac) els.dlMac.href = rel.assets.macos.url;
    const windows = rel.assets.windowsPrimary;
    if (els.dlWin) els.dlWin.href = windows.url;
    if (els.dlWinMsi) {
      els.dlWinMsi.hidden = !rel.assets.windowsMsi.name || rel.assets.windowsMsi.url === windows.url;
      els.dlWinMsi.href = rel.assets.windowsMsi.url;
    }
    if (els.dlWinZip) {
      els.dlWinZip.hidden = !rel.assets.windowsPortable.name;
      els.dlWinZip.href = rel.assets.windowsPortable.url;
    }
    if (els.dlLinux) els.dlLinux.href = rel.assets.linux.url;

    if (els.sizeMac) els.sizeMac.textContent = formatBytes(rel.assets.macos.sizeBytes);
    if (els.sizeWin) els.sizeWin.textContent = formatBytes(windows.sizeBytes);
    if (els.sizeLinux) els.sizeLinux.textContent = formatBytes(rel.assets.linux.sizeBytes);

    if (els.heroPrimaryLink && els.heroPrimaryLabel) {
      if (state.os === "macos") {
        els.heroPrimaryLabel.textContent = t.hero.primaryCtaMac;
        els.heroPrimaryLink.href = rel.assets.macos.url;
        els.heroPrimaryLink.target = "_blank";
        els.heroPrimaryLink.rel = "noopener noreferrer";
      } else if (state.os === "windows") {
        els.heroPrimaryLabel.textContent = t.hero.primaryCtaWin;
        els.heroPrimaryLink.href = windows.url;
        els.heroPrimaryLink.target = "_blank";
        els.heroPrimaryLink.rel = "noopener noreferrer";
      } else if (state.os === "linux") {
        els.heroPrimaryLabel.textContent = t.hero.primaryCtaLinux;
        els.heroPrimaryLink.href = rel.assets.linux.url;
        els.heroPrimaryLink.target = "_blank";
        els.heroPrimaryLink.rel = "noopener noreferrer";
      } else {
        els.heroPrimaryLabel.textContent = t.hero.primaryCtaFallback;
        els.heroPrimaryLink.href = "#download";
        els.heroPrimaryLink.removeAttribute("target");
      }
    }
  }

  function renderQuickstart() {
    const t = dict();
    const tabs = t.download.tabs;
    const current = tabs[state.codeTabIndex] || tabs[0];

    if (els.codeTabs) {
      els.codeTabs.innerHTML = tabs
        .map(
          (tab, idx) => `
          <button type="button" class="code-tab ${idx === state.codeTabIndex ? "is-active" : ""}"
            role="tab" aria-selected="${idx === state.codeTabIndex}" data-code-idx="${idx}">
            ${escapeHtml(tab.label)}
          </button>`
        )
        .join("");
    }
    if (els.quickstartCode) {
      els.quickstartCode.textContent = current.code;
    }
  }

  function renderChangelog() {
    const t = dict();
    if (els.releaseList) {
      els.releaseList.innerHTML = t.changelog.releases
        .map(
          (rel) => `
          <article class="release-item">
            <div class="release-item-head">
              <span class="release-ver mono">${escapeHtml(rel.version)}</span>
              <span class="release-date mono">${escapeHtml(rel.date)}</span>
            </div>
            <h3>${escapeHtml(rel.title)}</h3>
            <ul>
              ${rel.items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
            </ul>
          </article>`
        )
        .join("");
    }

    if (els.pyramidLevels) {
      els.pyramidLevels.innerHTML = t.changelog.pyramidLevels
        .map(
          (lvl) => `
          <div class="pyramid-row ${lvl.active ? "is-active" : ""}">
            <span class="pyramid-level mono">${escapeHtml(lvl.level)}</span>
            <div class="pyramid-copy">
              <strong>${escapeHtml(lvl.title)}</strong>
              <span>${escapeHtml(lvl.desc)}</span>
            </div>
          </div>`
        )
        .join("");
    }
  }

  function renderAll() {
    applyStaticCopy();
    renderHeroPreview();
    renderStats();
    renderPipeline();
    renderCapabilities();
    renderArchitecture();
    renderDownloads();
    renderQuickstart();
    renderChangelog();
  }

  // Event listeners
  els.langToggle?.addEventListener("click", () => {
    state.lang = state.lang === "zh" ? "en" : "zh";
    try {
      localStorage.setItem("nexus_site_lang", state.lang);
    } catch (_err) {}
    renderAll();
  });

  els.themeToggle?.addEventListener("click", () => {
    applyTheme(state.theme === "dark" ? "light" : "dark", true);
  });

  els.mobileMenuBtn?.addEventListener("click", () => {
    const open = !els.mobileDrawer.classList.contains("is-open");
    els.mobileDrawer.classList.toggle("is-open", open);
    els.mobileMenuBtn.setAttribute("aria-expanded", String(open));
  });

  els.mobileDrawer?.addEventListener("click", (ev) => {
    if (ev.target.closest("a")) {
      els.mobileDrawer.classList.remove("is-open");
      els.mobileMenuBtn?.setAttribute("aria-expanded", "false");
    }
  });

  els.previewTabs?.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-preview-idx]");
    if (!btn) return;
    state.previewTabIndex = Number(btn.dataset.previewIdx) || 0;
    renderHeroPreview();
  });

  els.pipelineRail?.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-stage-idx]");
    if (!btn) return;
    state.stageIndex = Number(btn.dataset.stageIdx) || 0;
    renderPipeline();
  });

  els.domainFilters?.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-domain]");
    if (!btn) return;
    state.skillDomain = btn.dataset.domain || "all";
    renderSkillsExplorer();
  });

  els.codeTabs?.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-code-idx]");
    if (!btn) return;
    state.codeTabIndex = Number(btn.dataset.codeIdx) || 0;
    renderQuickstart();
  });

  document.addEventListener("click", async (ev) => {
    const copyBtn = ev.target.closest("[data-copy-target]");
    if (!copyBtn) return;
    const targetEl = document.getElementById(copyBtn.dataset.copyTarget);
    if (!targetEl) return;
    const text = targetEl.textContent || "";
    const t = dict();
    try {
      await navigator.clipboard.writeText(text);
      copyBtn.textContent = t.download.copiedBtn;
      setTimeout(() => {
        copyBtn.textContent = dict().download.copyBtn;
      }, 1600);
    } catch (_err) {
      copyBtn.textContent = t.download.copiedBtn;
      setTimeout(() => {
        copyBtn.textContent = dict().download.copyBtn;
      }, 1600);
    }
  });

  // Initial synchronous render with bundled fallback data
  renderAll();

  // Hydrate latest release live from GitHub public API (non-blocking)
  const apiUrl = `https://api.github.com/repos/${REPO_CONFIG.owner}/${REPO_CONFIG.repo}/releases/latest`;
  fetch(apiUrl, { headers: { Accept: "application/vnd.github+json" } })
    .then((res) => (res.ok ? res.json() : null))
    .then((payload) => {
      if (!payload) return;
      state.release = parseReleaseAssets(payload, REPO_CONFIG.fallbackRelease);
      renderDownloads();
    })
    .catch(() => {
      // Keep bundled fallback metadata silently if offline or rate-limited.
    });
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initWebsite);
  } else {
    initWebsite();
  }
}
