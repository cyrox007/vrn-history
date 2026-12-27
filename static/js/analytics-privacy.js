/* A18. Preferences are boolean local choices; there is no visitor identifier. */
(() => {
    'use strict';
    const panel = document.getElementById('analytics-preferences');
    if (!panel) return;
    const first = document.getElementById('analytics-first-party');
    const external = document.getElementById('analytics-yandex');
    const status = document.getElementById('analytics-status');
    const key = 'vrn-analytics-consent-v1';
    const disabledInTab = 'vrn-analytics-disabled';
    const marker = document.getElementById('article-analytics');
    const privacyRequested = () =>
        navigator.globalPrivacyControl === true ||
        navigator.doNotTrack === '1' || window.doNotTrack === '1';
    const defaultChoice = () => ({first: false, external: false});
    function readChoice() {
        try {
            if (sessionStorage.getItem(disabledInTab) === '1') return defaultChoice();
            const value = JSON.parse(localStorage.getItem(key) || 'null');
            if (value && typeof value.first === 'boolean' && typeof value.external === 'boolean') {
                return {first: value.first, external: value.external};
            }
        } catch { /* Optional storage may be unavailable. */ }
        return defaultChoice();
    }
    let choice = readChoice();
    let tracking = null;
    let externalLoaded = false;

    function syncControls() {
        if (first) first.checked = choice.first && !privacyRequested();
        if (external) external.checked = choice.external && !privacyRequested();
        if (privacyRequested()) {
            if (first) first.disabled = true;
            if (external) external.disabled = true;
            status.textContent = 'Браузер запросил отключение статистики; необязательные измерения не выполняются.';
        }
    }

    function firstAllowed() {
        return !privacyRequested() && panel.dataset.firstParty === '1' && choice.first && !!marker;
    }

    function scrollPercent() {
        const height = document.documentElement.scrollHeight - window.innerHeight;
        return height <= 0 ? 100 : Math.min(100, Math.max(0, Math.round(window.scrollY * 100 / height)));
    }

    function viewportType() {
        return window.innerWidth < 768 ? 'mobile' : window.innerWidth < 1024 ? 'tablet' : 'desktop';
    }

    function newEventNonce() {
        if (!window.crypto || !window.crypto.getRandomValues) return null;
        return Array.from(window.crypto.getRandomValues(new Uint8Array(16)), value =>
            value.toString(16).padStart(2, '0')).join('');
    }

    function startFirstParty() {
        if (!firstAllowed() || tracking) return;
        const id = Number(marker.dataset.articleId);
        const nonce = newEventNonce();
        if (!Number.isSafeInteger(id) || id < 1 || !nonce || !marker.dataset.endpoint.startsWith('/')) return;
        tracking = {
            articleId: id, nonce, deviceType: viewportType(), scroll: scrollPercent(),
            elapsed: 0, visibleSince: document.visibilityState === 'visible' ? performance.now() : null
        };
    }

    function updateVisibleTime() {
        if (!tracking) return;
        const now = performance.now();
        if (tracking.visibleSince !== null) tracking.elapsed += Math.max(0, now - tracking.visibleSince);
        tracking.visibleSince = document.visibilityState === 'visible' ? now : null;
    }

    document.addEventListener('visibilitychange', updateVisibleTime);
    window.addEventListener('scroll', () => {
        if (tracking && firstAllowed()) tracking.scroll = Math.max(tracking.scroll, scrollPercent());
    }, {passive: true});

    window.addEventListener('pagehide', () => {
        // Forget the one page event immediately; bfcache recovery gets a new
        // unlinkable event only if the browser still explicitly opted in.
        if (!tracking || !firstAllowed()) {
            tracking = null;
            return;
        }
        updateVisibleTime();
        const event = tracking;
        tracking = null;
        const payload = {
            article_id: event.articleId,
            duration: Math.min(1800, Math.floor(event.elapsed / 1000)),
            scroll_depth: Math.max(event.scroll, scrollPercent()),
            device_type: event.deviceType,
            event_nonce: event.nonce
        };
        // No Flask session cookies, no full page referrer, no local retry queue.
        fetch(marker.dataset.endpoint, {
            method: 'POST', credentials: 'omit', referrerPolicy: 'no-referrer',
            headers: {'Content-Type': 'application/json', 'X-Analytics-Consent': 'first-party-v1'},
            body: JSON.stringify(payload), keepalive: true
        }).catch(() => {});
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) {
            choice = readChoice();
            syncControls();
            if (externalLoaded && (!choice.external || privacyRequested())) {location.reload(); return;}
            startFirstParty();
            startExternal();
        }
    });

    function startExternal() {
        const counter = panel.dataset.yandexCounter;
        if (externalLoaded || privacyRequested() || !choice.external ||
            panel.dataset.yandexAllowed !== '1' || location.protocol !== 'https:' ||
            location.search || location.hash || !/^[1-9][0-9]{0,11}$/.test(counter)) return;
        externalLoaded = true;
        // An external service naturally sees a connection and may use its own
        // cookies; separate explicit permission and operator flag are required.
        window.ym = window.ym || function () {(window.ym.a = window.ym.a || []).push(arguments);};
        window.ym.l = Date.now();
        window.ym(Number(counter), 'init', {
            webvisor: false, clickmap: false, trackLinks: false,
            accurateTrackBounce: false, ecommerce: false
        });
        const script = document.createElement('script');
        script.async = true;
        script.referrerPolicy = 'no-referrer';
        script.src = 'https://mc.yandex.ru/metrika/tag.js?id=' + counter;
        document.head.append(script);
    }

    function applyChoice(next) {
        const wasExternal = externalLoaded;
        choice = privacyRequested() ? defaultChoice() : next;
        try {
            localStorage.setItem(key, JSON.stringify(choice));
            try {sessionStorage.removeItem(disabledInTab);} catch { /* Optional guard only. */ }
        } catch {
            choice = defaultChoice();
            tracking = null;
            // Revocation must not reload an older stored grant after a quota
            // or write error. Remove it; keep an additional non-identifying
            // negative preference in this tab when possible.
            try {localStorage.removeItem(key);} catch { /* Read may be forbidden too. */ }
            try {sessionStorage.setItem(disabledInTab, '1');} catch { /* No storage. */ }
            syncControls();
            status.textContent = 'Не удалось сохранить выбор. Необязательная статистика отключена.';
            if (wasExternal) location.reload();
            return;
        }
        if (!firstAllowed()) tracking = null;
        syncControls();
        if (!privacyRequested()) status.textContent = 'Выбор сохранён. Разрешения можно изменить в любой момент.';
        // Removing the tag alone cannot stop its already-running code. Reload
        // the document only when an actively loaded external tag is withdrawn.
        if (wasExternal && !choice.external) {
            location.reload();
            return;
        }
        startFirstParty();
        startExternal();
    }

    document.getElementById('analytics-save').addEventListener('click', () =>
        applyChoice({first: !!first?.checked, external: !!external?.checked}));
    document.getElementById('analytics-reject').addEventListener('click', () => applyChoice(defaultChoice()));
    window.addEventListener('storage', event => {
        if (event.key !== key && event.key !== null) return;
        const previousExternal = externalLoaded;
        choice = readChoice();
        if (!firstAllowed()) tracking = null;
        syncControls();
        if (previousExternal && (!choice.external || privacyRequested())) {
            location.reload();
            return;
        }
        startFirstParty();
        startExternal();
    });

    syncControls();
    startFirstParty();
    startExternal();
})();
