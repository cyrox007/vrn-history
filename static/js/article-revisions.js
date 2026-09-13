(() => {
    const match = location.pathname.match(/\/article\/(\d+)\/edit\/?$/);
    if (!match) return;

    const articleId = match[1];
    const historyUrl = location.pathname.replace(/\/edit\/?$/, '/history');
    const form = document.getElementById('article-editor-form');
    if (!form) return;

    function makeLink(text, href, className = 'btn btn-sm btn-outline') {
        const link = document.createElement('a');
        link.href = href;
        link.className = className;
        link.textContent = text;
        return link;
    }

    const actions = document.querySelector('.admin-page__actions');
    if (actions && !actions.querySelector('[data-article-history-link]')) {
        const link = makeLink('История версий', historyUrl, 'btn btn-secondary');
        link.dataset.articleHistoryLink = '1';
        const icon = document.createElement('i');
        icon.className = 'fa-solid fa-clock-rotate-left';
        icon.setAttribute('aria-hidden', 'true');
        link.prepend(icon, document.createTextNode(' '));
        actions.appendChild(link);
    }

    function ensureConflictPanel() {
        let panel = document.getElementById('article-conflict-recovery');
        if (panel) return panel;
        panel = document.createElement('section');
        panel.id = 'article-conflict-recovery';
        panel.className = 'article-conflict-recovery';
        panel.setAttribute('role', 'alert');

        const copy = document.createElement('div');
        const title = document.createElement('strong');
        title.textContent = 'Статья изменилась после открытия этой вкладки';
        const text = document.createElement('span');
        text.textContent = 'Ваш автосохранённый вариант остаётся отдельным. Посмотрите историю перед обновлением страницы, чтобы сравнить изменения и ничего не потерять.';
        copy.append(title, text);

        const buttons = document.createElement('div');
        buttons.className = 'article-conflict-recovery__actions';
        buttons.append(
            makeLink('История версий', historyUrl, 'btn btn-sm btn-primary'),
            makeLink('Открыть актуальную версию', location.pathname, 'btn btn-sm btn-outline')
        );
        panel.append(copy, buttons);
        form.before(panel);
        return panel;
    }

    function inspectStatus() {
        const status = document.querySelector('.article-autosave-status');
        const text = status?.textContent || '';
        if (text.includes('Статья уже изменена в другой вкладке') || text.includes('сохранена после открытия')) {
            ensureConflictPanel();
        }
    }

    function enhanceDraftBanner(root = document) {
        root.querySelectorAll?.('.article-draft-recovery').forEach(banner => {
            const text = banner.textContent || '';
            if (!text.includes('статья уже менялась') && !text.includes('сравнения')) return;
            const actions = banner.querySelector('.article-draft-recovery__actions');
            if (!actions || actions.querySelector('[data-draft-history]')) return;
            const link = makeLink('История версий', historyUrl);
            link.dataset.draftHistory = '1';
            actions.appendChild(link);
        });
    }

    const observer = new MutationObserver(mutations => {
        inspectStatus();
        for (const mutation of mutations) {
            mutation.addedNodes.forEach(node => {
                if (node.nodeType === Node.ELEMENT_NODE) enhanceDraftBanner(node);
            });
        }
        enhanceDraftBanner();
    });
    observer.observe(document.body, {childList: true, subtree: true, characterData: true});
    inspectStatus();
    enhanceDraftBanner();
})();
