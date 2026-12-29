// screen-capture.js — Raw RF capture screen logic
// Depends on window.AirSend (populated by the main inline script before this file runs)
(function () {
  "use strict";

  var ns   = window.AirSend;
  var t    = ns.t;
  var api  = ns.api;
  var $    = ns.$;
  var show = ns.show;
  var hide = ns.hide;

  var POLL_MS = 1000;
  var REG_COUNT = 47;
  var HEX_BYTE_RE = /^[0-9a-f]{2}$/;
  var HEX_WORD_RE = /^[0-9a-f]{1,8}$/;
  var PRESET_CUSTOM = "";
  var PRESET_BUILTIN_PREFIX = "b:";
  var PRESET_USER_PREFIX = "u:";
  var DETAIL_HEX_CHARS = 2048;
  var JSON_HEADERS = { "Content-Type": "application/json" };
  var PARAM_FIELDS = ["cap-freq", "cap-rate", "cap-deviation", "cap-bandwidth",
                      "cap-modulation", "cap-sync-mode", "cap-sync-word", "cap-manchester"];

  var cap = {
    cfg: null,
    regs: [],
    pollTimer: null,
    wasRunning: false,
    loaded: false,
  };

  // -----------------------------------------------------------------------
  // Small helpers
  // -----------------------------------------------------------------------
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined) { node.textContent = text; }
    return node;
  }

  function postJson(path, body) {
    return api(path, { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(body) });
  }

  function showError(message) {
    var banner = $("capture-error");
    banner.textContent = message;
    show("capture-error");
  }

  function clearError() {
    hide("capture-error");
  }

  function addOption(select, value, label) {
    var option = document.createElement("option");
    option.value = value;
    option.textContent = label;
    select.appendChild(option);
    return option;
  }

  function formatValue(value) {
    if (value === null || value === undefined) { return "-"; }
    return String(value);
  }

  // -----------------------------------------------------------------------
  // Registers <-> radio parameters
  // -----------------------------------------------------------------------
  function buildRegGrid() {
    var grid = $("capture-reg-grid");
    grid.innerHTML = "";
    cap.cfg.reg_names.forEach(function (name, index) {
      var cell = el("div");
      var label = el("label", "", "0x" + index.toString(16).padStart(2, "0") + " " + name);
      label.htmlFor = "cap-reg-" + index;
      var input = el("input", "mono");
      input.type = "text";
      input.id = "cap-reg-" + index;
      input.maxLength = 2;
      input.dataset.index = String(index);
      cell.appendChild(label);
      cell.appendChild(input);
      grid.appendChild(cell);
    });
  }

  function setRegs(hex) {
    cap.regs = hex.toLowerCase().match(/.{2}/g) || [];
    cap.regs.forEach(function (value, index) {
      var input = $("cap-reg-" + index);
      input.value = value;
      input.classList.remove("invalid");
    });
  }

  function regsHex() {
    return cap.regs.join("");
  }

  function fillParams(params) {
    $("cap-freq").value = params.freq_mhz;
    $("cap-rate").value = params.rate_kbaud;
    $("cap-deviation").value = params.deviation_khz;
    $("cap-bandwidth").value = params.bandwidth_khz;
    var modulation = $("cap-modulation");
    if (!Array.from(modulation.options).some(function (o) { return o.value === params.modulation; })) {
      addOption(modulation, params.modulation, params.modulation);
    }
    modulation.value = params.modulation;
    $("cap-sync-mode").value = String(params.sync_mode);
    $("cap-sync-word").value = params.sync_word;
    $("cap-manchester").checked = params.manchester;
  }

  function readParams() {
    return {
      freq_mhz: Number.parseFloat($("cap-freq").value),
      rate_kbaud: Number.parseFloat($("cap-rate").value),
      deviation_khz: Number.parseFloat($("cap-deviation").value),
      bandwidth_khz: Number.parseFloat($("cap-bandwidth").value),
      modulation: $("cap-modulation").value,
      manchester: $("cap-manchester").checked,
      sync_mode: Number.parseInt($("cap-sync-mode").value, 10),
      sync_word: $("cap-sync-word").value.trim() || "0000",
    };
  }

  function describeRegs() {
    return postJson("api/capture/describe", { regs: regsHex() }).then(function (res) {
      if (res.ok) { fillParams(res.body.params); }
    });
  }

  function compileParams() {
    clearError();
    var body = { ...readParams(), regs: regsHex() };
    return postJson("api/capture/compile", body).then(function (res) {
      if (!res.ok) {
        showError(t("capture.paramsInvalid"));
        return;
      }
      setRegs(res.body.regs);
      $("capture-preset-select").value = PRESET_CUSTOM;
      updatePresetButtons();
      return describeRegs();
    });
  }

  function onRegChange(event) {
    var input = event.target;
    var index = Number.parseInt(input.dataset.index, 10);
    var value = input.value.trim().toLowerCase();
    if (!HEX_BYTE_RE.test(value)) {
      input.classList.add("invalid");
      showError(t("capture.registerInvalid"));
      return;
    }
    clearError();
    input.classList.remove("invalid");
    cap.regs[index] = value;
    $("capture-preset-select").value = PRESET_CUSTOM;
    updatePresetButtons();
    describeRegs();
  }

  // -----------------------------------------------------------------------
  // Presets
  // -----------------------------------------------------------------------
  function builtinLabel(preset) {
    return t("capture.preset." + preset.id) + " — " + preset.params.freq_mhz.toFixed(3) + " MHz";
  }

  function buildPresetSelect(selected) {
    var select = $("capture-preset-select");
    select.innerHTML = "";
    addOption(select, PRESET_CUSTOM, t("capture.presetCustom"));
    var builtin = document.createElement("optgroup");
    builtin.label = t("capture.presetBuiltin");
    cap.cfg.builtin_presets.forEach(function (preset) {
      addOption(builtin, PRESET_BUILTIN_PREFIX + preset.id, builtinLabel(preset));
    });
    select.appendChild(builtin);
    var names = Object.keys(cap.cfg.user_presets);
    if (names.length) {
      var user = document.createElement("optgroup");
      user.label = t("capture.presetUser");
      names.forEach(function (name) { addOption(user, PRESET_USER_PREFIX + name, name); });
      select.appendChild(user);
    }
    select.value = selected || PRESET_CUSTOM;
    updatePresetButtons();
  }

  function updatePresetButtons() {
    var isUser = $("capture-preset-select").value.startsWith(PRESET_USER_PREFIX);
    $("btn-capture-preset-delete").classList.toggle("hidden", !isUser);
  }

  function findPreset(value) {
    if (value.startsWith(PRESET_BUILTIN_PREFIX)) {
      var id = value.slice(PRESET_BUILTIN_PREFIX.length);
      return cap.cfg.builtin_presets.find(function (p) { return p.id === id; });
    }
    if (value.startsWith(PRESET_USER_PREFIX)) {
      return cap.cfg.user_presets[value.slice(PRESET_USER_PREFIX.length)];
    }
    return null;
  }

  function applyPreset(preset) {
    setRegs(preset.regs);
    $("cap-decoder").value = preset.decoder;
    var opts = preset.decoder_opts || {};
    $("cap-decoder-sync").value = opts.sync_word || cap.cfg.defaults.sync_word;
    $("cap-after-bytes").value = opts.after_bytes || cap.cfg.defaults.after_bytes;
    if (preset.duration_s) { $("cap-duration").value = preset.duration_s / 60; }
    if (preset.max_frames) { $("cap-max-frames").value = preset.max_frames; }
    updateDecoderFields();
    return describeRegs();
  }

  function onPresetChange() {
    clearError();
    updatePresetButtons();
    var preset = findPreset($("capture-preset-select").value);
    if (preset) { applyPreset(preset); }
  }

  function savePreset() {
    var name = $("capture-preset-name").value.trim();
    if (!name) {
      showError(t("capture.presetNameRequired"));
      return;
    }
    clearError();
    var body = { ...readStartBody(), name: name };
    postJson("api/capture/presets", body).then(function (res) {
      if (!res.ok) {
        showError(res.body.message || t("capture.loadError"));
        return;
      }
      cap.cfg.user_presets[name] = res.body.preset;
      buildPresetSelect(PRESET_USER_PREFIX + name);
      $("capture-preset-name").value = "";
    });
  }

  function deletePreset() {
    var value = $("capture-preset-select").value;
    if (!value.startsWith(PRESET_USER_PREFIX)) { return; }
    var name = value.slice(PRESET_USER_PREFIX.length);
    postJson("api/capture/presets/delete", { name: name }).then(function () {
      delete cap.cfg.user_presets[name];
      buildPresetSelect(PRESET_CUSTOM);
    });
  }

  // -----------------------------------------------------------------------
  // Decoder / start body
  // -----------------------------------------------------------------------
  function updateDecoderFields() {
    var decoder = $("cap-decoder").value;
    $("cap-sync-opts-sync").classList.toggle("hidden", decoder !== "sync" && decoder !== "somfy_rts");
    $("cap-sync-opts-after").classList.toggle("hidden", decoder !== "sync");
  }

  function selectedLabel() {
    var select = $("capture-preset-select");
    if (select.value === PRESET_CUSTOM) { return ""; }
    return select.options[select.selectedIndex].textContent;
  }

  function readStartBody() {
    var syncWord = $("cap-decoder-sync").value.trim().toLowerCase();
    return {
      regs: regsHex(),
      decoder: $("cap-decoder").value,
      decoder_opts: {
        sync_word: HEX_WORD_RE.test(syncWord) ? syncWord : cap.cfg.defaults.sync_word,
        after_bytes: Number.parseInt($("cap-after-bytes").value, 10) || cap.cfg.defaults.after_bytes,
      },
      duration_s: Math.round(Number.parseFloat($("cap-duration").value) * 60),
      max_frames: Number.parseInt($("cap-max-frames").value, 10),
      label: selectedLabel(),
    };
  }

  // -----------------------------------------------------------------------
  // Rendering bursts
  // -----------------------------------------------------------------------
  function decodedParts(decoded) {
    var parts = [];
    for (const [key, value] of Object.entries(decoded)) {
      if (key === "type") { continue; }
      if (value !== null && typeof value === "object") {
        for (const [sub, subValue] of Object.entries(value)) {
          parts.push(sub + "=" + formatValue(subValue));
        }
      } else {
        parts.push(key + "=" + formatValue(value));
      }
    }
    return parts;
  }

  function formatDecoded(decoded) {
    return decoded.type + " · " + decodedParts(decoded).join(" · ");
  }

  function renderHex(container, hex, limit) {
    var box = el("div", "capture-hex mono", hex.length > limit ? hex.slice(0, limit) + "…" : hex);
    container.appendChild(box);
    if (hex.length <= limit) { return; }
    var more = el("button", "icon-btn", t("capture.showAll"));
    more.type = "button";
    more.addEventListener("click", function () {
      box.textContent = hex;
      more.remove();
    });
    container.appendChild(more);
  }

  function renderBurst(container, burst, hex, limit) {
    var block = el("div", "capture-burst");
    block.appendChild(el("strong", "", t("capture.burst", { n: burst.n, t: burst.t, size: burst.size })));
    renderHex(block, hex, limit);
    burst.decoded.forEach(function (decoded) {
      block.appendChild(el("div", "capture-decoded mono", formatDecoded(decoded)));
    });
    container.appendChild(block);
  }

  function renderBursts(container, bursts, hexOf, limit) {
    container.innerHTML = "";
    if (!bursts.length) {
      container.appendChild(el("div", "muted", t("capture.noBursts")));
      return;
    }
    bursts.forEach(function (burst) { renderBurst(container, burst, hexOf(burst), limit); });
  }

  // -----------------------------------------------------------------------
  // Live status
  // -----------------------------------------------------------------------
  function statusLine(job, running) {
    var parts = [
      t("capture.status." + job.status),
      t("capture.bursts", { n: job.bursts_count }),
      t("capture.bytes", { n: job.bytes_total }),
    ];
    if (running) {
      parts.push(t("capture.remaining", { s: Math.round(job.remaining_s) }));
    } else if (job.stop_reason) {
      parts.push(t("capture.stopReason." + job.stop_reason));
    }
    return parts.join(" · ");
  }

  function setFormEnabled(enabled) {
    document.querySelectorAll("#capture-form input, #capture-form select, #capture-form button")
      .forEach(function (node) {
        if (node.id !== "btn-capture-stop") { node.disabled = !enabled; }
      });
    $("btn-capture-start").classList.toggle("hidden", !enabled);
    $("btn-capture-stop").classList.toggle("hidden", enabled);
    $("capture-running-banner").classList.toggle("hidden", enabled);
  }

  function renderStatus(status) {
    var job = status.job;
    setFormEnabled(!status.running);
    if (!job) {
      hide("capture-live");
      return;
    }
    show("capture-live");
    $("capture-live-title").textContent = t(status.running ? "capture.liveTitle" : "capture.lastTitle");
    $("capture-live-status").textContent = statusLine(job, status.running);
    renderBursts($("capture-live-bursts"), job.recent, function (b) { return b.head_hex; }, DETAIL_HEX_CHARS);
    if (job.error && !status.running) { showError(job.error); }
  }

  function pollStatus() {
    return api("api/capture/status").then(function (res) {
      if (!res.ok) { return; }
      renderStatus(res.body);
      var running = res.body.running;
      if (cap.wasRunning && !running) {
        stopPolling();
        loadHistory();
      }
      cap.wasRunning = running;
      if (running && !cap.pollTimer) { startPolling(); }
    });
  }

  function startPolling() {
    if (cap.pollTimer) { return; }
    cap.pollTimer = setInterval(pollStatus, POLL_MS);
  }

  function stopPolling() {
    if (cap.pollTimer) { clearInterval(cap.pollTimer); }
    cap.pollTimer = null;
  }

  function startCapture() {
    clearError();
    postJson("api/capture/start", readStartBody()).then(function (res) {
      if (!res.ok) {
        showError(t("capture.startError", { detail: res.body.message || res.status }));
        return;
      }
      cap.wasRunning = true;
      pollStatus();
      startPolling();
    });
  }

  function stopCapture() {
    postJson("api/capture/stop", {}).then(pollStatus);
  }

  // -----------------------------------------------------------------------
  // History
  // -----------------------------------------------------------------------
  function historyInfo(capture) {
    var info = el("span", "capture-info");
    var when = new Date(capture.started_at).toLocaleString();
    info.appendChild(el("strong", "", capture.label || (capture.freq_mhz + " MHz")));
    info.appendChild(el("span", "muted", " · " + when));
    var detail = [
      t("capture.status." + capture.status),
      capture.freq_mhz + " MHz",
      t("capture.bursts", { n: capture.bursts_count }),
      capture.decoder + ": " + capture.decoded_count,
    ];
    info.appendChild(document.createElement("br"));
    info.appendChild(el("span", "muted", detail.join(" · ")));
    return info;
  }

  function actionButton(label, className, handler) {
    var button = el("button", className, label);
    button.type = "button";
    button.addEventListener("click", handler);
    return button;
  }

  function historyActions(capture) {
    var actions = el("span", "device-actions");
    actions.appendChild(actionButton(t("capture.view"), "icon-btn", function () { viewCapture(capture.id); }));
    var link = el("a", "icon-btn", t("capture.export"));
    link.href = "api/captures/" + capture.id + "/export";
    link.download = "capture-" + capture.id + ".json";
    actions.appendChild(link);
    actions.appendChild(actionButton(t("capture.delete"), "icon-btn danger", function () { deleteCapture(capture.id); }));
    return actions;
  }

  function renderHistory(captures) {
    var list = $("capture-history-list");
    list.innerHTML = "";
    captures.forEach(function (capture) {
      var row = el("div", "candidate capture-row");
      row.appendChild(historyInfo(capture));
      row.appendChild(historyActions(capture));
      list.appendChild(row);
    });
    $("capture-history-title").textContent = t("capture.history", { n: captures.length, max: cap.cfg.limits.history_max });
    $("capture-history-empty").classList.toggle("hidden", captures.length > 0);
    $("capture-clear-row").classList.toggle("hidden", captures.length === 0);
  }

  function loadHistory() {
    return api("api/captures").then(function (res) {
      if (res.ok) { renderHistory(res.body); }
    });
  }

  function deleteCapture(id) {
    if (!window.confirm(t("capture.deleteConfirm"))) { return; }
    api("api/captures/" + id, { method: "DELETE" }).then(function () {
      hide("capture-detail");
      loadHistory();
    });
  }

  function clearHistory() {
    if (!window.confirm(t("capture.clearConfirm"))) { return; }
    postJson("api/captures/clear", {}).then(function () {
      hide("capture-detail");
      loadHistory();
    });
  }

  function viewCapture(id) {
    api("api/captures/" + id).then(function (res) {
      if (!res.ok) { return; }
      var body = $("capture-detail-body");
      body.innerHTML = "";
      body.appendChild(el("div", "muted", statusLine(res.body, false) + " · " + res.body.freq_mhz + " MHz"));
      var bursts = el("div");
      renderBursts(bursts, res.body.bursts, function (b) { return b.hex; }, DETAIL_HEX_CHARS);
      body.appendChild(bursts);
      show("capture-detail");
      $("capture-detail").scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  }

  // -----------------------------------------------------------------------
  // Setup
  // -----------------------------------------------------------------------
  function fillStaticSelects() {
    var modulation = $("cap-modulation");
    modulation.innerHTML = "";
    cap.cfg.modulations.forEach(function (name) { addOption(modulation, name, name); });
    var syncMode = $("cap-sync-mode");
    syncMode.innerHTML = "";
    for (var mode = 0; mode < 8; mode += 1) {
      addOption(syncMode, String(mode), t("capture.syncMode." + mode));
    }
    var decoder = $("cap-decoder");
    decoder.innerHTML = "";
    cap.cfg.decoders.forEach(function (name) { addOption(decoder, name, t("capture.decoder." + name)); });
  }

  function applyLimits() {
    var limits = cap.cfg.limits;
    $("cap-duration").value = limits.default_duration_s / 60;
    $("cap-duration").max = limits.max_duration_s / 60;
    $("cap-duration").min = limits.min_duration_s / 60;
    $("cap-max-frames").value = limits.default_max_frames;
    $("cap-max-frames").max = limits.max_max_frames;
  }

  function initScreen(cfg) {
    cap.cfg = cfg;
    cap.cfg.defaults = { sync_word: "d391", after_bytes: 32 };
    fillStaticSelects();
    buildRegGrid();
    applyLimits();
    buildPresetSelect(PRESET_CUSTOM);
    var first = cfg.builtin_presets[0];
    $("capture-preset-select").value = PRESET_BUILTIN_PREFIX + first.id;
    applyPreset(first);
    cap.loaded = true;
  }

  function loadConfig() {
    return api("api/capture/config").then(function (res) {
      if (!res.ok) {
        showError(t("capture.loadError"));
        return false;
      }
      initScreen(res.body);
      return true;
    });
  }

  function openCapture() {
    clearError();
    hide("capture-detail");
    var ready = cap.loaded ? Promise.resolve(true) : loadConfig();
    ready.then(function (ok) {
      if (!ok) { return; }
      buildPresetSelect($("capture-preset-select").value);
      loadHistory();
      pollStatus();
    });
  }

  function leaveCapture() {
    stopPolling();
  }

  PARAM_FIELDS.forEach(function (id) { $(id).addEventListener("change", compileParams); });
  $("capture-reg-grid").addEventListener("change", onRegChange);
  $("capture-preset-select").addEventListener("change", onPresetChange);
  $("cap-decoder").addEventListener("change", updateDecoderFields);
  $("btn-capture-preset-save").addEventListener("click", savePreset);
  $("btn-capture-preset-delete").addEventListener("click", deletePreset);
  $("btn-capture-start").addEventListener("click", startCapture);
  $("btn-capture-stop").addEventListener("click", stopCapture);
  $("btn-capture-clear").addEventListener("click", clearHistory);
  $("btn-capture-detail-close").addEventListener("click", function () { hide("capture-detail"); });

  ns.openCapture = openCapture;
  ns.leaveCapture = leaveCapture;
})();
