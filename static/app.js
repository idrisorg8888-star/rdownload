(() => {
  "use strict";

  const HISTORY_KEY = "rdownload_history_v1";
  const THEME_KEY = "rdownload_theme_v2";
  const MAX_HISTORY = 40;

  const state = {
    mode: "video", // video | audio | direct
    inspected: null,
    selectedQuality: "best",
    activeJobId: null,
    pollTimer: null,
    batchRunning: false,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);
  const el = {
    themeToggleBtn: $("themeToggleBtn"),
    themeIconSun: $("themeIconSun"),
    themeIconMoon: $("themeIconMoon"),

    historyToggleBtn: $("historyToggleBtn"),
    historyCount: $("historyCount"),
    historyDrawer: $("historyDrawer"),
    drawerBackdrop: $("drawerBackdrop"),
    closeHistoryBtn: $("closeHistoryBtn"),
    historyEmpty: $("historyEmpty"),
    historyList: $("historyList"),
    historyFooterText: $("historyFooterText"),
    clearHistoryBtn: $("clearHistoryBtn"),

    tabSingle: $("tabSingle"),
    tabBatch: $("tabBatch"),
    panelSingle: $("panelSingle"),
    panelBatch: $("panelBatch"),

    inspectForm: $("inspectForm"),
    urlInput: $("urlInput"),
    clearUrlBtn: $("clearUrlBtn"),
    pasteBtn: $("pasteBtn"),
    inspectBtn: $("inspectBtn"),
    modePills: Array.from(document.querySelectorAll(".mode-pill")),

    errorBox: $("errorBox"),
    errorMessage: $("errorMessage"),
    errorDetail: $("errorDetail"),
    retryBtn: $("retryBtn"),
    tryDirectBtn: $("tryDirectBtn"),

    resultCard: $("resultCard"),
    resultMedia: $("resultMedia"),
    thumbWrap: $("thumbWrap"),
    thumbImg: $("thumbImg"),
    durationBadge: $("durationBadge"),
    fileFallbackIcon: $("fileFallbackIcon"),
    platformChip: $("platformChip"),
    mediaTitle: $("mediaTitle"),
    mediaSub: $("mediaSub"),
    formatSection: $("formatSection"),
    formatSectionLabel: $("formatSectionLabel"),
    formatGrid: $("formatGrid"),
    startDownloadBtn: $("startDownloadBtn"),

    progressWrap: $("progressWrap"),
    progressStatus: $("progressStatus"),
    progressPct: $("progressPct"),
    progressFill: $("progressFill"),
    progressDetail: $("progressDetail"),
    cancelDownloadBtn: $("cancelDownloadBtn"),
    progressDoneRow: $("progressDoneRow"),
    manualSaveLink: $("manualSaveLink"),

    batchTextarea: $("batchTextarea"),
    batchModeSelect: $("batchModeSelect"),
    batchClearBtn: $("batchClearBtn"),
    batchStartBtn: $("batchStartBtn"),
    batchList: $("batchList"),

    toastContainer: $("toastContainer"),
  };

  /* ---------- Utilities ---------- */

  function showToast(msg) {
    const t = document.createElement("div");
    t.className = "toast";
    t.textContent = msg;
    el.toastContainer.appendChild(t);
    setTimeout(() => {
      t.style.opacity = "0";
      t.style.transition = "opacity 200ms ease";
      setTimeout(() => t.remove(), 220);
    }, 2600);
  }

  function formatDuration(sec) {
    if (!sec || sec <= 0) return "";
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = Math.floor(sec % 60);
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    const units = ["B", "KB", "MB", "GB"];
    let val = bytes;
    for (const u of units) {
      if (val < 1024 || u === "GB") {
        return u === "B" ? `${Math.round(val)} B` : `${val.toFixed(1)} ${u}`;
      }
      val /= 1024;
    }
    return "";
  }

  function formatSpeed(bps) {
    if (!bps || bps <= 0) return "";
    return `${formatBytes(bps)}/s`;
  }

  function formatEta(sec) {
    if (sec === null || sec === undefined || sec <= 0 || !isFinite(sec)) return "";
    if (sec < 60) return `${Math.round(sec)} វិនាទី`;
    const m = Math.floor(sec / 60);
    const s = Math.round(sec % 60);
    return `${m} នាទី ${s} វិនាទី`;
  }

  function formatRelativeTime(ts) {
    const diff = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (diff < 60) return "ទើបតែរួច";
    if (diff < 3600) return `${Math.floor(diff / 60)} នាទីមុន`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} ម៉ោងមុន`;
    return new Date(ts).toLocaleDateString("km-KH", {
      month: "short",
      day: "numeric",
    });
  }

  function triggerBrowserDownload(url, filename) {
    const a = document.createElement("a");
    a.href = url;
    if (filename) a.download = filename;
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    setTimeout(() => a.remove(), 500);
  }

  /* ---------- Theme ---------- */

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    const dark = theme === "dark";
    el.themeIconSun.style.display = dark ? "none" : "block";
    el.themeIconMoon.style.display = dark ? "block" : "none";
    if (dark) {
      el.themeIconSun.setAttribute("hidden", "");
      el.themeIconMoon.removeAttribute("hidden");
    } else {
      el.themeIconMoon.setAttribute("hidden", "");
      el.themeIconSun.removeAttribute("hidden");
    }
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute("content", dark ? "#000000" : "#faf8f5");
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch (_) {}
  }

  function initTheme() {
    let saved = null;
    try {
      saved = localStorage.getItem(THEME_KEY);
    } catch (_) {}
    if (saved === "light" || saved === "dark") {
      applyTheme(saved);
    } else {
      applyTheme("dark");
    }
  }

  el.themeToggleBtn.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(current === "dark" ? "light" : "dark");
  });

  /* ---------- History (localStorage only) ---------- */

  function loadHistory() {
    try {
      const raw = localStorage.getItem(HISTORY_KEY);
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr : [];
    } catch (_) {
      return [];
    }
  }

  function saveHistory(items) {
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify(items.slice(0, MAX_HISTORY)));
    } catch (_) {}
    renderHistory();
  }

  function addHistoryItem(entry) {
    const items = loadHistory();
    items.unshift({
      id: `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      title: entry.title || entry.url,
      url: entry.url,
      platform: entry.platform || "Link",
      formatLabel: entry.formatLabel || "",
      sizeLabel: entry.sizeLabel || "",
      timestamp: Date.now(),
    });
    saveHistory(items);
  }

  function renderHistory() {
    const items = loadHistory();
    el.historyCount.textContent = String(items.length);
    el.historyCount.hidden = items.length === 0;
    el.historyFooterText.textContent = `${items.length} ឯកសារ`;
    el.historyEmpty.hidden = items.length > 0;
    el.clearHistoryBtn.disabled = items.length === 0;
    el.historyList.innerHTML = "";

    items.forEach((item) => {
      const row = document.createElement("div");
      row.className = "history-item";

      const title = document.createElement("div");
      title.className = "history-item-title";
      title.textContent = item.title;

      const meta = document.createElement("div");
      meta.className = "history-item-meta";
      const parts = [item.platform, item.formatLabel, item.sizeLabel, formatRelativeTime(item.timestamp)].filter(Boolean);
      meta.textContent = parts.join(" · ");

      const actions = document.createElement("div");
      actions.className = "history-item-actions";

      const reuseBtn = document.createElement("button");
      reuseBtn.type = "button";
      reuseBtn.className = "mini-btn";
      reuseBtn.textContent = "ប្រើលីងនេះម្តងទៀត";
      reuseBtn.addEventListener("click", () => {
        closeHistory();
        switchTab("single");
        el.urlInput.value = item.url;
        updateClearBtn();
        el.urlInput.focus();
        inspectCurrentUrl();
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "mini-btn danger";
      delBtn.textContent = "លុប";
      delBtn.addEventListener("click", () => {
        const next = loadHistory().filter((x) => x.id !== item.id);
        saveHistory(next);
      });

      actions.append(reuseBtn, delBtn);
      row.append(title, meta, actions);
      el.historyList.appendChild(row);
    });
  }

  function openHistory() {
    renderHistory();
    el.historyDrawer.classList.add("open");
    el.drawerBackdrop.classList.add("open");
    el.historyDrawer.setAttribute("aria-hidden", "false");
    el.historyToggleBtn.setAttribute("aria-expanded", "true");
  }

  function closeHistory() {
    el.historyDrawer.classList.remove("open");
    el.drawerBackdrop.classList.remove("open");
    el.historyDrawer.setAttribute("aria-hidden", "true");
    el.historyToggleBtn.setAttribute("aria-expanded", "false");
  }

  el.historyToggleBtn.addEventListener("click", openHistory);
  el.closeHistoryBtn.addEventListener("click", closeHistory);
  el.drawerBackdrop.addEventListener("click", closeHistory);
  el.clearHistoryBtn.addEventListener("click", () => {
    saveHistory([]);
    showToast("បានលុបប្រវត្តិទាំងអស់រួចរាល់");
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && el.historyDrawer.classList.contains("open")) {
      closeHistory();
    }
  });

  /* ---------- Tabs ---------- */

  function switchTab(which) {
    const isSingle = which === "single";
    el.tabSingle.classList.toggle("active", isSingle);
    el.tabSingle.setAttribute("aria-selected", String(isSingle));
    el.tabBatch.classList.toggle("active", !isSingle);
    el.tabBatch.setAttribute("aria-selected", String(!isSingle));
    el.panelSingle.hidden = !isSingle;
    el.panelBatch.hidden = isSingle;
  }

  el.tabSingle.addEventListener("click", () => switchTab("single"));
  el.tabBatch.addEventListener("click", () => switchTab("batch"));

  /* ---------- Mode Pills ---------- */

  function setMode(mode) {
    state.mode = mode;
    el.modePills.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === mode);
    });
    if (state.inspected && state.inspected.type === "media" && mode !== "direct") {
      renderFormats(state.inspected);
    }
  }

  el.modePills.forEach((btn) => {
    btn.addEventListener("click", () => setMode(btn.dataset.mode));
  });

  /* ---------- Input / Paste / Clear ---------- */

  function updateClearBtn() {
    el.clearUrlBtn.hidden = !el.urlInput.value.trim();
  }

  el.urlInput.addEventListener("input", updateClearBtn);

  el.clearUrlBtn.addEventListener("click", () => {
    el.urlInput.value = "";
    updateClearBtn();
    hideError();
    el.resultCard.hidden = true;
    state.inspected = null;
    stopPolling();
    el.urlInput.focus();
  });

  el.pasteBtn.addEventListener("click", async () => {
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        const text = (await navigator.clipboard.readText()).trim();
        if (text) {
          el.urlInput.value = text;
          updateClearBtn();
          showToast("បានបិទភ្ជាប់លីងរួចរាល់");
          if (/^https?:\/\//i.test(text)) {
            inspectCurrentUrl();
          }
          return;
        }
      }
      el.urlInput.focus();
      showToast("សូមចុច Ctrl+V (ឬចុចឱ្យជាប់ → Paste) ដើម្បីបិទភ្ជាប់");
    } catch (_) {
      el.urlInput.focus();
      showToast("សូមចុច Ctrl+V (ឬចុចឱ្យជាប់ → Paste) ដើម្បីបិទភ្ជាប់");
    }
  });

  /* ---------- Error & Loading ---------- */

  function setInspectLoading(loading) {
    el.inspectBtn.disabled = loading;
    if (loading) {
      el.inspectBtn.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>កំពុងពិនិត្យ...</span>`;
    } else {
      el.inspectBtn.innerHTML = `<span class="btn-text">ពិនិត្យលីង</span>`;
    }
  }

  function showError(message, detail = "", showDirectFallback = false) {
    el.errorMessage.textContent = message;
    if (detail) {
      el.errorDetail.textContent = detail;
      el.errorDetail.hidden = false;
    } else {
      el.errorDetail.hidden = true;
    }
    el.tryDirectBtn.hidden = !showDirectFallback;
    el.errorBox.hidden = false;
  }

  function hideError() {
    el.errorBox.hidden = true;
    el.errorDetail.hidden = true;
  }

  el.retryBtn.addEventListener("click", () => inspectCurrentUrl());
  el.tryDirectBtn.addEventListener("click", () => {
    setMode("direct");
    startDirectFallbackPreview();
  });

  function startDirectFallbackPreview() {
    const raw = el.urlInput.value.trim();
    if (!raw) return;
    hideError();
    state.inspected = {
      type: "direct",
      url: raw,
      title: raw.split("/").pop().split("?")[0] || "Direct Download",
      platform: "Direct Link",
      size_label: null,
      uploader: "",
    };
    renderInspected(state.inspected);
  }

  /* ---------- Inspect ---------- */

  el.inspectForm.addEventListener("submit", (e) => {
    e.preventDefault();
    inspectCurrentUrl();
  });

  async function inspectCurrentUrl() {
    const rawUrl = el.urlInput.value.trim();
    if (!rawUrl) {
      showError("សូមបិទភ្ជាប់លីងជាមុនសិន។");
      el.urlInput.focus();
      return;
    }

    // If user explicitly chose direct file mode, skip yt-dlp if needed or let backend probe
    hideError();
    stopPolling();
    el.progressWrap.hidden = true;
    el.progressDoneRow.hidden = true;
    el.resultCard.hidden = true;
    setInspectLoading(true);

    try {
      const resp = await fetch("/api/inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: rawUrl, mode: state.mode }),
      });

      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const detailObj = data.detail;
        const msg =
          typeof detailObj === "string"
            ? detailObj
            : detailObj?.message || "មិនអាចពិនិត្យលីងនេះបានទេ។";
        const raw = typeof detailObj === "object" ? detailObj?.raw || "" : "";
        const canTryDirect = resp.status !== 400 && resp.status !== 403;
        showError(msg, raw, canTryDirect);
        return;
      }

      state.inspected = data;
      if (data.type === "direct") {
        setMode("direct");
      } else if (data.type === "image") {
        setMode("image");
      } else if (state.mode === "direct" || state.mode === "image") {
        setMode("video");
      }
      renderInspected(data);
    } catch (_) {
      showError("មិនអាចភ្ជាប់ទៅ Server បានទេ។ សូមពិនិត្យការតភ្ជាប់អ៊ីនធឺណិត ឬថាតើកម្មវិធីកំពុងដំណើរការ។");
    } finally {
      setInspectLoading(false);
    }
  }

  function setSvgVisible(svgEl, visible) {
    svgEl.style.display = visible ? "block" : "none";
    if (visible) svgEl.removeAttribute("hidden");
    else svgEl.setAttribute("hidden", "");
  }

  function renderInspected(data) {
    el.platformChip.textContent = data.platform || "Link";
    el.mediaTitle.textContent = data.title || data.filename || data.url;

    const subParts = [];
    if (data.uploader) subParts.push(data.uploader);
    if (data.type === "image") subParts.push("រូបភាពកម្រិតច្បាស់");
    if (data.type === "direct" && data.size_label) subParts.push(data.size_label);
    if (data.type === "direct" && data.content_type) subParts.push(data.content_type);
    el.mediaSub.textContent = subParts.join(" · ") || data.url;

    el.thumbWrap.classList.toggle("image-preview-wrap", data.type === "image");

    // Thumbnail handling via safe backend proxy
    if (data.thumbnail) {
      el.resultMedia.classList.remove("no-thumb");
      el.thumbWrap.classList.remove("file-icon-wrap");
      setSvgVisible(el.fileFallbackIcon, false);
      el.thumbImg.src = `/api/proxy-thumbnail?url=${encodeURIComponent(data.thumbnail)}`;
      el.thumbImg.alt = data.title || "Thumbnail";
      el.thumbImg.hidden = false;
      el.thumbImg.onerror = () => {
        el.thumbImg.hidden = true;
        el.resultMedia.classList.add("no-thumb");
        el.thumbWrap.classList.add("file-icon-wrap");
        setSvgVisible(el.fileFallbackIcon, true);
        el.durationBadge.hidden = true;
      };
      if (data.duration) {
        el.durationBadge.textContent = formatDuration(data.duration);
        el.durationBadge.hidden = false;
      } else {
        el.durationBadge.hidden = true;
      }
    } else {
      el.thumbImg.hidden = true;
      el.durationBadge.hidden = true;
      el.resultMedia.classList.add("no-thumb");
      el.thumbWrap.classList.add("file-icon-wrap");
      setSvgVisible(el.fileFallbackIcon, true);
    }

    renderFormats(data);
    el.startDownloadBtn.disabled = false;
    el.progressWrap.hidden = true;
    el.progressDoneRow.hidden = true;
    el.resultCard.hidden = false;
    el.resultCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function renderFormats(data) {
    el.formatGrid.innerHTML = "";

    if (data.type === "direct" || state.mode === "direct") {
      el.formatSection.hidden = true;
      state.selectedQuality = "best";
      state.selectedMediaUrl = null;
      return;
    }

    if (data.type === "image") {
      const imgs = data.images || [];
      el.formatSection.hidden = imgs.length === 0;
      el.formatSectionLabel.textContent = "ជ្រើសរើសកម្រិតរូបភាព";
      if (!imgs.length) {
        state.selectedQuality = "original";
        state.selectedMediaUrl = null;
        return;
      }
      state.selectedQuality = imgs[0].id;
      state.selectedMediaUrl = imgs[0].url;

      imgs.forEach((img) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "format-btn" + (img.id === state.selectedQuality ? " active" : "");
        btn.dataset.quality = img.id;

        const label = document.createElement("span");
        label.textContent = img.label;

        const ext = document.createElement("span");
        ext.className = "format-ext";
        ext.textContent = img.ext || "jpg";

        btn.append(label, ext);
        if (img.size_label || img.note) {
          const extra = document.createElement("span");
          extra.className = "format-size";
          extra.textContent = img.size_label ? `${img.size_label}` : img.note;
          btn.append(extra);
        }

        btn.addEventListener("click", () => {
          state.selectedQuality = img.id;
          state.selectedMediaUrl = img.url;
          el.thumbImg.src = `/api/proxy-thumbnail?url=${encodeURIComponent(img.url)}`;
          el.formatGrid.querySelectorAll(".format-btn").forEach((b) => {
            b.classList.toggle("active", b === btn);
          });
        });

        el.formatGrid.appendChild(btn);
      });
      return;
    }

    state.selectedMediaUrl = null;
    el.formatSection.hidden = false;
    const isAudio = state.mode === "audio";
    const list = isAudio ? data.audio_formats || [] : data.video_formats || [];
    el.formatSectionLabel.textContent = isAudio ? "ជ្រើសរើសគុណភាពសំឡេង" : "ជ្រើសរើសគុណភាពវីដេអូ";

    if (!list.length) {
      state.selectedQuality = "best";
      el.formatSection.hidden = true;
      return;
    }

    // Default to 1080p/720p or first available format
    let defaultChoice = list[0];
    if (!isAudio) {
      const preferred = list.find((f) => f.id === "1080") || list.find((f) => f.id === "720");
      if (preferred) defaultChoice = preferred;
    } else {
      const preferred = list.find((f) => f.id === "192");
      if (preferred) defaultChoice = preferred;
    }
    state.selectedQuality = defaultChoice.id;

    list.forEach((fmt) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "format-btn" + (fmt.id === state.selectedQuality ? " active" : "");
      btn.dataset.quality = fmt.id;

      const label = document.createElement("span");
      label.textContent = fmt.label;

      const ext = document.createElement("span");
      ext.className = "format-ext";
      ext.textContent = fmt.ext || (isAudio ? "mp3" : "mp4");

      btn.append(label, ext);

      if (fmt.size_label || fmt.note) {
        const extra = document.createElement("span");
        extra.className = "format-size";
        extra.textContent = fmt.size_label ? `~${fmt.size_label}` : fmt.note;
        btn.append(extra);
      }

      btn.addEventListener("click", () => {
        state.selectedQuality = fmt.id;
        el.formatGrid.querySelectorAll(".format-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
      });

      el.formatGrid.appendChild(btn);
    });
  }

  /* ---------- Single Download ---------- */

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  el.startDownloadBtn.addEventListener("click", async () => {
    if (!state.inspected) return;
    stopPolling();
    hideError();

    const dlMode =
      state.inspected.type === "direct"
        ? "direct"
        : state.inspected.type === "image"
        ? "image"
        : state.mode;
    const dlQuality = state.selectedQuality || "best";
    const selectedImgObj =
      dlMode === "image"
        ? (state.inspected.images || []).find((x) => x.id === dlQuality)
        : null;

    el.startDownloadBtn.disabled = true;
    el.progressWrap.hidden = false;
    el.progressDoneRow.hidden = true;
    el.cancelDownloadBtn.hidden = false;
    el.progressStatus.textContent = "កំពុងភ្ជាប់ និងចាប់ផ្តើមទាញយក...";
    el.progressPct.textContent = "0%";
    el.progressFill.className = "progress-fill indeterminate";
    el.progressFill.style.width = "";
    el.progressDetail.textContent = "កំពុងរៀបចំឯកសារ...";

    try {
      const payload = {
        url: state.inspected.url,
        mode: dlMode,
        quality: dlQuality,
      };
      if (dlMode === "image") {
        payload.media_url = state.selectedMediaUrl || (selectedImgObj && selectedImgObj.url) || state.inspected.url;
        const ext = (selectedImgObj && selectedImgObj.ext) || "jpg";
        payload.preferred_name = `${state.inspected.title || "image"}.${ext}`;
      }

      const resp = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.job_id) {
        throw new Error(data.detail || "មិនអាចចាប់ផ្តើមការទាញយកបានទេ។");
      }

      state.activeJobId = data.job_id;
      pollJob(data.job_id, state.inspected, dlMode, dlQuality);
    } catch (err) {
      el.startDownloadBtn.disabled = false;
      el.progressWrap.hidden = true;
      showError(err.message || "មានបញ្ហាក្នុងការចាប់ផ្តើមទាញយក។");
    }
  });

  function pollJob(jobId, inspectedSnapshot, dlMode, dlQuality) {
    state.pollTimer = setInterval(async () => {
      try {
        const resp = await fetch(`/api/jobs/${jobId}`);
        if (!resp.ok) {
          throw new Error("បាត់ការតភ្ជាប់ជាមួយការងារទាញយក។");
        }
        const job = await resp.json();

        if (job.status === "queued" || job.status === "downloading") {
          const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
          el.progressStatus.textContent = "កំពុងទាញយក...";
          el.progressPct.textContent = pct > 0 ? `${pct.toFixed(0)}%` : "...";
          if (pct > 0) {
            el.progressFill.className = "progress-fill";
            el.progressFill.style.width = `${pct}%`;
          } else {
            el.progressFill.className = "progress-fill indeterminate";
          }

          const parts = [];
          if (job.downloaded_bytes) {
            const dlStr = formatBytes(job.downloaded_bytes);
            const totStr = job.total_bytes ? formatBytes(job.total_bytes) : "";
            parts.push(totStr ? `${dlStr} / ${totStr}` : dlStr);
          }
          if (job.speed) parts.push(formatSpeed(job.speed));
          if (job.eta) parts.push(`នៅសល់ ${formatEta(job.eta)}`);
          el.progressDetail.textContent = parts.join(" · ") || "កំពុងទាញយកទិន្នន័យ...";
        } else if (job.status === "processing") {
          el.progressStatus.textContent = "កំពុងបញ្ចូល / បម្លែងឯកសារ...";
          el.progressPct.textContent = "99%";
          el.progressFill.className = "progress-fill indeterminate";
          el.progressDetail.textContent = "ជិតរួចរាល់ហើយ សូមរង់ចាំបន្តិច...";
        } else if (job.status === "completed") {
          stopPolling();
          state.activeJobId = null;
          el.startDownloadBtn.disabled = false;
          el.cancelDownloadBtn.hidden = true;
          el.progressStatus.textContent = "ទាញយកបានជោគជ័យ";
          el.progressPct.textContent = "100%";
          el.progressFill.className = "progress-fill done";
          el.progressFill.style.width = "100%";
          const sizeLabel = formatBytes(job.total_bytes || job.downloaded_bytes);
          el.progressDetail.textContent = [job.filename, sizeLabel].filter(Boolean).join(" · ");

          const fileUrl = `/api/jobs/${jobId}/file`;
          el.manualSaveLink.href = fileUrl;
          el.manualSaveLink.download = job.filename || "";
          el.progressDoneRow.hidden = false;

          triggerBrowserDownload(fileUrl, job.filename);
          showToast("ទាញយករួចរាល់! កំពុងរក្សាទុកឯកសារ...");

          const fmtLabel =
            dlMode === "direct"
              ? "Direct"
              : dlMode === "image"
              ? dlQuality === "736"
                ? "Image 736px"
                : "Image HD"
              : dlMode === "audio"
              ? dlQuality === "m4a"
                ? "M4A"
                : `MP3 ${dlQuality}k`
              : dlQuality === "best"
              ? "MP4 Auto"
              : `MP4 ${dlQuality}p`;

          addHistoryItem({
            title: job.filename || inspectedSnapshot.title,
            url: inspectedSnapshot.url,
            platform: inspectedSnapshot.platform,
            formatLabel: fmtLabel,
            sizeLabel,
          });
        } else if (job.status === "cancelled") {
          stopPolling();
          state.activeJobId = null;
          el.startDownloadBtn.disabled = false;
          el.progressWrap.hidden = true;
          showToast("បានបោះបង់ការទាញយក");
        } else if (job.status === "error") {
          stopPolling();
          state.activeJobId = null;
          el.startDownloadBtn.disabled = false;
          el.progressWrap.hidden = true;
          showError(job.error || "ការទាញយកបានបរាជ័យ។", job.raw_error || "");
        }
      } catch (err) {
        stopPolling();
        state.activeJobId = null;
        el.startDownloadBtn.disabled = false;
        el.progressWrap.hidden = true;
        showError(err.message || "មានបញ្ហាក្នុងការតាមដានស្ថានភាពទាញយក។");
      }
    }, 650);
  }

  el.cancelDownloadBtn.addEventListener("click", async () => {
    if (!state.activeJobId) return;
    const jid = state.activeJobId;
    el.cancelDownloadBtn.hidden = true;
    el.progressStatus.textContent = "កំពុងបោះបង់...";
    try {
      await fetch(`/api/jobs/${jid}/cancel`, { method: "POST" });
    } catch (_) {}
  });

  /* ---------- Batch Download ---------- */

  el.batchClearBtn.addEventListener("click", () => {
    el.batchTextarea.value = "";
    el.batchList.innerHTML = "";
    el.batchList.hidden = true;
  });

  function waitForJobCompletion(jobId, statusEl) {
    return new Promise((resolve) => {
      const timer = setInterval(async () => {
        try {
          const resp = await fetch(`/api/jobs/${jobId}`);
          if (!resp.ok) {
            clearInterval(timer);
            resolve({ status: "error", error: "រកមិនឃើញស្ថានភាព" });
            return;
          }
          const job = await resp.json();
          if (job.status === "downloading") {
            const p = Math.round(job.progress || 0);
            statusEl.textContent = `កំពុងទាញយក ${p}%...`;
          } else if (job.status === "processing") {
            statusEl.textContent = "កំពុងបម្លែង...";
          } else if (job.status === "completed" || job.status === "error" || job.status === "cancelled") {
            clearInterval(timer);
            resolve(job);
          }
        } catch (_) {
          clearInterval(timer);
          resolve({ status: "error", error: "បាត់ការតភ្ជាប់" });
        }
      }, 750);
    });
  }

  el.batchStartBtn.addEventListener("click", async () => {
    if (state.batchRunning) return;
    const urls = el.batchTextarea.value
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter((s) => s.length > 0);

    if (!urls.length) {
      showToast("សូមបិទភ្ជាប់លីងយ៉ាងហោចណាស់មួយ");
      return;
    }

    const [mode, quality] = el.batchModeSelect.value.split(":");
    state.batchRunning = true;
    el.batchStartBtn.disabled = true;
    el.batchStartBtn.innerHTML = `<span class="spinner" aria-hidden="true"></span><span>កំពុងដំណើរការ...</span>`;
    el.batchList.innerHTML = "";
    el.batchList.hidden = false;

    const rows = urls.map((u) => {
      const row = document.createElement("div");
      row.className = "batch-item";
      const info = document.createElement("div");
      info.className = "batch-item-info";
      const urlEl = document.createElement("div");
      urlEl.className = "batch-item-url";
      urlEl.textContent = u;
      const statusEl = document.createElement("div");
      statusEl.className = "batch-item-status";
      statusEl.textContent = "កំពុងរង់ចាំ...";
      info.append(urlEl, statusEl);
      row.appendChild(info);
      el.batchList.appendChild(row);
      return { url: u, row, statusEl };
    });

    for (const item of rows) {
      item.statusEl.textContent = "កំពុងចាប់ផ្តើម...";
      try {
        const resp = await fetch("/api/download", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: item.url, mode, quality }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.job_id) {
          throw new Error(data.detail || "មិនអាចចាប់ផ្តើមបានទេ");
        }

        const result = await waitForJobCompletion(data.job_id, item.statusEl);
        if (result.status === "completed") {
          item.statusEl.textContent = `រួចរាល់ · ${result.filename || ""}`;
          item.statusEl.className = "batch-item-status ok";

          const saveA = document.createElement("a");
          saveA.className = "mini-btn";
          saveA.href = `/api/jobs/${data.job_id}/file`;
          saveA.download = result.filename || "";
          saveA.textContent = "រក្សាទុក";
          saveA.style.textDecoration = "none";
          item.row.appendChild(saveA);

          triggerBrowserDownload(saveA.href, result.filename);
          addHistoryItem({
            title: result.filename || item.url,
            url: item.url,
            platform: "Batch",
            formatLabel: mode === "audio" ? "MP3" : mode === "direct" ? "Direct" : "MP4",
            sizeLabel: formatBytes(result.total_bytes || result.downloaded_bytes),
          });
        } else {
          item.statusEl.textContent = result.error || "បរាជ័យ";
          item.statusEl.className = "batch-item-status err";
        }
      } catch (err) {
        item.statusEl.textContent = err.message || "បរាជ័យ";
        item.statusEl.className = "batch-item-status err";
      }
    }

    state.batchRunning = false;
    el.batchStartBtn.disabled = false;
    el.batchStartBtn.textContent = "ទាញយកទាំងអស់";
    showToast("ការទាញយកលីងច្រើនបានបញ្ចប់!");
  });

  /* ---------- Init ---------- */
  initTheme();
  renderHistory();
  updateClearBtn();
})();
