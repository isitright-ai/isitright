// Keep a single JSONL record readable on screen and on one line when copied.
document.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-clipboard-target]");
  const block = button?.closest(".language-json.highlight");
  const title = block?.querySelector(".filename")?.textContent.trim();
  if (!title?.endsWith(".jsonl")) return;
  const text = block.querySelector("pre code").textContent.trim();
  if (!text.includes("\n")) return;
  try {
    JSON.parse(text); // Leave multiple records and incomplete examples unchanged.
    button.dataset.clipboardText = text.replace(/\n\s*/g, "");
  } catch {
    return;
  }
}, true);
