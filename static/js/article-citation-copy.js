(function () {
    const block = document.querySelector('[data-article-citation]');
    if (!block) return;
    const button = block.querySelector('[data-citation-copy]');
    const citation = block.querySelector('.article__forquote-text');
    const status = block.querySelector('[data-citation-status]');
    if (!citation || !button || !status) return;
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
    // Ссылка уже сформирована сервером по действующему шаблону цитирования.
    // Обработчик включается только на публичной странице статьи.
    const body = document.querySelector('[data-article-copy-body]');
    if (!body || body.closest('article') !== block.closest('article')) return;

    const richTags = new Set([
        'P', 'BR', 'H2', 'H3', 'H4', 'H5', 'STRONG', 'B', 'EM', 'I', 'U', 'S',
        'BLOCKQUOTE', 'OL', 'UL', 'LI', 'A', 'FIGURE', 'FIGCAPTION', 'SPAN', 'DIV',
        'PRE', 'CODE', 'SUB', 'SUP', 'TABLE', 'THEAD', 'TBODY', 'TR', 'TH', 'TD',
    ]);
    const inlineTags = new Set(['STRONG', 'B', 'EM', 'I', 'U', 'S', 'A', 'CODE', 'SUB', 'SUP']);
    const normalize = value => value.replace(/\s+/gu, ' ').trim();
    const compact = value => value.replace(/\s+/gu, '');

    // Не переносим атрибуты приложения, HTML-события, изображения и скрытые подсказки.
    // Создаём только разрешённые элементы и текстовые узлы; описание всегда текст.
    function safeElement(node) {
        // Dictionary links are a reading overlay, not part of the stored publication.
        if (node.matches('a.article-dictionary-link') && document.querySelector('[data-dictionary-tips]')?.contains(document.getElementById(node.getAttribute('aria-describedby')))) return document.createElement('span');
        const result = document.createElement(node.tagName.toLowerCase());
        if (node.tagName === 'A') {
            try {
                const href = node.getAttribute('href');
                const url = href && new URL(href, document.baseURI);
                if (url && ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
                    result.setAttribute('href', url.href);
                }
            } catch (_) { /* Неразрешённая ссылка остаётся текстом. */ }
        }
        return result;
    }

    function appendSafe(target, node) {
        if (node.nodeType === Node.TEXT_NODE) {
            target.append(document.createTextNode(node.data));
            return;
        }
        if (node.nodeType !== Node.ELEMENT_NODE || !richTags.has(node.tagName)) return;
        if (node.matches('[hidden], [aria-hidden="true"], .article-footnote-preview')) return;
        const element = safeElement(node);
        node.childNodes.forEach(child => appendSafe(element, child));
        target.append(element);
    }

    function richSelection(range, text, reference) {
        const container = document.createElement('div');
        const fragment = range.cloneContents();
        let parent = container;
        // При выделении слова внутри <strong> сам элемент может не попасть в Range.
        const ancestors = [];
        let ancestor = range.commonAncestorContainer;
        if (ancestor.nodeType !== Node.ELEMENT_NODE) ancestor = ancestor.parentElement;
        while (ancestor && ancestor !== body && inlineTags.has(ancestor.tagName)) {
            ancestors.unshift(ancestor);
            ancestor = ancestor.parentElement;
        }
        ancestors.forEach(node => {
            const element = safeElement(node);
            parent.append(element);
            parent = element;
        });
        fragment.childNodes.forEach(node => appendSafe(parent, node));
        // Если богатый фрагмент не совпадает с видимым выделением (например,
        // в диапазон попала скрытая сноска), используем читаемый простой текст.
        if (compact(container.textContent) !== compact(text)) {
            container.replaceChildren();
            text.split('\n').forEach((line, index) => {
                if (index) container.append(document.createElement('br'));
                container.append(document.createTextNode(line));
            });
        }
        const description = document.createElement('div');
        description.textContent = reference;
        container.append(document.createElement('br'), document.createElement('br'), description);
        return container.innerHTML;
    }

    document.addEventListener('copy', event => {
        if (event.defaultPrevented || !event.clipboardData) return;
        const editable = 'input, textarea, select, [contenteditable]:not([contenteditable="false"])';
        if (event.target instanceof Element && event.target.closest(editable)) return;
        if (document.activeElement?.closest(editable)) return;
        const selection = window.getSelection();
        if (!selection || selection.rangeCount !== 1 || selection.isCollapsed) return;
        const range = selection.getRangeAt(0);
        if (!body.contains(range.startContainer) || !body.contains(range.endContainer)) return;
        const text = selection.toString();
        const reference = citation.textContent.trim();
        if (!text.trim() || !reference || normalize(text).includes(normalize(reference))) return;
        try {
            event.clipboardData.setData('text/html', richSelection(range, text, reference));
            event.clipboardData.setData('text/plain', `${text}\n\n${reference}`);
            event.preventDefault();
        } catch (_) { /* Оставляем штатное копирование при недоступном ClipboardEvent. */ }
    });
})();
