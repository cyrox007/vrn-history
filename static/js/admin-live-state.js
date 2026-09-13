(() => {
    const liveUrl = document.querySelector('meta[name="admin-live-state-url"]')?.content;
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    const header = document.querySelector('.admin-header');
    if (!liveUrl || !header) return;

    const tabKey = 'admin-live-tab-id';
    let tabId = sessionStorage.getItem(tabKey);
    if (!tabId) {
        tabId = crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
        sessionStorage.setItem(tabKey, tabId);
    }

    const editMatch = location.pathname.match(/\/article\/(\d+)\/edit\/?$/);
    const createMatch = location.pathname.match(/\/article\/create\/?$/);

    function pageContext() {
        if (editMatch) {
            return {
                resource_type: 'article',
                resource_id: Number(editMatch[1]),
                resource_title: document.getElementById('title')?.value || document.querySelector('.admin-page__description')?.textContent?.trim() || document.title,
            };
        }
        if (createMatch) {
            return {
                resource_type: 'article-new',
                resource_id: null,
                resource_title: document.getElementById('title')?.value || 'Новая статья',
            };
        }
        return {
            resource_type: 'admin-page',
            resource_id: null,
            resource_title: document.querySelector('.admin-page__title')?.textContent?.trim() || document.title,
        };
    }

    function ensureWidget() {
        let widget = document.getElementById('admin-live-widget');
        if (widget) return widget;
        widget = document.createElement('details');
        widget.id = 'admin-live-widget';
        widget.className = 'admin-live-widget';
        widget.innerHTML = `
            <summary class="admin-live-widget__summary">
                <span class="admin-live-dot" aria-hidden="true"></span>
                <span data-live-summary>Работа в админке</span>
            </summary>
            <div class="admin-live-widget__dropdown" data-live-list></div>
        `;
        const user = header.querySelector('.header-user');
        if (user) header.insertBefore(widget, user);
        else header.appendChild(widget);
        return widget;
    }

    function describe(item) {
        if (item.resource_type === 'article') return `Редактирует: ${item.resource_title || `статья #${item.resource_id}`}`;
        if (item.resource_type === 'article-new') return 'Создаёт новую статью';
        return `Работает: ${item.resource_title || 'админ-панель'}`;
    }

    function renderHeader(items, currentUserId) {
        const widget = ensureWidget();
        const unique = new Map();
        items.forEach(item => {
            if (!unique.has(item.user_id)) unique.set(item.user_id, item);
        });
        const summary = widget.querySelector('[data-live-summary]');
        summary.textContent = `${unique.size || 1} ${unique.size === 1 ? 'работает' : 'работают'} сейчас`;
        const list = widget.querySelector('[data-live-list]');
        list.replaceChildren();
        [...unique.values()].forEach(item => {
            const row = document.createElement('div');
            row.className = 'admin-live-user';
            const name = item.user_id === currentUserId ? `${item.display_name || item.username} (вы)` : (item.display_name || item.username);
            row.innerHTML = `<span class="admin-live-user__dot" aria-hidden="true"></span><span><strong></strong><small></small></span>`;
            row.querySelector('strong').textContent = name;
            row.querySelector('small').textContent = describe(item);
            list.appendChild(row);
        });
    }

    function renderArticleWarning(items, currentUserId) {
        if (!editMatch) return;
        const articleId = Number(editMatch[1]);
        const others = items.filter(item => item.resource_type === 'article' && Number(item.resource_id) === articleId && item.user_id !== currentUserId);
        let banner = document.getElementById('article-live-warning');
        if (!others.length) {
            banner?.remove();
            return;
        }
        if (!banner) {
            banner = document.createElement('div');
            banner.id = 'article-live-warning';
            banner.className = 'article-live-warning';
            document.getElementById('article-editor-form')?.before(banner);
        }
        const names = [...new Set(others.map(item => item.display_name || item.username))];
        banner.textContent = names.length === 1
            ? `${names[0]} также сейчас редактирует эту статью.`
            : `${names.join(', ')} также сейчас редактируют эту статью.`;
    }

    function renderArticleList(items) {
        document.querySelectorAll('.catalog-live-editor').forEach(node => node.remove());
        const byArticle = new Map();
        items.forEach(item => {
            if (item.resource_type !== 'article' || !item.resource_id) return;
            const bucket = byArticle.get(Number(item.resource_id)) || [];
            bucket.push(item);
            byArticle.set(Number(item.resource_id), bucket);
        });
        byArticle.forEach((editors, articleId) => {
            const card = document.querySelector(`.catalog-item--article[data-id="${articleId}"]`);
            const meta = card?.querySelector('.catalog-item__meta');
            if (!meta) return;
            const badge = document.createElement('span');
            badge.className = 'catalog-live-editor';
            const names = [...new Set(editors.map(item => item.display_name || item.username))];
            badge.textContent = `● ${names.join(', ')} ${names.length === 1 ? 'редактирует' : 'редактируют'}`;
            meta.appendChild(badge);
        });
    }

    function render(data) {
        const items = Array.isArray(data.items) ? data.items : [];
        renderHeader(items, data.current_user_id);
        renderArticleWarning(items, data.current_user_id);
        renderArticleList(items);
    }

    async function ping() {
        const context = pageContext();
        try {
            const response = await fetch(liveUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrf,
                },
                credentials: 'same-origin',
                body: JSON.stringify({
                    tab_id: tabId,
                    path: location.pathname + location.search,
                    ...context,
                }),
            });
            if (!response.ok) return;
            render(await response.json());
        } catch (_) {
            // Presence is supplementary; editing must continue if Redis is unavailable.
        }
    }

    ping();
    window.setInterval(() => {
        if (document.visibilityState === 'visible') ping();
    }, 20000);
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') ping();
    });
})();
