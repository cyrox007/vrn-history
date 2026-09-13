(() => {
    const form = document.getElementById('article-editor-form');
    if (!form) return;

    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    const editMatch = location.pathname.match(/\/article\/(\d+)\/edit\/?$/);
    const articleId = editMatch ? editMatch[1] : '';
    const tokenKey = 'admin:new-article-draft-token';
    let draftToken = articleId ? '' : localStorage.getItem(tokenKey);
    if (!articleId && !draftToken) {
        draftToken = crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
        localStorage.setItem(tokenKey, draftToken);
    }
    const autosaveUrl = location.pathname.replace(/\/article\/(?:create|\d+\/edit)\/?$/, '/article/autosave');
    const status = document.createElement('span');
    status.className = 'article-autosave-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    status.textContent = 'Автосохранение включено';
    form.querySelector('.save-button-wrapper')?.prepend(status);

    let dirty = false;
    let saving = false;
    let initialVersion = null;
    let submitVerified = false;

    function syncQuill() {
        document.querySelectorAll('.quill-editor-container').forEach(container => {
            const input = document.getElementById(container.id.replace('-editor', '') + '-input');
            if (!input || !window.Quill) return;
            const quill = Quill.find(container);
            if (quill) input.value = quill.root.innerHTML;
        });
    }

    function draftQuery() {
        const query = new URLSearchParams();
        if (articleId) query.set('article_id', articleId);
        if (draftToken) query.set('draft_token', draftToken);
        return query;
    }

    function buildDraftBody() {
        syncQuill();
        const data = new FormData(form);
        data.delete('preview');
        data.delete('csrf_token');
        data.set('article_id', articleId);
        data.set('draft_token', draftToken);
        return data;
    }

    async function saveDraft() {
        if (!dirty || saving) return;
        saving = true;
        status.textContent = 'Автосохранение…';
        try {
            const response = await fetch(autosaveUrl, {
                method: 'POST',
                body: buildDraftBody(),
                headers: {'X-CSRFToken': csrf},
                credentials: 'same-origin'
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const result = await response.json();
            const time = result.saved_at ? new Date(result.saved_at).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'}) : '';
            dirty = false;
            status.textContent = `Автосохранено${time ? ` · ${time}` : ''}`;
        } catch (_) {
            status.textContent = 'Автосохранение временно недоступно';
        } finally {
            saving = false;
        }
    }

    function ensureRepeatedFields(fields) {
        const sourceNames = Object.keys(fields).filter(name => name.startsWith('source_'));
        const relationNames = Object.keys(fields).filter(name => name.startsWith('relation_'));
        const targetCount = names => names.reduce((max, name) => Math.max(max, fields[name]?.length || 0), 0);
        const grow = (kind, count) => {
            const container = document.getElementById(`${kind}-rows`);
            const button = document.querySelector(`[data-add-row="${kind}"]`);
            while (container && button && container.children.length < count) button.click();
        };
        grow('source', targetCount(sourceNames));
        grow('relation', targetCount(relationNames));
    }

    function restoreDraft(draft) {
        const fields = draft?.fields || {};
        ensureRepeatedFields(fields);
        Object.entries(fields).forEach(([name, values]) => {
            const list = Array.isArray(values) ? values : [values];
            const controls = [...form.querySelectorAll(`[name="${CSS.escape(name)}"]`)];
            controls.forEach((control, index) => {
                if (index >= list.length || control.type === 'file') return;
                if (control.type === 'checkbox') control.checked = list.includes(control.value);
                else control.value = list[index] ?? '';
                control.dispatchEvent(new Event('change', {bubbles: true}));
            });
        });
        const content = fields.content?.[0];
        const hidden = document.getElementById('article-content-input');
        const editor = document.getElementById('article-content-editor');
        if (content !== undefined && hidden) hidden.value = content;
        if (content !== undefined && editor && window.Quill) {
            const quill = Quill.find(editor);
            if (quill) quill.root.innerHTML = content;
        }
        const tab = fields.active_tab?.[0];
        if (tab) document.querySelector(`[data-article-tab="${CSS.escape(tab)}"]`)?.click();
        dirty = true;
        status.textContent = 'Автосохранённый вариант восстановлен';
    }

    async function discardDraft() {
        await fetch(`${autosaveUrl}?${draftQuery()}`, {
            method: 'DELETE', headers: {'X-CSRFToken': csrf}, credentials: 'same-origin'
        });
        if (!articleId) localStorage.removeItem(tokenKey);
    }

    function recoveryBanner(draft) {
        if (!draft?.recoverable) return;
        const banner = document.createElement('div');
        banner.className = 'article-draft-recovery';
        const saved = draft.saved_at ? new Date(draft.saved_at).toLocaleString('ru-RU') : '';
        banner.innerHTML = `<div><strong>Найден автосохранённый вариант${saved ? ` от ${saved}` : ''}</strong><span>Можно восстановить его или продолжить с последней сохранённой версией.</span></div><div class="article-draft-recovery__actions"><button type="button" class="btn btn-sm btn-primary" data-draft-restore>Восстановить</button><button type="button" class="btn btn-sm btn-outline" data-draft-discard>Отбросить</button></div>`;
        form.before(banner);
        banner.querySelector('[data-draft-restore]').onclick = () => { restoreDraft(draft); banner.remove(); };
        banner.querySelector('[data-draft-discard]').onclick = async () => { await discardDraft(); banner.remove(); };
    }

    async function loadDraft() {
        try {
            const response = await fetch(`${autosaveUrl}?${draftQuery()}`, {credentials: 'same-origin'});
            if (!response.ok) return;
            const data = await response.json();
            initialVersion = data.article_updated_at || data.draft?.base_updated_at || null;
            recoveryBanner(data.draft);
        } catch (_) {}
    }

    form.addEventListener('input', event => {
        if (event.target?.type === 'file') return;
        dirty = true;
        status.textContent = 'Есть несохранённые изменения';
    });
    form.addEventListener('change', event => {
        if (event.target?.type === 'file') return;
        dirty = true;
    });

    form.addEventListener('submit', async event => {
        if (submitVerified || !articleId || !initialVersion) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        status.textContent = 'Проверяем изменения других редакторов…';
        try {
            const response = await fetch(`${autosaveUrl}?${draftQuery()}&version_only=1`, {credentials: 'same-origin'});
            const data = response.ok ? await response.json() : {};
            if (data.article_updated_at && data.article_updated_at !== initialVersion) {
                status.textContent = 'Статья уже изменена другим пользователем';
                alert('Статья была сохранена другим пользователем после того, как вы её открыли. Скопируйте важные изменения и обновите страницу, чтобы не затереть чужую работу.');
                return;
            }
        } catch (_) {
            status.textContent = 'Не удалось проверить конфликт. Сохранение остановлено.';
            return;
        }
        submitVerified = true;
        form.requestSubmit(event.submitter || undefined);
    }, true);

    window.setInterval(saveDraft, 15000);
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') saveDraft(); });
    loadDraft();
})();
