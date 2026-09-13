(() => {
    const liveUrl = document.querySelector('meta[name="admin-live-state-url"]')?.content;
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    const header = document.querySelector('.admin-header');
    if (!liveUrl || !header) return;

    const randomId = () => crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    const presenceId = randomId();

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
        if (item.resource_type === 'article-new') return `Создаёт: ${item.resource_title || 'новую статью'}`;
        return `Открыто: ${item.resource_title || 'админ-панель'}`;
    }

    function groupByUser(items) {
        const users = new Map();
        items.forEach(item => {
            const id = Number(item.user_id);
            if (!users.has(id)) users.set(id, {profile: item, resources: []});
            const user = users.get(id);
            const resourceKey = `${item.resource_type || ''}:${item.resource_id || ''}:${item.resource_title || item.path || ''}`;
            if (!user.resources.some(resource => resource.key === resourceKey)) {
                user.resources.push({key: resourceKey, item});
            }
        });
        return users;
    }

    function renderHeader(items, currentUserId) {
        const widget = ensureWidget();
        const users = groupByUser(items);
        const summary = widget.querySelector('[data-live-summary]');
        const count = users.size;
        summary.textContent = count
            ? `${count} ${count === 1 ? 'работает' : 'работают'} сейчас`
            : 'Нет активных пользователей';

        const list = widget.querySelector('[data-live-list]');
        list.replaceChildren();
        users.forEach(({profile, resources}, userId) => {
            const row = document.createElement('div');
            row.className = 'admin-live-user';

            const dot = document.createElement('span');
            dot.className = 'admin-live-user__dot';
            dot.setAttribute('aria-hidden', 'true');

            const copy = document.createElement('span');
            copy.className = 'admin-live-user__copy';
            const name = document.createElement('strong');
            name.textContent = userId === Number(currentUserId)
                ? `${profile.display_name || profile.username} (вы)`
                : (profile.display_name || profile.username);
            copy.appendChild(name);

            const resourceList = document.createElement('span');
            resourceList.className = 'admin-live-user__resources';
            resources.slice(0, 4).forEach(({item}) => {
                const resource = document.createElement('small');
                resource.textContent = describe(item);
                resourceList.appendChild(resource);
            });
            if (resources.length > 4) {
                const more = document.createElement('small');
                more.className = 'admin-live-user__more';
                more.textContent = `Ещё открыто: ${resources.length - 4}`;
                resourceList.appendChild(more);
            }
            copy.appendChild(resourceList);
            row.append(dot, copy);
            list.appendChild(row);
        });
    }

    function renderArticleWarning(items, currentUserId) {
        if (!editMatch) return;
        const articleId = Number(editMatch[1]);
        const sameArticle = items.filter(item => (
            item.resource_type === 'article'
            && Number(item.resource_id) === articleId
            && item.tab_id !== presenceId
        ));
        const ownTabs = sameArticle.filter(item => Number(item.user_id) === Number(currentUserId));
        const otherUsers = sameArticle.filter(item => Number(item.user_id) !== Number(currentUserId));

        let banner = document.getElementById('article-live-warning');
        if (!ownTabs.length && !otherUsers.length) {
            banner?.remove();
            return;
        }
        if (!banner) {
            banner = document.createElement('div');
            banner.id = 'article-live-warning';
            banner.className = 'article-live-warning';
            document.getElementById('article-editor-form')?.before(banner);
        }

        const messages = [];
        if (ownTabs.length) {
            messages.push(
                ownTabs.length === 1
                    ? 'Эта статья также открыта у вас ещё в одной вкладке.'
                    : `Эта статья также открыта у вас ещё в ${ownTabs.length} вкладках.`
            );
        }
        if (otherUsers.length) {
            const names = [...new Set(otherUsers.map(item => item.display_name || item.username))];
            messages.push(
                names.length === 1
                    ? `${names[0]} также сейчас редактирует эту статью.`
                    : `${names.join(', ')} также сейчас редактируют эту статью.`
            );
        }
        banner.textContent = messages.join(' ');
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
                    tab_id: presenceId,
                    path: location.pathname + location.search,
                    visibility_state: document.visibilityState,
                    ...context,
                }),
            });
            if (!response.ok || response.redirected) return;
            render(await response.json());
        } catch (_) {
            // Presence is supplementary; editing must continue if Redis is unavailable.
        }
    }

    function leave() {
        try {
            fetch(liveUrl, {
                method: 'DELETE',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrf,
                },
                credentials: 'same-origin',
                keepalive: true,
                body: JSON.stringify({tab_id: presenceId}),
            }).catch(() => {});
        } catch (_) {
            // TTL is the fallback when the closing request cannot be sent.
        }
    }

    ping();
    window.setInterval(ping, 20000);
    document.addEventListener('visibilitychange', ping);
    window.addEventListener('pageshow', ping);
    window.addEventListener('pagehide', leave);
})();
