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
  button.setAttribute("aria-expanded", String(!panel.hidden));
});
