// Barcode scanning with the phone camera (ZXing, vendored).
//
// Flow: start camera → a decoded ISBN fills the ISBN box and submits the same htmx form as
// typing → the server answers with a confirm card → scanning pauses until the user saves
// (server sends HX-Trigger: scan:saved) or presses Skip. Camera access needs HTTPS (or
// localhost); without it the typed-ISBN box still works.
(() => {
  const camera = document.getElementById("camera");
  const video = document.getElementById("camera-video");
  const startBtn = document.getElementById("camera-start");
  const stopBtn = document.getElementById("camera-stop");
  const msg = document.getElementById("camera-msg");
  const form = document.getElementById("isbn-form");
  const input = document.getElementById("isbn-input");
  const result = document.getElementById("scan-result");
  if (!camera || !form) return;

  const AUTOSTART_KEY = "scan:autostart";
  // Ignore the barcode just handled for this long (counted from when scanning resumes), so a
  // book still in front of the camera after Save isn't looked up again.
  const REPEAT_MS = 8000;
  let controls = null;
  let paused = false;
  let lastCode = "";
  let lastAt = 0;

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

  async function start() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setState("unsupported", "The camera needs a secure (https) connection. Type the ISBN below instead.");
      return;
    }
    if (!window.ZXingBrowser) {
      setState("unsupported", "The scanner didn't load. Type the ISBN below instead.");
      return;
    }
    setState("starting", "Starting camera…");
    try {
      const reader = new window.ZXingBrowser.BrowserMultiFormatOneDReader();
      controls = await reader.decodeFromConstraints(
        { video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } } },
        video,
        onDecode,
      );
      setState("running");
      storage.set(AUTOSTART_KEY, "1");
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
    setState("idle", "Point the camera at the barcode on the back cover.");
    if (remember) storage.set(AUTOSTART_KEY, "0");
  }

  function resume() {
    paused = false;
    lastAt = Date.now();
    delete camera.dataset.paused;
    input.value = "";
  }

  startBtn.addEventListener("click", start);
  stopBtn.addEventListener("click", () => stop(true));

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
    camera.classList.toggle("has-card", !!result.querySelector("form.scan-card"));
    result.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  // After a save, resume so the next book can be scanned straight away.
  document.body.addEventListener("scan:saved", () => {
    camera.classList.remove("has-card");
    setTimeout(resume, 600);
  });

  // A typed lookup also pauses the camera until the card is dealt with.
  form.addEventListener("submit", () => { paused = true; });

  // If the lookup itself fails (offline, server error) no card arrives to Save or Skip, so
  // resume here instead of leaving the camera paused for good.
  form.addEventListener("htmx:afterRequest", (event) => {
    if (!event.detail.successful) resume();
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
