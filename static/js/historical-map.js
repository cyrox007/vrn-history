(() => {
    const container = document.getElementById('historical-map');
    const dataNode = document.getElementById('historical-map-data');
    const status = document.getElementById('historical-map-status');
    const fallback = document.getElementById('historical-map-fallback');
    const controls = document.querySelector('.historical-map-controls');
    if (!container || !dataNode) return;

    if (typeof window.L === 'undefined') {
        container.hidden = true;
        if (controls) controls.hidden = true;
        if (status) {
            status.textContent = 'Интерактивная карта временно недоступна. Ниже показан список объектов.';
        }
        return;
    }

    let points = [];
    try {
        points = JSON.parse(dataNode.textContent || '[]');
    } catch (error) {
        console.error('Не удалось прочитать данные исторической карты', error);
        container.hidden = true;
        if (controls) controls.hidden = true;
        if (status) {
            status.textContent = 'Интерактивная карта временно недоступна. Ниже показан список объектов.';
        }
        return;
    }
    if (!Array.isArray(points) || !points.length) return;

    const map = window.L.map(container, {
        scrollWheelZoom: false,
        zoomControl: true,
    });
    window.L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19,
        attribution: '&copy; OpenStreetMap contributors',
    }).addTo(map);

    const markers = [];
    const markerByEntityId = new Map();
    const yearFrom = document.getElementById('historical-map-year-from');
    const yearTo = document.getElementById('historical-map-year-to');
    const kindInputs = [...document.querySelectorAll('[data-map-kind]')];

    const popupFor = point => {
        const root = document.createElement('div');
        root.className = 'historical-map-popup';

        const kind = document.createElement('p');
        kind.className = 'historical-map-popup__kind';
        kind.textContent = point.kind === 'church' ? 'Храм' : 'Место';
        root.appendChild(kind);

        const title = document.createElement('h3');
        title.className = 'historical-map-popup__title';
        title.textContent = point.name;
        root.appendChild(title);

        if (point.label) {
            const label = document.createElement('p');
            label.className = 'historical-map-popup__meta';
            label.textContent = point.label;
            root.appendChild(label);
        }

        if (point.event_count || (point.years || []).length) {
            const meta = document.createElement('p');
            meta.className = 'historical-map-popup__meta';
            const years = point.years || [];
            const period = years.length === 1 ? `${years[0]}` : years.length > 1 ? `${years[0]}–${years[years.length - 1]}` : '';
            const events = point.event_count ? `событий: ${point.event_count}` : '';
            meta.textContent = [period, events].filter(Boolean).join(' · ');
            root.appendChild(meta);
        }

        if (point.url) {
            const link = document.createElement('a');
            link.className = 'historical-map-popup__link';
            link.href = point.url;
            link.textContent = 'Открыть карточку';
            root.appendChild(link);
        }
        return root;
    };

    points.forEach(point => {
        const marker = window.L.marker([point.latitude, point.longitude]);
        marker.bindPopup(popupFor(point));
        markers.push({ point, marker, visible: false });
        markerByEntityId.set(String(point.id), marker);
    });

    const numberOrNull = input => {
        const raw = (input?.value || '').trim();
        if (!raw) return null;
        const value = Number.parseInt(raw, 10);
        return Number.isFinite(value) ? value : null;
    };

    const yearMatches = (point, from, to) => {
        const years = Array.isArray(point.years) ? point.years : [];
        if (from === null && to === null) return true;
        if (!years.length) return false;
        return years.some(year => (from === null || year >= from) && (to === null || year <= to));
    };

    const fitVisible = () => {
        const visible = markers.filter(item => item.visible).map(item => item.marker.getLatLng());
        if (!visible.length) return;
        if (visible.length === 1) {
            map.setView(visible[0], 13);
        } else {
            map.fitBounds(window.L.latLngBounds(visible), { padding: [28, 28], maxZoom: 13 });
        }
    };

    const applyFilters = ({ refit = false } = {}) => {
        const enabledKinds = new Set(kindInputs.filter(input => input.checked).map(input => input.dataset.mapKind));
        const from = numberOrNull(yearFrom);
        const to = numberOrNull(yearTo);
        let visibleCount = 0;

        markers.forEach(item => {
            const shouldShow = enabledKinds.has(item.point.kind) && yearMatches(item.point, from, to);
            if (shouldShow && !item.visible) {
                item.marker.addTo(map);
                item.visible = true;
            } else if (!shouldShow && item.visible) {
                item.marker.removeFrom(map);
                item.visible = false;
            }
            if (shouldShow) visibleCount += 1;
        });

        if (status) {
            status.textContent = visibleCount === markers.length
                ? `Показано объектов: ${visibleCount}`
                : `По фильтру показано объектов: ${visibleCount} из ${markers.length}`;
        }
        if (refit && visibleCount) fitVisible();
    };

    kindInputs.forEach(input => input.addEventListener('change', () => applyFilters({ refit: true })));
    yearFrom?.addEventListener('input', () => applyFilters({ refit: true }));
    yearTo?.addEventListener('input', () => applyFilters({ refit: true }));
    document.getElementById('historical-map-reset')?.addEventListener('click', () => {
        kindInputs.forEach(input => { input.checked = true; });
        if (yearFrom) yearFrom.value = '';
        if (yearTo) yearTo.value = '';
        applyFilters({ refit: true });
    });

    applyFilters({ refit: true });
    if (fallback) fallback.hidden = true;

    const hashMatch = window.location.hash.match(/^#entity-(\d+)$/);
    if (hashMatch) {
        const marker = markerByEntityId.get(hashMatch[1]);
        if (marker) {
            map.setView(marker.getLatLng(), 14);
            marker.openPopup();
        }
    }
})();
