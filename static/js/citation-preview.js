const citationEditor = document.getElementById("citation-editor");
const citationPattern = document.getElementById("citation-pattern");
const citationStatus = document.getElementById("citation-live-status");
const citationPreview = document.querySelector("[data-citation-preview]");
const citationPreviewTitle = document.getElementById("citation-preview-title");
const citationFallback = document.getElementById("citation-preview-fallback");
let citationTimer;
let citationRequest;

// The regular submit remains available without JS and when the fetch fails.
if (citationEditor && citationPattern && citationStatus && citationPreview && citationPreviewTitle && citationFallback) {
    citationFallback.hidden = true;
    citationPattern.addEventListener("input", () => {
        clearTimeout(citationTimer);
        citationRequest?.abort();
        citationFallback.hidden = true;
        citationStatus.textContent = "Обновление предпросмотра… Показан предыдущий корректный пример.";
        citationPreview.setAttribute("aria-busy", "true");
        citationTimer = setTimeout(async () => {
            const controller = new AbortController();
            citationRequest = controller;
            const data = new FormData(citationEditor);
            data.set("action", "preview");
            try {
                const response = await fetch(citationEditor.getAttribute("action"), {
                    method: "POST",
                    headers: {Accept: "application/json"},
                    body: data,
                    signal: controller.signal,
                });
                const result = await response.json();
                if (controller.signal.aborted) return;
                if (!response.ok) {
                    citationStatus.textContent = (result.error || "Не удалось обновить предпросмотр.") +
                        " Показан предыдущий корректный пример.";
                    citationFallback.hidden = false;
                    return;
                }
                const example = result.previews?.[0];
                if (typeof example !== "string") throw new Error("Invalid preview response");
                citationPreview.textContent = example;
                citationPreviewTitle.textContent = "Предпросмотр изменений";
                citationStatus.textContent = "";
            } catch (error) {
                if (!controller.signal.aborted) {
                    citationStatus.textContent = "Не удалось обновить предпросмотр. Показан предыдущий корректный пример.";
                    citationFallback.hidden = false;
                }
            } finally {
                if (!controller.signal.aborted) citationPreview.removeAttribute("aria-busy");
            }
        }, 250);
    });
}
