/* VoxBridge PWA — aucune dépendance externe. */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const store = {
    get(k, d = null) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* stockage indisponible */ } },
    del(k) { try { localStorage.removeItem(k); } catch { /* ignore */ } },
  };

  const state = {
    token: store.get("vb_token"),
    mode: store.get("vb_mode", "verify"),
    voice: store.get("vb_voice", "own"),
    convTurn: store.get("vb_conv_turn", "a"),
    languages: [],
    last: null,
    lastBlob: null,
  };

  // ---------- API ----------
  async function api(path, { method = "GET", body, json } = {}) {
    const headers = { Authorization: `Bearer ${state.token}` };
    let payload = body;
    if (json !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(json); }
    const res = await fetch(path, { method, headers, body: payload });
    if (res.status === 401) { logout(); throw new Error("Jeton invalide."); }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Erreur ${res.status}`);
    return data;
  }

  let statusTimer;
  function status(msg, isErr = false, sticky = false) {
    const el = $("status");
    el.textContent = msg;
    el.classList.toggle("err", isErr);
    el.hidden = false;
    clearTimeout(statusTimer);
    if (!sticky) statusTimer = setTimeout(() => { el.hidden = true; }, isErr ? 5000 : 2500);
  }
  const hideStatus = () => { $("status").hidden = true; };

  // ---------- Auth ----------
  function showAuth(err) {
    $("app").hidden = true;
    $("auth").hidden = false;
    $("auth-error").hidden = !err;
    if (err) $("auth-error").textContent = err;
  }
  function logout() { store.del("vb_token"); state.token = null; showAuth("Jeton invalide ou expiré."); }

  $("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    state.token = $("auth-token").value.trim();
    try {
      await api("/api/settings");
      store.set("vb_token", state.token);
      start();
    } catch (err) { showAuth(err.message); }
  });
  $("logout").addEventListener("click", () => { store.del("vb_token"); state.token = null; showAuth(); });

  // ---------- Init ----------
  function fillSelect(sel, langs, value, withAuto = false) {
    sel.innerHTML = "";
    if (withAuto) sel.add(new Option("Détection auto", "auto"));
    langs.forEach((l) => sel.add(new Option(l.label, l.code)));
    sel.value = value;
  }

  function setSeg(id, value) {
    document.querySelectorAll(`#${id} button`).forEach((b) => b.classList.toggle("on", b.dataset.v === value));
  }

  async function start() {
    $("auth").hidden = true;
    $("app").hidden = false;
    const [langs, settings, cfg] = await Promise.all([
      fetch("/api/languages").then((r) => r.json()),
      api("/api/settings"),
      fetch("/api/config/status").then((r) => r.json()),
    ]);
    state.languages = langs;
    fillSelect($("source-lang"), langs, settings.default_source_lang, true);
    fillSelect($("target-lang"), langs, settings.default_target_lang);
    fillSelect($("conv-a"), langs, store.get("vb_conv_a", "fr"));
    fillSelect($("conv-b"), langs, store.get("vb_conv_b", settings.default_target_lang));
    state.mode = settings.mode || state.mode;
    state.voice = settings.voice || state.voice;
    setSeg("mode-seg", state.mode);
    setSeg("voice-seg", state.voice);
    renderTurn();

    const warn = [];
    if (!cfg.voices.own_defined) warn.push("Votre voix n'est pas encore clonée (/cloner dans Telegram) : « Ma voix » est indisponible.");
    if (!cfg.providers.tts.configured) warn.push("TTS non configuré sur le serveur.");
    if (!cfg.providers.stt.configured || !cfg.providers.translate.configured) warn.push("STT ou traduction non configuré.");
    $("banner").hidden = warn.length === 0;
    $("banner").textContent = warn.join(" ");
  }

  const saveSettings = () => api("/api/settings", { method: "POST", json: {
    default_source_lang: $("source-lang").value,
    default_target_lang: $("target-lang").value,
    mode: state.mode,
    voice: state.voice,
  } }).catch((e) => status(e.message, true));

  $("source-lang").addEventListener("change", saveSettings);
  $("target-lang").addEventListener("change", saveSettings);
  document.querySelectorAll("#mode-seg button").forEach((b) => b.addEventListener("click", () => {
    state.mode = b.dataset.v; setSeg("mode-seg", state.mode); saveSettings();
  }));
  document.querySelectorAll("#voice-seg button").forEach((b) => b.addEventListener("click", () => {
    state.voice = b.dataset.v; setSeg("voice-seg", state.voice); saveSettings();
  }));

  // ---------- Onglets ----------
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
    $("tab-translate").hidden = t.dataset.tab !== "translate";
    $("tab-conversation").hidden = t.dataset.tab !== "conversation";
  }));

  // ---------- Enregistrement ----------
  function pickMime() {
    if (!window.MediaRecorder) return null;
    for (const m of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/aac"]) {
      if (MediaRecorder.isTypeSupported(m)) return m;
    }
    return "";
  }

  function holdToRecord(button, onDone) {
    let rec = null, chunks = [], stream = null, startedAt = 0;
    const begin = async (e) => {
      e.preventDefault();
      if (rec) return;
      const mime = pickMime();
      if (mime === null) { status("Enregistrement non pris en charge par ce navigateur.", true); return; }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      } catch { status("Micro refusé.", true); return; }
      chunks = [];
      rec = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      rec.ondataavailable = (ev) => { if (ev.data.size) chunks.push(ev.data); };
      rec.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const type = rec.mimeType || mime || "audio/webm";
        const blob = new Blob(chunks, { type });
        const dur = Date.now() - startedAt;
        rec = null;
        button.classList.remove("rec");
        if (dur < 600 || blob.size < 1000) { status("Trop court : maintenez le bouton en parlant."); return; }
        onDone(blob, type);
      };
      startedAt = Date.now();
      rec.start();
      button.classList.add("rec");
      if (navigator.vibrate) navigator.vibrate(20);
    };
    const end = (e) => { e.preventDefault(); if (rec && rec.state === "recording") rec.stop(); };
    button.addEventListener("pointerdown", begin);
    button.addEventListener("pointerup", end);
    button.addEventListener("pointerleave", end);
    button.addEventListener("pointercancel", end);
    button.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  const extFor = (type) => (type.includes("mp4") || type.includes("aac") ? "m4a" : "webm");

  // ---------- Traduction ----------
  async function translate({ blob, type, text }) {
    const fd = new FormData();
    if (blob) fd.append("audio", blob, `voice.${extFor(type)}`);
    else fd.append("text", text);
    fd.append("source_lang", $("source-lang").value);
    fd.append("target_lang", $("target-lang").value);
    fd.append("mode", state.mode);
    fd.append("voice", state.voice);
    status("Traitement…", false, true);
    setBusy(true);
    try {
      const data = await api("/api/translate", { method: "POST", body: fd });
      hideStatus();
      showResult(data);
    } catch (err) {
      status(err.message, true);
    } finally { setBusy(false); }
  }

  function setBusy(b) { ["mic", "conv-mic", "btn-generate"].forEach((id) => { $(id).disabled = b; }); }

  const sec = (ms) => `${((ms || 0) / 1000).toFixed(1).replace(".", ",")} s`;

  function showResult(data) {
    state.last = data;
    $("result").hidden = false;
    $("r-src").textContent = data.detected_source_lang ? `(${data.detected_source_lang})` : "";
    $("r-tgt").textContent = `(${data.target_lang})`;
    $("r-transcript").textContent = data.transcript;
    $("r-translation").value = data.translation;
    const t = data.timings_ms || {};
    $("r-timings").textContent = `STT ${sec(t.stt)} · traduction ${sec(t.translate)}${t.tts ? ` · voix ${sec(t.tts)}` : ""}`;
    $("btn-generate").hidden = !!data.audio;
    if (data.audio) loadAudio(data.audio); else $("player").hidden = true;
  }

  async function loadAudio(audio, autoplay = true) {
    const res = await fetch(audio.url, { headers: { Authorization: `Bearer ${state.token}` } });
    if (!res.ok) { status("Audio indisponible.", true); return; }
    const blob = await res.blob();
    state.lastBlob = blob;
    const url = URL.createObjectURL(blob);
    $("audio").src = url;
    $("btn-download").href = url;
    $("btn-download").download = `voxbridge-${audio.id.slice(0, 8)}.mp3`;
    $("player").hidden = false;
    if (autoplay) $("audio").play().catch(() => {});
    return blob;
  }

  $("btn-generate").addEventListener("click", async () => {
    if (!state.last) return;
    setBusy(true);
    status("Génération de l'audio…", false, true);
    try {
      const data = await api("/api/synthesize", { method: "POST", json: {
        text: $("r-translation").value, target_lang: state.last.target_lang,
        voice: state.voice, job_id: state.last.job_id,
      } });
      hideStatus();
      $("btn-generate").hidden = true;
      await loadAudio(data.audio);
    } catch (err) { status(err.message, true); } finally { setBusy(false); }
  });

  $("btn-share").addEventListener("click", async () => {
    if (!state.lastBlob) return;
    const file = new File([state.lastBlob], "voxbridge.mp3", { type: "audio/mpeg" });
    try {
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        await navigator.share({ files: [file], title: "VoxBridge" });
      } else if (navigator.share) {
        await navigator.share({ title: "VoxBridge", text: $("r-translation").value });
      } else { $("btn-download").click(); }
    } catch { /* partage annulé */ }
  });

  $("text-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = $("text-input").value.trim();
    if (text) translate({ text });
  });

  holdToRecord($("mic"), (blob, type) => translate({ blob, type }));

  // ---------- Conversation ----------
  function renderTurn() {
    const a = $("conv-a").value || "fr", b = $("conv-b").value || "es";
    $("turn").textContent = state.convTurn === "a"
      ? `Tour : moi (${a} → ${b}, ma voix)`
      : `Tour : interlocuteur (${b} → ${a}, voix neutre)`;
  }
  ["conv-a", "conv-b"].forEach((id) => $(id).addEventListener("change", () => {
    store.set(`vb_${id.replace("-", "_")}`, $(id).value); renderTurn();
  }));
  $("conv-reset").addEventListener("click", () => { state.convTurn = "a"; store.set("vb_conv_turn", "a"); renderTurn(); });

  holdToRecord($("conv-mic"), async (blob, type) => {
    const a = $("conv-a").value, b = $("conv-b").value;
    const mine = state.convTurn === "a";
    const fd = new FormData();
    fd.append("audio", blob, `voice.${extFor(type)}`);
    fd.append("source_lang", mine ? a : b);
    fd.append("target_lang", mine ? b : a);
    fd.append("mode", "express");
    fd.append("voice", mine ? "own" : "other");
    setBusy(true);
    status("Traitement…", false, true);
    try {
      const data = await api("/api/translate", { method: "POST", body: fd });
      hideStatus();
      const li = document.createElement("li");
      li.className = mine ? "a" : "b";
      const src = document.createElement("div"); src.className = "src"; src.textContent = data.transcript;
      const tr = document.createElement("div"); tr.textContent = data.translation;
      li.append(src, tr);
      $("conv-log").prepend(li);
      state.convTurn = mine ? "b" : "a";
      store.set("vb_conv_turn", state.convTurn);
      renderTurn();
      if (data.audio) await loadAudio(data.audio);
    } catch (err) { status(err.message, true); } finally { setBusy(false); }
  });

  // ---------- Service worker ----------
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});

  if (state.token) start().catch(() => showAuth()); else showAuth();
})();
