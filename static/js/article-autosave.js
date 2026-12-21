(() => {
    const form = document.getElementById('article-editor-form');
    if (!form) return;

    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    const expectedUserId = document.querySelector('meta[name="admin-session-user-id"]')?.content || '';
    const editMatch = location.pathname.match(/\/article\/(\d+)\/edit\/?$/);
    const articleId = editMatch ? editMatch[1] : '';
    const renderedVersion = articleId ? new URLSearchParams(location.search).get('edit_version') : null;
    const randomId = () => crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    const ownerId = randomId();
    const tokenKey = articleId ? `admin:article-draft-token:${articleId}` : 'admin:new-article-draft-token';
    const claimPrefix = 'admin:article-draft-claim:';
    const claimTtlMs = 45000;

    function hiddenField(name) {
        let input = form.querySelector(`input[type="hidden"][name="${name}"]`);
        if (!input) {
            input = document.createElement('input');
            input.type = 'hidden';
            input.name = name;
            form.prepend(input);
        }
        return input;
    }

    function sessionGet(key) {
        try { return sessionStorage.getItem(key); } catch (_) { return null; }
    }

    function sessionSet(key, value) {
        try { sessionStorage.setItem(key, value); return true; } catch (_) { return false; }
    }

    let draftToken = sessionGet(tokenKey) || randomId();
    sessionSet(tokenKey, draftToken);
    const draftTokenField = hiddenField('draft_token');
    draftTokenField.value = draftToken;
    const editorUserField = hiddenField('editor_user_id');
    editorUserField.value = expectedUserId;
    const baseVersionField = articleId ? hiddenField('base_updated_at') : null;
    if (baseVersionField && renderedVersion) baseVersionField.value = renderedVersion;

    function claimKey(token = draftToken) {
        return `${claimPrefix}${token}`;
    }

    function readClaim(token = draftToken) {
        try {
            const raw = localStorage.getItem(claimKey(token));
            return raw ? JSON.parse(raw) : null;
        } catch (_) {
            return null;
        }
    }

    function releaseClaim(token = draftToken) {
        try {
            const claim = readClaim(token);
            if (claim?.owner === ownerId) localStorage.removeItem(claimKey(token));
        } catch (_) {
            // The database version guard remains authoritative if shared
            // browser storage is unavailable.
        }
    }

    function rotateDraftToken() {
        const previous = draftToken;
        draftToken = randomId();
        sessionSet(tokenKey, draftToken);
        draftTokenField.value = draftToken;
        releaseClaim(previous);
    }

    function claimDraftToken(attempt = 0) {
        try {
            const now = Date.now();
            const existing = readClaim();
            if (existing?.owner && existing.owner !== ownerId && now - Number(existing.seen || 0) < claimTtlMs) {
                rotateDraftToken();
                return attempt < 2 ? claimDraftToken(attempt + 1) : false;
            }
            localStorage.setItem(claimKey(), JSON.stringify({owner: ownerId, seen: now}));
            const confirmed = readClaim();
            if (confirmed?.owner !== ownerId) {
                rotateDraftToken();
                return attempt < 2 ? claimDraftToken(attempt + 1) : false;
            }
            return true;
        } catch (_) {
            return false;
        }
    }

    claimDraftToken();

    const autosaveUrl = location.pathname.replace(/\/article\/(?:create|\d+\/edit)\/?$/, '/article/autosave');
    const status = document.createElement('span');
    status.className = 'article-autosave-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    status.textContent = 'Автосохранение включено';
    form.querySelector('.save-button-wrapper')?.prepend(status);

    let dirty = false;
    let saving = false;
    let savePromise = null;
    let changeRevision = 0;
    let initialVersion = renderedVersion || null;
    let submitVerified = false;
    let submitPending = false;
    let isSubmitting = false;
    let sessionChanged = false;
    let unsavedFile = false;

    function setStatus(text) {
        status.textContent = unsavedFile
            ? `${text} · изображение сохранится только при ручном сохранении`
            : text;
    }

    function markSessionChanged() {
        sessionChanged = true;
        setStatus('Пользовательская сессия изменилась — эта вкладка больше не сохраняет данные. Обновите страницу.');
    }

    function looksLikeSessionFailure(response) {
        const contentType = response.headers.get('content-type') || '';
        return response.redirected
            || response.status === 401
            || response.status === 403
            || response.status === 409
            || (response.status === 400 && !contentType.includes('application/json'));
    }

    function setBaseVersion(value) {
        initialVersion = value || null;
        if (baseVersionField) baseVersionField.value = initialVersion || '';
    }

    function syncQuill() {
        document.querySelectorAll('.quill-editor-container').forEach(container => {
            const input = document.getElementById(container.id.replace('-editor', '') + '-input');
            if (!input || !window.Quill) return;
            const quill = Quill.find(container);
            if (quill && form.articleFootnotes) input.value = form.articleFootnotes.serialize(quill);
        });
    }

    function draftQuery() {
        const query = new URLSearchParams();
        if (articleId) query.set('article_id', articleId);
        query.set('draft_token', draftToken);
        if (expectedUserId) query.set('editor_user_id', expectedUserId);
        return query;
    }

    function buildDraftBody() {
        syncQuill();
        claimDraftToken();
        const data = new FormData(form);
        data.delete('preview');
        data.delete('csrf_token');
        data.set('article_id', articleId);
        data.set('draft_token', draftToken);
        if (expectedUserId) data.set('editor_user_id', expectedUserId);
        if (initialVersion) data.set('base_updated_at', initialVersion);
        form.querySelectorAll('input[type="checkbox"][name]').forEach(control => {
            if (!control.checked && !data.has(control.name)) data.append(control.name, '');
        });
        form.querySelectorAll('select[name="relation_target_id"]').forEach(select => {
            const option = select.selectedOptions?.[0];
            data.append('relation_target_label', option && option.value ? option.textContent.trim() : '');
        });
        return data;
    }

    async function saveDraft() {
        if (sessionChanged || isSubmitting || !dirty) return !sessionChanged;
        if (savePromise) return savePromise;

        const revisionAtStart = changeRevision;
        saving = true;
        setStatus('Автосохранение…');
        savePromise = (async () => {
            try {
                const response = await fetch(autosaveUrl, {
                    method: 'POST',
                    body: buildDraftBody(),
                    headers: {'X-CSRFToken': csrf},
                    credentials: 'same-origin'
                });
                if (looksLikeSessionFailure(response)) {
                    markSessionChanged();
                    return false;
                }
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                const result = await response.json();
                if (!initialVersion && result.article_updated_at) setBaseVersion(result.article_updated_at);
                const time = result.saved_at ? new Date(result.saved_at).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'}) : '';
                if (changeRevision === revisionAtStart) {
                    dirty = false;
                    setStatus(`Автосохранено${time ? ` · ${time}` : ''}`);
                } else {
                    dirty = true;
                    setStatus('Есть более новые несохранённые изменения');
                }
                return true;
            } catch (_) {
                setStatus('Автосохранение временно недоступно');
                return false;
            } finally {
                saving = false;
            }
        })();

        try {
            return await savePromise;
        } finally {
            savePromise = null;
        }
    }

    async function flushDraft() {
        if (savePromise) await savePromise;
        if (dirty && !sessionChanged) await saveDraft();
        if (savePromise) await savePromise;
    }

    function ensureRepeatedFields(fields) {
        const sourceNames = Object.keys(fields).filter(name => name.startsWith('source_'));
        const relationNames = Object.keys(fields).filter(name => name.startsWith('relation_'));
        const targetCount = names => names.reduce((max, name) => Math.max(max, fields[name]?.length || 0), 0);
        const grow = (kind, count) => {
            const container = document.getElementById(`${kind}-rows`);
            const button = document.querySelector(`[data-add-row="${kind}"]`);
            while (container && button && container.children.length < count) {
                const before = container.children.length;
                button.click();
                if (container.children.length === before) break;
            }
        };
        if (sourceNames.length) {
            const count = Math.max(1, targetCount(sourceNames));
            grow('source', count);
            // Restore source rows and body as one draft. Extra rows from the
            // saved article otherwise silently reappear after an intentional deletion.
            const container = form.querySelector('#source-rows');
            while (container && container.children.length > count) container.lastElementChild.remove();
        }
        grow('relation', targetCount(relationNames));
    }

    function restoreDraft(draft) {
        const fields = draft?.fields || {};
        const relationLabels = fields.relation_target_label || [];
        ensureRepeatedFields(fields);
        Object.entries(fields).forEach(([name, values]) => {
            if (name === 'relation_target_label') return;
            const list = Array.isArray(values) ? values : [values];
            const controls = [...form.querySelectorAll(`[name="${CSS.escape(name)}"]`)];
            controls.forEach((control, index) => {
                if (index >= list.length || control.type === 'file') return;
                const value = list[index] ?? '';
                if (control.type === 'checkbox') {
                    control.checked = list.includes(control.value);
                } else {
                    if (name === 'relation_target_id' && value && control.tagName === 'SELECT' && ![...control.options].some(option => option.value === value)) {
                        control.add(new Option(relationLabels[index] || `Статья #${value}`, value, true, true));
                    }
                    control.value = value;
                }
                control.dispatchEvent(new Event('change', {bubbles: true}));
            });
        });
        const content = fields.content?.[0];
        const hidden = document.getElementById('article-content-input');
        const editor = document.getElementById('article-content-editor');
        if (content !== undefined && hidden) hidden.value = content;
        if (content !== undefined && editor && window.Quill) {
            const quill = Quill.find(editor);
            if (quill && form.articleFootnotes) form.articleFootnotes.load(quill, content);
        }
        const tab = fields.active_tab?.[0];
        if (tab) document.querySelector(`[data-article-tab="${CSS.escape(tab)}"]`)?.click();
        if (draft?.base_updated_at) setBaseVersion(draft.base_updated_at);
        changeRevision += 1;
        dirty = true;
        setStatus('Автосохранённый вариант восстановлен');
    }

    async function discardDraft() {
        if (savePromise) await savePromise;
        const response = await fetch(`${autosaveUrl}?${draftQuery()}`, {
            method: 'DELETE', headers: {'X-CSRFToken': csrf}, credentials: 'same-origin'
        });
        if (looksLikeSessionFailure(response)) markSessionChanged();
    }

    function recoveryBanner(draft, currentVersion) {
        if (!draft?.recoverable) return;
        const banner = document.createElement('div');
        banner.className = 'article-draft-recovery';
        const saved = draft.saved_at ? new Date(draft.saved_at).toLocaleString('ru-RU') : '';
        const stale = Boolean(draft.stale || (articleId && draft.base_updated_at && currentVersion && draft.base_updated_at !== currentVersion));
        const note = stale
            ? 'После этого черновика статья уже менялась. Восстановите его для сравнения: сохранение поверх новой версии будет заблокировано.'
            : 'Можно восстановить его или продолжить с последней сохранённой версией.';
        banner.innerHTML = `<div><strong>Найден автосохранённый вариант${saved ? ` от ${saved}` : ''}</strong><span></span></div><div class="article-draft-recovery__actions"><button type="button" class="btn btn-sm btn-primary" data-draft-restore>Восстановить</button><button type="button" class="btn btn-sm btn-outline" data-draft-discard>Отбросить</button></div>`;
        banner.querySelector('span').textContent = note;
        form.before(banner);
        banner.querySelector('[data-draft-restore]').onclick = () => { restoreDraft(draft); banner.remove(); };
        banner.querySelector('[data-draft-discard]').onclick = async () => { await discardDraft(); banner.remove(); };
    }

    async function loadDraft() {
        claimDraftToken();
        try {
            const response = await fetch(`${autosaveUrl}?${draftQuery()}`, {credentials: 'same-origin'});
            if (looksLikeSessionFailure(response)) {
                markSessionChanged();
                return;
            }
            if (!response.ok) return;
            const data = await response.json();
            if (!initialVersion) setBaseVersion(data.article_updated_at || null);
            recoveryBanner(data.draft, data.article_updated_at || null);
            if (data.autosave_available === false) setStatus('Автосохранение временно недоступно');
        } catch (_) {
            setStatus('Автосохранение временно недоступно');
        }
    }

    function markDirty() {
        changeRevision += 1;
        dirty = true;
        setStatus('Есть несохранённые изменения');
    }

    form.addEventListener('input', event => {
        if (event.target?.type === 'file') return;
        markDirty();
    });
    form.addEventListener('change', event => {
        if (event.target?.type === 'file') {
            unsavedFile = Boolean(event.target.files?.length);
            setStatus(unsavedFile ? 'Выбрано новое изображение' : (dirty ? 'Есть несохранённые изменения' : 'Автосохранение включено'));
            return;
        }
        markDirty();
    });

    form.addEventListener('submit', async event => {
        if (submitVerified) {
            isSubmitting = true;
            return;
        }
        event.preventDefault();
        event.stopImmediatePropagation();
        if (submitPending || sessionChanged) {
            if (sessionChanged) markSessionChanged();
            return;
        }
        submitPending = true;
        const submitter = event.submitter;
        setStatus('Подготавливаем сохранение…');

        await flushDraft();
        if (sessionChanged) {
            submitPending = false;
            return;
        }

        try {
            const query = draftQuery();
            if (articleId) query.set('version_only', '1');
            const response = await fetch(`${autosaveUrl}?${query}`, {credentials: 'same-origin'});
            if (looksLikeSessionFailure(response)) {
                markSessionChanged();
                submitPending = false;
                return;
            }
            const contentType = response.headers.get('content-type') || '';
            if (!contentType.includes('application/json')) {
                setStatus('Не удалось проверить состояние перед сохранением. Форма оставлена открытой.');
                submitPending = false;
                return;
            }
            const data = response.ok ? await response.json() : {};
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            if (articleId) {
                if (!initialVersion && data.article_updated_at) setBaseVersion(data.article_updated_at);
                if (!data.article_updated_at || data.article_updated_at !== initialVersion) {
                    setStatus('Статья уже изменена в другой вкладке или другим пользователем');
                    alert('Статья была сохранена после открытия этой вкладки. Ваш автосохранённый вариант сохранён отдельно. Обновите страницу, чтобы не затереть более новую версию.');
                    submitPending = false;
                    return;
                }
            }
        } catch (_) {
            setStatus('Не удалось проверить состояние перед сохранением. Форма оставлена открытой.');
            submitPending = false;
            return;
        }

        submitVerified = true;
        isSubmitting = true;
        releaseClaim();
        form.requestSubmit(submitter || undefined);
    }, true);

    window.addEventListener('beforeunload', event => {
        if (isSubmitting || (!dirty && !saving && !unsavedFile)) return;
        event.preventDefault();
        event.returnValue = '';
    });

    window.setInterval(() => {
        if (sessionChanged) return;
        claimDraftToken();
        saveDraft();
    }, 15000);
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') saveDraft();
    });
    window.addEventListener('pageshow', () => {
        if (sessionChanged) return;
        claimDraftToken();
        if (dirty) saveDraft();
    });
    window.addEventListener('pagehide', () => releaseClaim());
    loadDraft();
})();
