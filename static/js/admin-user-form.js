(() => {
    'use strict';

    // До успешной загрузки и при недоступном изображении остаются инициалы.
    document.querySelectorAll('[data-avatar-image]').forEach(image => {
        const updateAvatar = () => {
            image.hidden = !image.complete || image.naturalWidth === 0;
        };
        image.addEventListener('load', updateAvatar);
        image.addEventListener('error', updateAvatar);
        updateAvatar();
    });

    function feedback(field, state, message = '') {
        const node = document.getElementById(field.id + '-feedback');
        if (node) {
            node.dataset.feedbackState = state;
            node.textContent = message;
        }
        if (state === 'error') field.setAttribute('aria-invalid', 'true');
        else field.removeAttribute('aria-invalid');
    }

    function requiredError(field) {
        if (field.required && !field.value.trim()) return 'Заполните обязательное поле.';
        if (field.validity.customError) return field.validationMessage;
        if (!field.validity.valid) return field.validationMessage;
        return '';
    }

    document.querySelectorAll('.user-edit__form').forEach(form => {
        form.addEventListener('invalid', event => {
            const field = event.target;
            if (field.matches('.user-edit__field input, .user-edit__field select')) {
                const message = requiredError(field);
                if (message) feedback(field, 'error', message);
            }
        }, true);
        form.querySelectorAll('.user-edit__field input:not([data-identity-field]), .user-edit__field select').forEach(field => {
            const onChange = () => {
                const message = requiredError(field);
                feedback(field, message ? 'error' : '', message);
            };
            field.addEventListener('input', onChange);
            field.addEventListener('change', onChange);
            field.addEventListener('blur', onChange);
        });
    });

    document.querySelectorAll('[data-user-identity-form]').forEach(form => {
        const url = form.dataset.checkUrl;
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
        form.querySelectorAll('[data-identity-field]').forEach(field => {
            let timer;
            let controller;
            let generation = 0;
            let checkedValue;

            async function check(value, version) {
                if (version !== generation || field.value !== value) return;
                controller = new AbortController();
                const signal = controller.signal;
                try {
                    const response = await fetch(url, {
                        method: 'POST',
                        credentials: 'same-origin',
                        cache: 'no-store',
                        redirect: 'error',
                        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                        body: JSON.stringify({field: field.dataset.identityField, value}),
                        signal,
                    });
                    if (version !== generation || field.value !== value || signal.aborted) return;
                    if (response.status === 429) {
                        feedback(field, 'notice', 'Слишком много проверок. Повторите позже или сохраните форму.');
                        return;
                    }
                    if (!response.ok && response.status !== 422) throw new Error('Проверка недоступна');
                    const result = await response.json();
                    if (version !== generation || field.value !== value || signal.aborted) return;
                    if (response.ok && result.state === 'available') {
                        feedback(field, 'success', 'Свободно');
                        checkedValue = value;
                    } else if (response.ok && result.state === 'occupied') {
                        feedback(field, 'error', 'Уже занято');
                        checkedValue = value;
                    } else if (response.status === 422 && result.state === 'invalid') {
                        feedback(field, 'error', result.message || 'Проверьте значение.');
                        checkedValue = value;
                    } else {
                        throw new Error('Проверка недоступна');
                    }
                } catch (_error) {
                    if (version !== generation || field.value !== value || signal.aborted) return;
                    feedback(field, 'notice', 'Не удалось проверить. Сервер проверит значение при сохранении.');
                }
            }

            function schedule(immediate = false) {
                clearTimeout(timer);
                controller?.abort();
                const version = ++generation;
                const value = field.value;
                const localError = requiredError(field);
                if (localError) {
                    checkedValue = undefined;
                    feedback(field, 'error', localError);
                    return;
                }
                if (value === checkedValue) return;
                checkedValue = undefined;
                if (!url || !csrf) {
                    feedback(field, 'notice', 'Не удалось проверить. Сервер проверит значение при сохранении.');
                    return;
                }
                feedback(field, 'pending', 'Проверяем…');
                if (immediate) check(value, version);
                else timer = setTimeout(() => check(value, version), 350);
            }

            field.addEventListener('input', () => schedule());
            field.addEventListener('blur', () => schedule(true));
            // Подсказка не резервирует значение и не блокирует обычное
            // сохранение. Серверная транзакционная проверка авторитетна.
        });
    });

    document.querySelectorAll('[data-password-widget]').forEach(widget => {
        const password = widget.querySelector('input[name="password"]');
        const confirmation = widget.querySelector('input[name="confirm_password"]');
        const generate = widget.querySelector('[data-password-generate]');
        const show = widget.querySelector('[data-password-show]');
        const status = widget.querySelector('[data-password-status]');
        const strength = widget.querySelector('[data-password-strength]');
        const strengthBar = widget.querySelector('[data-password-strength-bar]');
        const strengthText = widget.querySelector('[data-password-strength-text]');
        if (!password || !confirmation || !generate || !show || !status || !strength || !strengthBar || !strengthText) return;

        function updateStrength(value) {
            // Локальная ориентировочная эвристика, а не новая политика
            // паролей: не передаём значение наружу и не блокируем сохранение.
            const characters = Array.from(value);
            const length = characters.length;
            let level = 0;
            let label = '';
            if (length) {
                const types = [/\p{Ll}/u, /\p{Lu}/u, /\p{N}/u, /[^\p{L}\p{N}\s]/u]
                    .filter(pattern => pattern.test(value)).length;
                const unique = new Set(characters).size;
                if (length < 8 || !value.trim()) {
                    level = 1;
                    label = 'Недостаточная длина';
                } else if (unique < 4) {
                    level = 2;
                    label = 'Низкая';
                } else if ((length >= 12 && types >= 3) || (length >= 16 && types >= 2)) {
                    level = 4;
                    label = 'Выше базовой';
                } else if ((length >= 10 && types >= 2) || length >= 12) {
                    level = 3;
                    label = 'Средняя';
                } else {
                    level = 2;
                    label = 'Низкая';
                }
            }
            strength.hidden = level === 0;
            strength.dataset.strengthLevel = String(level);
            strengthBar.value = level;
            const message = label ? 'Надёжность (оценка): ' + label : '';
            if (strengthText.textContent !== message) strengthText.textContent = message;
        }

        function compare() {
            const mismatch = confirmation.value && confirmation.value !== password.value;
            confirmation.setCustomValidity(mismatch ? 'Пароли должны совпадать' : '');
            if (mismatch) feedback(confirmation, 'error', 'Пароли должны совпадать');
            else if (confirmation.value) feedback(confirmation, '', '');
        }
        function reveal(visible) {
            password.type = confirmation.type = visible ? 'text' : 'password';
            show.setAttribute('aria-pressed', String(visible));
            const label = visible ? 'Скрыть пароль' : 'Показать пароль';
            show.setAttribute('aria-label', label);
            show.title = label;
        }
        function onPasswordInput() {
            if (!generate.disabled) status.textContent = '';
            compare();
        }
        password.addEventListener('input', () => {
            onPasswordInput();
            updateStrength(password.value);
        });
        confirmation.addEventListener('input', onPasswordInput);
        widget.dataset.passwordReady = '';
        show.hidden = false;
        show.addEventListener('click', () => reveal(password.type === 'password'));
        generate.hidden = false;
        if (!globalThis.crypto?.getRandomValues) {
            generate.disabled = true;
            status.textContent = 'Генератор недоступен. Введите пароль вручную.';
        } else {
            generate.addEventListener('click', () => {
                // Ровно 64 допустимых символа: без смещения при выборе
                // из равномерных байтов браузерного CSPRNG.
                const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
                try {
                    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(10));
                    const value = Array.from(bytes, byte => alphabet[byte & 63]).join('');
                    password.value = confirmation.value = value;
                    password.dispatchEvent(new Event('input', {bubbles: true}));
                    confirmation.dispatchEvent(new Event('input', {bubbles: true}));
                    reveal(false);
                    // Для случайного сгенерированного пароля вместо
                    // эвристики ручного ввода оставляем подсказку генератора.
                    updateStrength('');
                    status.textContent = 'Временный пароль создан. Для просмотра нажмите «Показать пароль».';
                } catch (_error) {
                    status.textContent = 'Генератор недоступен. Введите пароль вручную.';
                }
            });
        }
    });

    document.querySelectorAll('[data-church-fields]').forEach(group => {
        const checkbox = group.querySelector('input[type="checkbox"]');
        const select = group.querySelector('[data-church-rank]');
        if (!checkbox || !select) return;
        const options = [...select.querySelectorAll('option[data-rank-kind]')];
        function update() {
            const previous = select.value;
            const kind = checkbox.checked ? 'monk' : 'non-monk';
            const allowed = options.filter(option => option.dataset.rankKind === kind);
            select.replaceChildren(...allowed.map(option => option.cloneNode(true)));
            if (allowed.some(option => option.value === previous)) select.value = previous;
            else select.selectedIndex = 0;
            select.required = checkbox.checked;
            const marker = select.closest('.user-edit__field')?.querySelector('[data-required-marker]');
            if (marker) marker.hidden = !checkbox.checked;
        }
        update();
        checkbox.addEventListener('change', () => {
            update();
            const message = requiredError(select);
            feedback(select, message ? 'error' : '', message);
        });
    });
})();
