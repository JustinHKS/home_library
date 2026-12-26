// Site-wide behaviour, loaded on every page. No inline handlers anywhere, so a strict
// Content-Security-Policy can be used in production.

// <form data-confirm="Delete this?"> asks before submitting.
document.addEventListener("submit", (event) => {
  const form = event.target.closest("form[data-confirm]");
  if (form && !window.confirm(form.dataset.confirm)) event.preventDefault();
});

// <button data-copy="#input-id"> copies that input's value. Falls back to selecting the text
// when the Clipboard API is unavailable (it needs HTTPS or localhost).
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const input = document.querySelector(button.dataset.copy);
  if (!input) return;
  const label = button.textContent;
  try {
    await navigator.clipboard.writeText(input.value);
    button.textContent = "Copied";
  } catch {
    input.select();
    button.textContent = "Press Ctrl/⌘+C";
  }
  setTimeout(() => { button.textContent = label; }, 2000);
});

// <select data-autosubmit> submits its form on change (filters).
document.addEventListener("change", (event) => {
  const el = event.target.closest("[data-autosubmit]");
  if (el && el.form) el.form.requestSubmit();
});

// <button data-toggle="#panel"> shows/hides a [hidden] panel (e.g. library filters on phones).
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-toggle]");
  if (!button) return;
  const panel = document.querySelector(button.dataset.toggle);
  if (!panel) return;
  panel.hidden = !panel.hidden;
  // Several controls can toggle one panel (the filter button, the sheet's Done button and its
  // backdrop), so keep every opener's aria-expanded in step.
  document.querySelectorAll(`[aria-controls="${panel.id}"]`).forEach((opener) => {
    opener.setAttribute("aria-expanded", String(!panel.hidden));
  });
  if (!panel.hidden) {
    panel.querySelector("select, input")?.focus({ preventScroll: true });
  } else if (!button.hasAttribute("aria-controls")) {
    // Closed from inside the sheet (Done, backdrop): hand focus back to the opener instead of
    // leaving it on an element that is now hidden.
    document.querySelector(`[aria-controls="${panel.id}"]`)?.focus({ preventScroll: true });
  }
});

// Escape closes an open toggle panel (the library's filter sheet on phones).
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const panel = document.activeElement?.closest("[role='dialog']:not([hidden])");
  if (!panel?.id) return;
  const closer = panel.querySelector(`[data-toggle="#${panel.id}"]`);
  if (closer) closer.click();
});

// htmx only swaps 2xx responses by default. Our partials use 400/409/422 for "fix this and
// try again" cards (e.g. a scan that fails validation), so show those too.
if (window.htmx) {
  window.htmx.config.responseHandling = [
    { code: "204", swap: false },
    { code: "[23]..", swap: true },
    { code: "(400|409|422)", swap: true, error: false },
    { code: "[45]..", swap: false, error: true },
  ];
}

// Any other failed htmx request (offline, server error) shows a notice instead of nothing.
function showNotice(text) {
  let notice = document.getElementById("htmx-notice");
  if (!notice) {
    notice = document.createElement("p");
    notice.id = "htmx-notice";
    notice.className = "flash flash-error toast";
    notice.setAttribute("role", "alert");
    document.body.appendChild(notice);
  }
  notice.textContent = text;
  notice.hidden = false;
  clearTimeout(notice._timer);
  notice._timer = setTimeout(() => { notice.hidden = true; }, 5000);
}
document.addEventListener("htmx:responseError", () => showNotice("Something went wrong. Please try again."));
document.addEventListener("htmx:sendError", () => showNotice("Can't reach the library. Check your connection."));

// Remote covers (Open Library) sometimes fail: swap a broken image for the title placeholder.
document.addEventListener("error", (event) => {
  const img = event.target;
  if (!(img instanceof HTMLImageElement) || !img.closest(".rec-cover, .scan-card-head, .tile-cover")) return;
  const placeholder = document.createElement("span");
  placeholder.className = "cover-placeholder h0" + (img.classList.contains("scan-cover") ? " scan-cover" : "");
  const title = img.closest("li, .scan-card")?.querySelector(".rec-title, .tile-title, h2")?.textContent?.trim() || "";
  placeholder.innerHTML = '<span class="t"></span>';
  placeholder.firstChild.textContent = title;
  img.replaceWith(placeholder);
}, true); // error events don't bubble: listen in the capture phase

// Upload progress for <form data-upload> (htmx): a bar while files transfer, then a
// "processing" message until the server answers with the results.
document.addEventListener("htmx:beforeRequest", (event) => {
  const form = event.detail.elt.closest?.("form[data-upload]");
  if (!form) return;
  const box = form.querySelector(".upload-progress");
  const files = form.querySelector('input[type="file"]')?.files?.length || 0;
  form.dataset.files = String(files);
  box.hidden = false;
  box.querySelector("progress").value = 0;
  box.querySelector(".upload-status").textContent = `Uploading ${files} file${files === 1 ? "" : "s"}…`;
});
document.addEventListener("htmx:xhr:progress", (event) => {
  const form = event.detail.elt?.closest?.("form[data-upload]");
  if (!form || !event.detail.lengthComputable) return;
  const box = form.querySelector(".upload-progress");
  const pct = Math.round((event.detail.loaded / event.detail.total) * 100);
  box.querySelector("progress").value = pct;
  if (pct >= 100) {
    const files = form.dataset.files || "the";
    box.querySelector(".upload-status").textContent = `Processing ${files} file${files === "1" ? "" : "s"}… this can take a minute.`;
    box.querySelector("progress").removeAttribute("value"); // indeterminate
  }
});
document.addEventListener("htmx:afterRequest", (event) => {
  const form = event.detail.elt.closest?.("form[data-upload]");
  if (!form) return;
  form.querySelector(".upload-progress").hidden = true;
  if (event.detail.successful) form.reset();
});

// <textarea data-draft="unique-key"> keeps unsaved text on this device until the server has it,
// so a dropped connection or a closed app never loses a note. Use it in an hx-boost form: then
// a failed save also leaves the page, and the text, where they were.
const draftKey = (field) => `draft:${field.dataset.draft}`;
const drafts = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, text) { try { localStorage.setItem(key, text); } catch { /* storage is off or full */ } },
  drop(key) { try { localStorage.removeItem(key); } catch { /* storage is off */ } },
};
document.addEventListener("input", (event) => {
  const field = event.target.closest?.("[data-draft]");
  if (field) drafts.set(draftKey(field), field.value);
});
document.addEventListener("htmx:load", (event) => {
  event.detail.elt.querySelectorAll?.("[data-draft]").forEach((field) => {
    const text = drafts.get(draftKey(field));
    if (text === null || text === field.value) return;
    field.value = text;
    // Say so: otherwise an abandoned edit looks like the saved text.
    const note = document.createElement("small");
    note.className = "draft-note";
    note.setAttribute("role", "status");
    note.textContent = "Restored from this device. Not saved yet.";
    field.after(note);
  });
});
document.addEventListener("htmx:beforeSwap", (event) => {
  const { xhr, requestConfig } = event.detail;
  // Exactly 200: an expired login answers 204 and a rejected note 400, and neither was saved.
  if (xhr.status !== 200 || requestConfig.verb !== "post") return;
  requestConfig.elt.querySelectorAll("[data-draft]").forEach((field) => {
    // Keep anything typed after Save was tapped.
    if (drafts.get(draftKey(field)) === requestConfig.formData.get(field.name)) drafts.drop(draftKey(field));
  });
});
