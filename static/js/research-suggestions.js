(() => {
    'use strict';

    const EVENT_LABELS = {
        birth: 'Рождение', death: 'Смерть', ordination: 'Рукоположение',
        appointment: 'Назначение', service: 'Служение', founded: 'Основание',
        consecrated: 'Освящение', closed: 'Закрытие', destroyed: 'Утрата',
        restored: 'Восстановление', other: 'Событие'
    };
    const PROFILE_LABELS = {
        birth_date: 'Дата рождения', death_date: 'Дата смерти',
        founded_year: 'Год основания', closed_year: 'Год закрытия / утраты'
    };
    const RELATION_LABELS = {
        served_at: 'Служил в', associated_with: 'Связан с', relative: 'Родственник',
        dedicated_to: 'Посвящён', located_in: 'Находится в', mentioned_with: 'Упоминается вместе'
    };

    function injectStyles() {
        if (document.getElementById('research-suggestion-styles')) return;
        const style = document.createElement('style');
        style.id = 'research-suggestion-styles';
        style.textContent = `
            .research-suggestions { margin: 0 0 1rem; border: 1px solid var(--border-color, #d8dee9); border-radius: 12px; padding: 14px; background: rgba(255,255,255,.55); }
            .research-suggestions__head { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; margin-bottom:10px; }
            .research-suggestions__head h3 { margin:0; font-size:1rem; }
            .research-suggestions__head p { margin:.25rem 0 0; font-size:.86rem; opacity:.75; }
            .research-suggestions__state { font-size:.82rem; white-space:nowrap; opacity:.75; }
            .research-suggestions__list { display:grid; gap:10px; }
            .research-suggestion { border:1px solid var(--border-color, #d8dee9); border-radius:10px; padding:10px 12px; background:var(--surface, #fff); }
            .research-suggestion__top { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
            .research-suggestion__kind { font-weight:700; }
            .research-suggestion__confidence { font-size:.76rem; padding:2px 7px; border-radius:999px; background:#eef3f8; }
            .research-suggestion__source { font-size:.74rem; opacity:.65; }
            .research-suggestion__evidence { margin:8px 0; padding-left:10px; border-left:3px solid #d7a447; font-size:.88rem; line-height:1.45; }
            .research-suggestion__actions { display:flex; flex-wrap:wrap; gap:7px; }
            .research-suggestion__actions button { min-height:32px; }
            .research-suggestion.is-applied { opacity:.7; }
            .research-suggestion.is-applied .research-suggestion__kind::after { content:' · подставлено'; font-weight:400; }
            .research-suggestions__empty { margin:0; opacity:.7; font-size:.9rem; }
        `;
        document.head.appendChild(style);
    }

    function articleIdFromPath() {
        const match = window.location.pathname.match(/\/article\/(\d+)\/edit\/?$/);
        return match ? Number.parseInt(match[1], 10) : null;
    }

    function normalizedWithMap(text) {
        let normalized = '';
        const map = [];
        let previousWhitespace = false;
        for (let i = 0; i < text.length; i += 1) {
            const char = text[i];
            if (/\s/.test(char)) {
                if (!previousWhitespace) {
                    normalized += ' ';
                    map.push(i);
                }
                previousWhitespace = true;
            } else {
                normalized += char;
                map.push(i);
                previousWhitespace = false;
            }
        }
        return {normalized: normalized.trim(), map};
    }

    document.addEventListener('DOMContentLoaded', () => {
        const form = document.getElementById('article-editor-form');
        const researchPanel = document.querySelector('[data-article-panel="research"]');
        const editorContainer = document.getElementById('article-content-editor');
        const endpoint = document.querySelector('meta[name="research-suggestions-url"]')?.content;
        if (!form || !researchPanel || !editorContainer || !endpoint || typeof Quill === 'undefined') return;

        injectStyles();
        const quill = Quill.find(editorContainer);
        if (!quill) return;

        const articleId = articleIdFromPath();
        const profileKind = document.getElementById('profile-kind');
        const heading = researchPanel.querySelector('.article-sidebar__heading');
        const box = document.createElement('section');
        box.className = 'research-suggestions';
        box.setAttribute('aria-live', 'polite');
        box.innerHTML = `
            <div class="research-suggestions__head">
                <div><h3><i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> Распознано в тексте</h3>
                <p>Система предлагает исторические данные и связи, но ничего не делает фактом без вашей проверки.</p></div>
                <span class="research-suggestions__state">Ожидание текста</span>
            </div>
            <div class="research-suggestions__list"><p class="research-suggestions__empty">Предложений пока нет.</p></div>`;
        if (heading?.nextSibling) researchPanel.insertBefore(box, heading.nextSibling);
        else researchPanel.prepend(box);

        const list = box.querySelector('.research-suggestions__list');
        const state = box.querySelector('.research-suggestions__state');
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
        let persisted = [];
        let live = [];
        let timer = null;
        let requestSerial = 0;
        let queueSerial = 0;
        let nextAfterId = null;
        let queueTotal = 0;
        let queueToken = null;
        const queueControls = document.createElement('div');
        queueControls.className = 'research-suggestions__head';
        queueControls.style.flexWrap='wrap';
        queueControls.innerHTML = '<label>Состояние <select aria-label="Состояние вопросов"><option value="all">Все нерешённые</option><option value="pending">Ожидают</option><option value="deferred">Отложенные</option></select></label><span class="research-suggestions__state" aria-live="polite"></span><button type="button" class="btn btn-sm btn-outline" hidden>Показать ещё</button>';
        list.after(queueControls);
        const queueFilter = queueControls.querySelector('select');
        const queueCount = queueControls.querySelector('span');
        const queueMore = queueControls.querySelector('button');
        queueControls.hidden = !articleId;
        queueFilter.addEventListener('change', () => loadPersisted(false));
        queueMore.addEventListener('click', () => loadPersisted(false,true));

        function renderQueueControls() {
            queueCount.textContent = `В архиве: ${queueTotal}; показано: ${persisted.length}`;
            queueMore.hidden = nextAfterId === null;
            queueMore.style.display=nextAfterId === null ? 'none' : '';
        }

        function mergedSuggestions() {
            const byFingerprint = new Map();
            (queueFilter.value === 'deferred' ? persisted : [...persisted, ...live]).forEach(item => {
                const key = item.fingerprint || `${item.suggestion_type}:${item.target_key}:${item.evidence_text}`;
                const existing = byFingerprint.get(key);
                if (!existing || (!existing.id && item.id)) byFingerprint.set(key, item);
            });
            return [...byFingerprint.values()].sort((a, b) => (b.confidence || 0) - (a.confidence || 0));
        }

        function labelFor(item) {
            if (item.suggestion_type === 'profile') return PROFILE_LABELS[item.target_key] || 'Поле паспорта';
            if (item.suggestion_type === 'relation') {
                const relation = RELATION_LABELS[item.target_key] || 'Историческая связь';
                return `${relation}: ${item.payload?.target_name || 'сущность'}`;
            }
            if (item.suggestion_type === 'citation') return 'Старая ссылка: проверьте источник';
            return EVENT_LABELS[item.target_key] || 'Историческое событие';
        }

        function showEvidence(evidence) {
            let text = '', offset = 0;
            const editorIndices = [];
            for (const {insert} of quill.getContents().ops) {
                if (typeof insert === 'string') {
                    text += insert;
                    for (let i = 0; i < insert.length; i++) editorIndices.push(offset++);
                } else {
                    offset += 1; // Quill embeds occupy one position but do not appear in getText().
                }
            }
            const haystack = normalizedWithMap(text);
            const needle = normalizedWithMap(evidence || '').normalized;
            if (!needle) return;
            const normalizedIndex = haystack.normalized.indexOf(needle);
            document.querySelector('[data-article-tab="content"]')?.click();
            window.setTimeout(() => {
                if (normalizedIndex >= 0 && haystack.map.length) {
                    const start = editorIndices[haystack.map[normalizedIndex]];
                    const endNormalized = Math.min(normalizedIndex + needle.length - 1, haystack.map.length - 1);
                    const end = editorIndices[haystack.map[endNormalized]] + 1;
                    quill.focus();
                    quill.setSelection(start, Math.max(1, end - start), 'silent');
                } else {
                    quill.focus();
                }
            }, 30);
        }

        async function review(item, action, card) {
            if (!item.id) return;
            const response = await fetch(`${endpoint}/${item.id}`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                credentials: 'same-origin',
                body: JSON.stringify({action, expected_version: item.version,
                    reason: action === 'reopen' ? 'Возвращено к рассмотрению редактором' : undefined})
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
                if (response.status === 409) await loadPersisted(false);
                throw new Error(data.error || `HTTP ${response.status}`);
            }
            const stillVisible = action === 'reopen' && queueFilter.value !== 'deferred';
            if (stillVisible) {
                persisted = persisted.map(row => row.id === item.id ? {...row,status:data.status,version:data.version} : row);
            } else {
                persisted = persisted.filter(row => row.id !== item.id);
                queueTotal = Math.max(0,queueTotal-1);
            }
            live = live.filter(row => row.fingerprint !== item.fingerprint);
            card?.remove();
            renderQueueControls();
            render();
        }

        function applyProfile(item, card) {
            const fieldName = item.payload?.field;
            const value = item.payload?.value;
            const input = fieldName ? form.querySelector(`[name="${CSS.escape(fieldName)}"]`) : null;
            if (!input || value === undefined || value === null) return;
            input.value = String(value);
            input.dispatchEvent(new Event('input', {bubbles: true}));
            input.dispatchEvent(new Event('change', {bubbles: true}));
            card.classList.add('is-applied');
            const button = card.querySelector('[data-apply-profile]');
            if (button) {
                button.disabled = true;
                button.textContent = 'Подставлено — сохраните статью';
            }
        }

        function render() {
            const items = mergedSuggestions();
            list.innerHTML = '';
            if (!items.length) {
                list.innerHTML = '<p class="research-suggestions__empty">В текущем тексте не найдено уверенных структурированных фактов.</p>';
                return;
            }
            items.forEach(item => {
                const card = document.createElement('article');
                card.className = 'research-suggestion';
                const sourceLabel = item.id ? 'сохранённое предложение' : 'текущий текст';
                card.innerHTML = `
                    <div class="research-suggestion__top">
                        <span class="research-suggestion__kind"></span>
                        <span class="research-suggestion__confidence"></span>
                        <span class="research-suggestion__source"></span>
                    </div>
                    <div class="research-suggestion__evidence"></div>
                    <div class="research-suggestion__actions"></div>`;
                card.querySelector('.research-suggestion__kind').textContent = labelFor(item);
                card.querySelector('.research-suggestion__confidence').textContent = `${item.confidence || 0}%`;
                card.querySelector('.research-suggestion__source').textContent = sourceLabel;
                card.querySelector('.research-suggestion__evidence').textContent = item.evidence_text || '';
                if (item.suggestion_type === 'citation' && item.payload?.origin_urls?.length) {
                    const origins = document.createElement('p');
                    origins.className = 'research-suggestion__source';
                    origins.textContent = 'Исходные адреса: ' + item.payload.origin_urls.join(' · ');
                    card.querySelector('.research-suggestion__evidence').after(origins);
                }
                const actions = card.querySelector('.research-suggestion__actions');

                const locate = document.createElement('button');
                locate.type = 'button';
                locate.className = 'btn btn-sm btn-outline';
                locate.textContent = 'Показать в тексте';
                locate.addEventListener('click', () => showEvidence(item.evidence_text));
                actions.appendChild(locate);

                if (item.status === 'deferred') {
                    const reopen = document.createElement('button');
                    reopen.type = 'button'; reopen.className = 'btn btn-sm btn-outline';
                    reopen.textContent = 'Вернуть к рассмотрению';
                    reopen.addEventListener('click', async () => {
                        reopen.disabled = true;
                        try { await review(item,'reopen',card); }
                        catch(error) { reopen.disabled=false; window.alert(error.message); }
                    });
                    actions.appendChild(reopen);
                } else if (item.suggestion_type === 'profile') {
                    const apply = document.createElement('button');
                    apply.type = 'button';
                    apply.className = 'btn btn-sm btn-secondary';
                    apply.dataset.applyProfile = '1';
                    apply.textContent = 'Подставить в поле';
                    apply.addEventListener('click', () => applyProfile(item, card));
                    actions.appendChild(apply);
                } else if (articleId && item.id && item.suggestion_type === 'event') {
                    const accept = document.createElement('button');
                    accept.type = 'button';
                    accept.className = 'btn btn-sm btn-secondary';
                    accept.textContent = 'Принять событие';
                    accept.addEventListener('click', async () => {
                        accept.disabled = true;
                        try { await review(item, 'accept_event', card); }
                        catch (error) { accept.disabled = false; window.alert(error.message); }
                    });
                    actions.appendChild(accept);
                } else if (articleId && item.id && item.suggestion_type === 'relation') {
                    const accept = document.createElement('button');
                    accept.type = 'button';
                    accept.className = 'btn btn-sm btn-secondary';
                    accept.textContent = 'Принять связь';
                    accept.addEventListener('click', async () => {
                        accept.disabled = true;
                        try { await review(item, 'accept_relation', card); }
                        catch (error) { accept.disabled = false; window.alert(error.message); }
                    });
                    actions.appendChild(accept);
                } else if (item.suggestion_type === 'event' || item.suggestion_type === 'relation' || item.suggestion_type === 'citation') {
                    const note = document.createElement('span');
                    note.className = 'research-suggestion__source';
                    note.textContent = item.suggestion_type === 'citation'
                        ? 'Добавьте сноску из подтверждённого источника вручную. Исходная ссылка сохранена.'
                        : articleId ? 'Сохраните изменения, затем обновите распознавание.' : 'Сначала создайте статью, затем предложение можно принять.';
                    actions.appendChild(note);
                }

                if (item.id) {
                    const reject = document.createElement('button');
                    reject.type = 'button';
                    reject.className = 'btn btn-sm btn-outline';
                    reject.textContent = 'Не использовать';
                    reject.addEventListener('click', async () => {
                        reject.disabled = true;
                        try { await review(item, 'reject', card); }
                        catch (error) { reject.disabled = false; window.alert(error.message); }
                    });
                    actions.appendChild(reject);
                }
                list.appendChild(card);
            });
        }

        async function loadPersisted(refresh=true,append=false) {
            if (!articleId || (append && nextAfterId===null)) return;
            const serial=++queueSerial;
            const query=new URLSearchParams({article_id:articleId,legacy:'1',status:queueFilter.value,limit:'100'});
            if (append) query.set('after_id',String(nextAfterId));
            queueMore.disabled=true;
            try {
                const response=await fetch((refresh ? `${endpoint}/refresh/${articleId}` : endpoint)+'?'+query,
                    refresh ? {method:'POST',headers:{'X-CSRFToken':csrf},credentials:'same-origin'} :
                    {credentials:'same-origin'});
                const data=await response.json();
                if (serial!==queueSerial)return;
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                // Другой редактор мог закрыть элемент уже загруженной страницы.
                // Не смешиваем разные поколения списка и явно перечитываем начало.
                if (append && queueToken!==null && data.queue_token!==queueToken) {
                    await loadPersisted(false,false);
                    return;
                }
                queueToken=data.queue_token ?? null;
                const page=data.suggestions || [];
                const rows=new Map((append ? persisted : []).map(item=>[item.id,item]));
                page.forEach(item=>rows.set(item.id,item));
                persisted=[...rows.values()];
                queueTotal=data.total ?? persisted.length;
                nextAfterId=data.next_after_id ?? null;
                renderQueueControls();
                render();
            } catch(error) {
                if(serial===queueSerial) state.textContent='Архивные подсказки недоступны';
            } finally {
                if(serial===queueSerial)queueMore.disabled=false;
            }
        }

        async function analyze() {
            const serial = ++requestSerial;
            const html = quill.root.innerHTML;
            if ((quill.getText() || '').trim().length < 20) {
                live = [];
                state.textContent = 'Недостаточно текста';
                render();
                return;
            }
            state.textContent = 'Анализируем…';
            try {
                const response = await fetch(endpoint, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                    credentials: 'same-origin',
                    body: JSON.stringify({
                        content: html,
                        profile_kind: profileKind?.value || null,
                        article_id: articleId
                    })
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                if (serial !== requestSerial) return;
                live = data.suggestions || [];
                state.textContent = live.length ? `Найдено: ${live.length}` : 'Совпадений нет';
                render();
            } catch (error) {
                if (serial !== requestSerial) return;
                state.textContent = 'Анализ временно недоступен';
            }
        }

        function scheduleAnalysis() {
            window.clearTimeout(timer);
            timer = window.setTimeout(analyze, 1100);
        }

        quill.on('text-change', scheduleAnalysis);
        profileKind?.addEventListener('change', scheduleAnalysis);
        loadPersisted();
        scheduleAnalysis();
    });
})();