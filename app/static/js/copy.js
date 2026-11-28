// Copy buttons: <button data-copy="#input-id">. Falls back to selecting the text when the
// Clipboard API is unavailable (it needs HTTPS or localhost).
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const input = document.querySelector(button.dataset.copy);
  if (!input) return;
  try {
    await navigator.clipboard.writeText(input.value);
    button.textContent = "Copied";
  } catch {
    input.select();
    button.textContent = "Press Ctrl/⌘+C";
  }
  setTimeout(() => { button.textContent = "Copy"; }, 2000);
});
