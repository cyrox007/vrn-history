(() => {
    const container = document.getElementById('historical-map');
    const dataNode = document.getElementById('historical-map-data');
    const status = document.getElementById('historical-map-status');
    const kindInputs = [...document.querySelectorAll('[data-map-kind]')];
    const filterList=()=>{
        const enabled=new Set(kindInputs.filter(input=>input.checked).map(input=>input.dataset.mapKind));
        document.querySelectorAll('[data-observation-kind]').forEach(node=>{node.hidden=!enabled.has(node.dataset.observationKind);});
        return enabled;
    };
    kindInputs.forEach(input=>{input.disabled=false;input.addEventListener('change',filterList);});
    if (!container || !dataNode) return;

    if (typeof window.L === 'undefined') {
        container.hidden = true;
        // Server-side year filter remains available.
        if (status) {
            status.textContent = 'Интерактивная карта временно недоступна. Ниже показан список объектов.';
        }
        return;
    }

    let points = [];
    let boundaries = [];
    let overlays = [];
    try {
        points = JSON.parse(dataNode.textContent || '[]');
        boundaries = JSON.parse(document.getElementById('historical-boundary-data')?.textContent || '[]');
        overlays = JSON.parse(document.getElementById('historical-overlay-data')?.textContent || '[]');
    } catch (error) {
        console.error('Не удалось прочитать данные исторической карты', error);
        container.hidden = true;
        // Server-side year filter remains available.
        if (status) {
            status.textContent = 'Интерактивная карта временно недоступна. Ниже показан список объектов.';
        }
        return;
    }
    if (!Array.isArray(points) || !Array.isArray(boundaries) || !Array.isArray(overlays) || (!points.length && !boundaries.length && !overlays.length)) return;

    const map = window.L.map(container, {
        scrollWheelZoom: false,
        zoomControl: true,
    });
    // The Leaflet logo/prefix is optional; the map-data attribution is not.
    map.attributionControl.setPrefix(false);
    window.L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
    }).addTo(map);

    const overlayToggle=document.getElementById('historical-overlay-toggle');
    const overlaySelect=document.getElementById('historical-overlay-select');
    const opacityInput=document.getElementById('historical-overlay-opacity');
    const opacityValue=document.getElementById('historical-overlay-opacity-value');
    const overlayStatus=document.getElementById('historical-overlay-status');
    let activeOverlay=null;
    const opacity=()=>Number(opacityInput.value)/100;
    const removeOverlay=()=>{if(activeOverlay){activeOverlay.removeFrom(map);activeOverlay=null;}};
    const showOverlay=()=>{
        removeOverlay();
        if(!overlayToggle.checked){overlayStatus.textContent='Исторический слой скрыт; показана современная подложка.';return;}
        const entry=overlays.find(layer=>layer.id===overlaySelect.value);
        if(!entry)return;
        const bounds=window.L.latLngBounds(entry.bounds);
        const layer=window.L.imageOverlay(entry.image_url,bounds,{opacity:opacity(),interactive:false,
            alt:(entry.crop?'Фрагмент исторической карты: ':'Историческая карта: ')+entry.label});
        activeOverlay=layer;
        layer.on('error',()=>{
            if(activeOverlay!==layer)return;
            removeOverlay();overlayToggle.checked=false;
            overlayStatus.textContent='Слой недоступен или отозван. Проверьте актуальность страницы; исторический оригинал доступен только при действующем разрешении.';
        });
        layer.on('load',()=>{
            if(activeOverlay===layer)overlayStatus.textContent=entry.label+' · '+entry.period+(entry.crop?' · фрагмент '+entry.crop.width+' × '+entry.crop.height+' px':'')+' · заявленная погрешность '+entry.uncertainty+' м; контрольный остаток '+entry.residual+' м. Источник указан в свидетельствах ниже.';
        });
        overlayStatus.textContent='Загрузка проверенного изображения…';
        layer.addTo(map);
        map.fitBounds(bounds,{padding:[28,28],maxZoom:13});
    };
    if(overlays.length&&overlayToggle&&overlaySelect&&opacityInput&&opacityValue&&overlayStatus){
        for(const node of [overlayToggle,overlaySelect,opacityInput])node.disabled=false;
        overlayToggle.addEventListener('change',showOverlay);
        overlaySelect.addEventListener('change',()=>{if(overlayToggle.checked)showOverlay();});
        opacityInput.addEventListener('input',()=>{
            opacityValue.textContent=opacityInput.value+'%';
            activeOverlay?.setOpacity(opacity());
        });
    }

    const markers = [];
    const markerByEntityId = new Map();
    const popupFor = point => {
        const root = document.createElement('div');
        root.className = 'historical-map-popup';

        const kind = document.createElement('p');
        kind.className = 'historical-map-popup__kind';
        kind.textContent = point.observation_kind || (point.kind === 'church' ? 'Храм' : 'Место');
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

        if (point.legacy || point.period) {
            const meta=document.createElement('p');meta.className='historical-map-popup__meta';
            meta.textContent=point.legacy?'Прежняя недатированная точка':point.period+' · '+point.precision;
            root.appendChild(meta);
        }
        if(point.source_url){
            const source=document.createElement('a');source.href=point.source_url;source.textContent=point.source;root.appendChild(source);
        }
        for(const [label,sources] of [['Источники события',point.sources],['Местоположение',point.geo_sources]]){
            if(!sources?.length)continue;
            const paragraph=document.createElement('p');paragraph.className='historical-map-popup__meta';
            paragraph.textContent=label+': ';
            sources.forEach((source,index)=>{if(index)paragraph.append('; ');const link=document.createElement('a');link.href=source.url;link.textContent=source.text;paragraph.append(link);});
            root.appendChild(paragraph);
        }
        if (point.legacy && (point.event_count || (point.years || []).length)) {
            const meta = document.createElement('p');
            meta.className = 'historical-map-popup__meta';
            const years = point.years || [];
            const period = years.length === 1 ? `${years[0]}` : years.length > 1 ? `${years[0]}–${years[years.length - 1]}` : '';
            const events = point.event_count ? `событий: ${point.event_count}` : '';
            meta.textContent = [period ? 'Даты связанных сведений: '+period : '', events].filter(Boolean).join(' · ');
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

    const popupOptions={autoPanPaddingTopLeft:[10,84],autoPanPaddingBottomRight:[10,20],maxWidth:Math.min(300,container.clientWidth-34)};
    points.forEach(point => {
        const marker = window.L.marker([point.latitude, point.longitude],{title:point.label||point.name,alt:point.label||point.name,icon:window.L.divIcon({className:point.legacy?'historical-map-marker historical-map-marker--legacy':'historical-map-marker',iconSize:[18,18],iconAnchor:[9,9]})});
        marker.bindPopup(popupFor(point),popupOptions);
        markers.push({ point, marker, visible: false });
        if(point.legacy)markerByEntityId.set(String(point.id), marker);
        else if(!markerByEntityId.has(String(point.entity_id)))markerByEntityId.set(String(point.entity_id),marker);
    });

    const lines=boundaries.map(point=>({
        point, marker:window.L.polyline(point.vertices,{color:'#8d4f59',weight:3,dashArray:point.precision==='Приблизительная'?'6 6':null}).bindPopup(popupFor(point),popupOptions),visible:false
    }));
    const all=[...markers,...lines];
    const fitVisible = () => {
        const visible=all.filter(item=>item.visible).flatMap(item=>item.point.vertices||[item.marker.getLatLng()]);
        if(!visible.length)return;
        if(visible.length===1)map.setView(visible[0],13);
        else map.fitBounds(window.L.latLngBounds(visible),{padding:[28,28],maxZoom:13});
    };

    const applyFilters = ({ refit = false } = {}) => {
        const enabledKinds = filterList();
        let visibleCount = 0;

        all.forEach(item => {
            const shouldShow = enabledKinds.has(item.point.kind);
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
            status.textContent = visibleCount === all.length
                ? `Показано объектов: ${visibleCount}`
                : `По фильтру показано объектов: ${visibleCount} из ${all.length}`;
        }
        if (refit && visibleCount) fitVisible();
    };

    kindInputs.forEach(input => input.addEventListener('change', () => applyFilters({ refit: true })));
    applyFilters({ refit: true });
    if(!points.length&&!boundaries.length&&overlays.length)map.fitBounds(window.L.latLngBounds(overlays[0].bounds),{padding:[28,28],maxZoom:13});
    // Keep the text list visible for keyboard and assistive technologies even when Leaflet loads.

    const hashMatch = window.location.hash.match(/^#entity-(\d+)$/);
    if (hashMatch) {
        const marker = markerByEntityId.get(hashMatch[1]);
        if (marker) {
            map.setView(marker.getLatLng(), 14);
            marker.openPopup();
        }
    }
})();
