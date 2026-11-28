// Barcode scanning with the phone camera (ZXing, vendored).
//
// Flow: start camera → a decoded ISBN fills the ISBN box and submits the same htmx form as
// typing → the server answers with a confirm card → scanning pauses until the user saves
// (server sends HX-Trigger: scan:saved) or presses Skip. Camera access needs HTTPS (or
// localhost); without it the typed-ISBN box still works.
//
// Focus: phones with several rear lenses (e.g. Samsung) often hand the browser the
// ultra-wide lens, which can't focus close. We pick the main rear camera, ask for continuous
// autofocus, and offer a camera picker, zoom, torch and tap-to-focus.
(() => {
  const camera = document.getElementById("camera");
  const video = document.getElementById("camera-video");
  const startBtn = document.getElementById("camera-start");
  const stopBtn = document.getElementById("camera-stop");
  const msg = document.getElementById("camera-msg");
  const form = document.getElementById("isbn-form");
  const input = document.getElementById("isbn-input");
  const result = document.getElementById("scan-result");
  const picker = document.getElementById("camera-picker");
  const torchBtn = document.getElementById("camera-torch");
  const zoom = document.getElementById("camera-zoom");
  if (!camera || !form) return;

  const AUTOSTART_KEY = "scan:autostart";
  const DEVICE_KEY = "scan:device";
  // Ignore the barcode just handled for this long (counted from when scanning resumes), so a
  // book still in front of the camera after Save isn't looked up again.
  const REPEAT_MS = 8000;
  // ZXing DecodeHintType values (the enum isn't exported by the UMD bundle).
  const HINT_POSSIBLE_FORMATS = 2;
  const HINT_TRY_HARDER = 3;

  let controls = null;
  let paused = false;
  let lastCode = "";
  let lastAt = 0;
  let torchOn = false;

  const setState = (state, text) => {
    camera.dataset.state = state;
    if (text) msg.textContent = text;
  };
  const storage = {
    get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const isIsbn = (code) => /^97[89]\d{10}$/.test(code);

  function onDecode(res) {
    if (!res || paused) return;
    const code = res.getText();
    const now = Date.now();
    if (!isIsbn(code) || (code === lastCode && now - lastAt < REPEAT_MS)) return;
    lastCode = code;
    lastAt = now;
    paused = true;
    camera.dataset.paused = "true";
    if (navigator.vibrate) navigator.vibrate(60);
    input.value = code;
    form.requestSubmit(); // htmx handles the submit, including the CSRF header
  }

  // Rear cameras, main lens first. Labels are only available after permission is granted.
  async function rearCameras() {
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
    const rear = devices.filter((d) => /back|rear|environment|world/i.test(d.label));
    const list = rear.length ? rear : devices;
    // Android labels look like "camera2 0, facing back": the lowest number is the main lens.
    const num = (d) => { const m = d.label.match(/(\d+)/); return m ? parseInt(m[1], 10) : 99; };
    const secondary = (d) => (/ultra|wide|tele|depth|macro/i.test(d.label) ? 1 : 0);
    return list.slice().sort((a, b) => secondary(a) - secondary(b) || num(a) - num(b));
  }

  function fillPicker(cams, activeId) {
    if (!picker) return;
    picker.innerHTML = "";
    cams.forEach((cam, i) => {
      const opt = document.createElement("option");
      opt.value = cam.deviceId;
      opt.textContent = cam.label ? cam.label.replace(/\s*\(.*?\)\s*/g, "") : `Camera ${i + 1}`;
      opt.selected = cam.deviceId === activeId;
      picker.appendChild(opt);
    });
    picker.hidden = cams.length < 2;
  }

  function capabilities() {
    try { return controls?.streamVideoCapabilitiesGet ? controls.streamVideoCapabilitiesGet() : {}; } catch { return {}; }
  }

  function tuneTrack() {
    // Continuous autofocus, and zoom/torch controls if this camera supports them.
    const caps = capabilities();
    if (Array.isArray(caps.focusMode) && caps.focusMode.includes("continuous")) {
      controls.streamVideoConstraintsApply?.({ advanced: [{ focusMode: "continuous" }] })?.catch?.(() => {});
    }
    if (zoom) {
      const z = caps.zoom;
      zoom.hidden = !(z && z.max > z.min);
      if (!zoom.hidden) {
        zoom.min = z.min;
        zoom.max = Math.min(z.max, 4);
        zoom.step = z.step || 0.1;
        zoom.value = z.min;
      }
    }
    if (torchBtn) torchBtn.hidden = !caps.torch;
  }

  async function start(deviceId, autoSwitch = true) {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setState("unsupported", "The camera needs a secure (https) connection. Type the ISBN below instead.");
      return;
    }
    if (!window.ZXingBrowser) {
      setState("unsupported", "The scanner didn't load. Type the ISBN below instead.");
      return;
    }
    if (controls) controls.stop();
    setState("starting", "Starting camera…");
    try {
      const { BrowserMultiFormatOneDReader, BarcodeFormat } = window.ZXingBrowser;
      const hints = new Map([[HINT_POSSIBLE_FORMATS, [BarcodeFormat.EAN_13]], [HINT_TRY_HARDER, true]]);
      const reader = new BrowserMultiFormatOneDReader(hints, { delayBetweenScanAttempts: 150 });
      const chosen = deviceId ?? storage.get(DEVICE_KEY);
      const videoConstraints = {
        width: { ideal: 1920 },
        height: { ideal: 1080 },
        advanced: [{ focusMode: "continuous" }],
        ...(chosen ? { deviceId: { exact: chosen } } : { facingMode: { ideal: "environment" } }),
      };
      try {
        controls = await reader.decodeFromConstraints({ video: videoConstraints }, video, onDecode);
      } catch (err) {
        if (!chosen || !["OverconstrainedError", "NotFoundError", "NotReadableError"].includes(err.name)) throw err;
        storage.set(DEVICE_KEY, ""); // remembered camera is gone: fall back to any rear camera
        return start("", false); // and don't switch back to the camera that just failed
      }
      setState("running");
      storage.set(AUTOSTART_KEY, "1");
      tuneTrack();

      // First run: if the browser picked a secondary lens, switch to the main one.
      const cams = await rearCameras();
      let activeId = chosen;
      try { activeId = controls.streamVideoSettingsGet?.().deviceId || chosen; } catch { /* older browsers */ }
      fillPicker(cams, activeId);
      if (autoSwitch && !chosen && cams.length > 1 && cams[0].deviceId && cams[0].deviceId !== activeId) {
        storage.set(DEVICE_KEY, cams[0].deviceId);
        return start(cams[0].deviceId, false);
      }
    } catch (err) {
      const denied = err && (err.name === "NotAllowedError" || err.name === "SecurityError");
      setState("idle", denied
        ? "Camera permission was denied. Allow it in your browser settings, or type the ISBN."
        : "Couldn't start the camera. Type the ISBN below instead.");
    }
  }

  function stop(remember = true) {
    if (controls) controls.stop();
    controls = null;
    torchOn = false;
    torchBtn?.setAttribute("aria-pressed", "false");
    setState("idle", "Point the camera at the barcode on the back cover.");
    if (remember) storage.set(AUTOSTART_KEY, "0");
  }

  function resume() {
    paused = false;
    lastAt = Date.now();
    delete camera.dataset.paused;
    input.value = "";
  }

  startBtn.addEventListener("click", () => start());
  stopBtn.addEventListener("click", () => stop(true));

  picker?.addEventListener("change", () => {
    storage.set(DEVICE_KEY, picker.value);
    start(picker.value);
  });

  zoom?.addEventListener("input", () => {
    controls?.streamVideoConstraintsApply?.({ advanced: [{ zoom: Number(zoom.value) }] })?.catch?.(() => {});
  });

  torchBtn?.addEventListener("click", async () => {
    if (!controls?.switchTorch) return;
    torchOn = !torchOn;
    try { await controls.switchTorch(torchOn); } catch { torchOn = false; }
    torchBtn.setAttribute("aria-pressed", String(torchOn));
  });

  // Tap the preview to refocus (single-shot focus, then back to continuous).
  video.addEventListener("click", () => {
    const caps = capabilities();
    const apply = controls?.streamVideoConstraintsApply;
    if (!apply || !Array.isArray(caps.focusMode)) return;
    const once = caps.focusMode.includes("single-shot") ? "single-shot" : "manual";
    Promise.resolve(apply({ advanced: [{ focusMode: once }] }))
      .then(() => setTimeout(() => Promise.resolve(apply({ advanced: [{ focusMode: "continuous" }] })).catch(() => {}), 1200))
      .catch(() => {});
    camera.classList.add("focusing");
    setTimeout(() => camera.classList.remove("focusing"), 600);
  });

  // Skip / OK buttons inside the result card.
  result.addEventListener("click", (event) => {
    if (!event.target.closest("[data-scan-skip]")) return;
    result.innerHTML = "";
    camera.classList.remove("has-card");
    resume();
  });

  // Bring a new card into view (the camera shrinks while a card is shown, see CSS).
  document.body.addEventListener("htmx:afterSwap", (event) => {
    if (event.detail.target !== result || !result.firstElementChild) return;
    camera.classList.toggle("has-card", !!result.querySelector("form.scan-card, .search-results"));
    result.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  // After a save, resume so the next book can be scanned straight away.
  document.body.addEventListener("scan:saved", () => {
    camera.classList.remove("has-card");
    setTimeout(resume, 600);
  });

  // A typed lookup or title search also pauses the camera until the card is dealt with.
  form.addEventListener("submit", () => { paused = true; });
  document.getElementById("title-search-form")?.addEventListener("submit", () => { paused = true; });

  // If a lookup itself fails (offline, server error) no card arrives to Save or Skip, so
  // resume here instead of leaving the camera paused for good.
  document.body.addEventListener("htmx:afterRequest", (event) => {
    const elt = event.detail.elt;
    if (!event.detail.successful && (elt === form || elt?.id === "title-search-form" || result.contains(elt))) {
      resume();
    }
  });

  // Save battery: release the camera when the tab is hidden, restart when it's back.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && controls) {
      stop(false);
      camera.dataset.resume = "true";
    } else if (!document.hidden && camera.dataset.resume) {
      delete camera.dataset.resume;
      start();
    }
  });

  if (storage.get(AUTOSTART_KEY) === "1") start();
})();
