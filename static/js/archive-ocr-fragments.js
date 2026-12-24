(() => {
    'use strict';
    const root = document.querySelector('[data-ocr-page]');
    if (!root) return;
    const frame = root.querySelector('[data-ocr-preview]');
    const image = root.querySelector('[data-ocr-image]');
    const overlay = root.querySelector('[data-ocr-overlay]');
    if (!frame || !image || !overlay) return;
    const imageWidth = Number(frame.dataset.width), imageHeight = Number(frame.dataset.height);
    function valid(box) {
        return box.every(Number.isInteger) && box[0] >= 0 && box[1] >= 0 && box[2] > 0 && box[3] > 0 &&
            box[0] + box[2] <= imageWidth && box[1] + box[3] <= imageHeight;
    }
    function highlight(box) {
        overlay.hidden = !valid(box);
        if (overlay.hidden) return;
        const [x,y,w,h] = box;
        Object.assign(overlay.style,{left:`${100*x/imageWidth}%`,top:`${100*y/imageHeight}%`,width:`${100*w/imageWidth}%`,height:`${100*h/imageHeight}%`});
    }
    root.querySelectorAll('[data-ocr-show]').forEach(button => {
        button.hidden = false;
        button.addEventListener('click', () => {
            highlight(['x','y','w','h'].map(k => Number(button.dataset[k])));
            frame.scrollIntoView({block:'nearest'});
        });
    });
    // HTML textarea normalizes line endings; explicit JSON value also preserves an initial newline.
    const source = root.querySelector('[data-ocr-source]');
    if (source) source.value = JSON.parse(root.querySelector('[data-ocr-source-json]').textContent);
    const form = root.querySelector('[data-ocr-fragment-form]');
    if (!form) return;
    const keys = ['x','y','width','height'];
    const fields = keys.map(k => form.elements.namedItem(k));
    const quote = form.elements.namedItem('quote'), start = form.elements.namedItem('start'), occurrence = form.elements.namedItem('occurrence');
    const message = root.querySelector('[data-ocr-message]');
    const arm = root.querySelector('[data-ocr-arm]');
    const copy = root.querySelector('[data-ocr-quote-copy]');
    fields.forEach(field => field.addEventListener('input', () => highlight(fields.map(f => f.value === '' ? NaN : Number(f.value)))));
    quote.addEventListener('input', () => {start.value = '';});
    occurrence.addEventListener('input', () => {start.value = '';});
    copy.hidden = false;
    copy.addEventListener('click', () => {
        const a = source.selectionStart, b = source.selectionEnd;
        if (a === b) {message.textContent = 'Сначала выделите нужные слова в проверенном тексте.';return;}
        // JS offsets use UTF-16; server validates Unicode code points in the LF view.
        const selected = source.value.slice(a,b);
        if (Array.from(selected).length > 5000) {message.textContent='Выберите фрагмент до 5000 символов.';return;}
        quote.value = selected; start.value = String(Array.from(source.value.slice(0,a)).length); occurrence.value = '';
        message.textContent = 'Точное место текста выбрано.';
    });
    let armed = false, drawing = null;
    arm.hidden = false;
    function selectionMode(enabled) {
        armed = enabled; frame.classList.toggle('is-selecting',enabled); arm.setAttribute('aria-pressed',String(enabled));
        arm.textContent = enabled ? 'Отменить выделение' : 'Выделить область на скане';
    }
    arm.addEventListener('click', () => {drawing = null;selectionMode(!armed);});
    function pixel(event) {
        const r = image.getBoundingClientRect();
        if (!r.width || !r.height) return null;
        return [Math.max(0,Math.min(imageWidth,(event.clientX-r.left)*imageWidth/r.width)),
                Math.max(0,Math.min(imageHeight,(event.clientY-r.top)*imageHeight/r.height))];
    }
    function rectangle(a,b) {
        const x = Math.floor(Math.min(a[0],b[0])), y = Math.floor(Math.min(a[1],b[1]));
        return [x,y,Math.ceil(Math.max(a[0],b[0]))-x,Math.ceil(Math.max(a[1],b[1]))-y];
    }
    frame.addEventListener('pointerdown', event => {
        if (!armed || !event.isPrimary || (event.pointerType === 'mouse' && event.button !== 0)) return;
        const a = pixel(event); if (!a) return;
        event.preventDefault();drawing={id:event.pointerId,a};frame.setPointerCapture(event.pointerId);
    });
    frame.addEventListener('pointermove', event => {
        if (!drawing || drawing.id !== event.pointerId) return;
        const b = pixel(event); if (b) highlight(rectangle(drawing.a,b));
    });
    frame.addEventListener('pointerup', event => {
        if (!drawing || drawing.id !== event.pointerId) return;
        const b = pixel(event), box = b ? rectangle(drawing.a,b) : [];
        drawing = null;selectionMode(false);
        if (!valid(box)) {message.textContent='Область не выбрана. Попробуйте снова.'; return;}
        fields.forEach((f,i) => {f.value=String(box[i]);});highlight(box);
        message.textContent='Область оригинальных пикселей выбрана.';
    });
    frame.addEventListener('pointercancel', () => {drawing=null;selectionMode(false);});
})();
