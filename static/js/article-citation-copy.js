(function () {
    const block = document.querySelector('[data-article-citation]');
    if (!block) return;
    const button = block.querySelector('[data-citation-copy]');
    const citation = block.querySelector('.article__forquote-text');
    const status = block.querySelector('[data-citation-status]');
    button.hidden = false;
    button.addEventListener('click', async () => {
        status.textContent = '';
        try {
            await navigator.clipboard.writeText(citation.textContent.trim());
            status.textContent = 'Библиографическая ссылка скопирована.';
        } catch (_) {
            const range = document.createRange();
            range.selectNodeContents(citation);
            const selection = window.getSelection();
            selection.removeAllRanges();
            selection.addRange(range);
            status.textContent = 'Ссылка выделена. Скопируйте её вручную.';
        }
    });
})();
