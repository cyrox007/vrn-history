const citationEditor = document.getElementById("citation-editor");
const citationPattern = document.getElementById("citation-pattern");
const citationStatus = document.getElementById("citation-live-status");
const citationPreviews = document.querySelectorAll("[data-citation-preview]");
let citationTimer;
let citationRequest;

citationPattern.addEventListener("input", () => {
    clearTimeout(citationTimer);
    citationRequest?.abort();
    citationStatus.textContent = "";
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
                citationStatus.textContent = result.error || "Не удалось обновить предпросмотр.";
                return;
            }
            citationPreviews.forEach((element, index) => {
                element.textContent = result.previews[index];
            });
            document.getElementById("citation-preview-title").textContent = "Предпросмотр изменений";
        } catch (error) {
            if (!controller.signal.aborted) citationStatus.textContent = "Не удалось обновить предпросмотр.";
        }
    }, 250);
});
