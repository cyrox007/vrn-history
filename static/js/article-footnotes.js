/* Quill 2.0.3 article citation embed, backed by the existing source rows. */
window.initArticleFootnotes = function (Quill, form) {
    const Embed = Quill.import('blots/embed');
    const Delta = Quill.import('delta');
    const valid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
    const selector = 'sup.ql-article-footnote[data-citation-key]';
    class Footnote extends Embed {
        static create(key) {
            const node = super.create();
            node.dataset.citationKey = key;
            node.textContent = '[]';
            return node;
        }
        static value(node) { return node.dataset.citationKey; }
    }
    Footnote.blotName = 'articleFootnote';
    Footnote.tagName = 'SUP';
    Footnote.className = 'ql-article-footnote';
    Quill.register(Footnote);

    const dialog = form.querySelector('#article-footnote-dialog');
    const choices = dialog.querySelector('[name="footnote_choice"]');
    const fields = Object.fromEntries([...dialog.querySelectorAll('[data-footnote-field]')]
        .map(field => [field.dataset.footnoteField, field]));
    const allRows = () => [...form.querySelectorAll('#source-rows > .research-source-row')];
    const field = (row, name) => row.querySelector('[name="source_' + name + '"]');
    const findRow = key => key ? allRows().find(row => field(row, 'citation_key').value === key) : undefined;
    const newKey = () => {
        if (crypto.randomUUID) return crypto.randomUUID();
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        bytes[6] = 0x40 | (bytes[6] & 15);
        bytes[8] = 0x80 | (bytes[8] & 63);
        const hex = [...bytes].map(value => value.toString(16).padStart(2, '0')).join('');
        return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
    };
    let editor, range, editing, changedEditor, loading = false;
    const untouched = new WeakMap();
    const markerNodes = quill => [...quill.root.querySelectorAll(selector)];
    const open = (quill, index = null) => {
        editor = quill;
        range = quill.getSelection() || editor.lastRange || { index: editor.getLength() - 1, length: 0 };
        editing = index !== null;
        if (editing) range = { index, length: 1 };
        choices.replaceChildren(new Option('Новый источник', ''));
        allRows().forEach(row => {
            const name = field(row, 'title').value || field(row, 'publication').value || field(row, 'archive_code').value;
            if (!name) return;
            const key = field(row, 'citation_key');
            if (!valid.test(key.value)) key.value = newKey();
            choices.add(new Option([name, field(row, 'pages').value].filter(Boolean).join(' · '), key.value));
        });
        choices.value = editing ? editor.getContents(index, 1).ops[0].insert.articleFootnote : '';
        dialog.querySelector('[data-footnote-delete]').hidden = !editing;
        dialog.querySelector('input[data-footnote-duplicate]').checked = false;
        changedEditor = false;
        updateFields();
        dialog.showModal();
        choices.focus();
    };
    function updateFields() {
        const row = findRow(choices.value);
        dialog.querySelector('input[data-footnote-duplicate]').closest('label').hidden = !row;
        dialog.querySelector('[data-footnote-title]').hidden = Boolean(row);
        dialog.querySelector('[data-footnote-error]').hidden = true;
        fields.title.removeAttribute('aria-invalid');
        for (const [name, input] of Object.entries(fields)) input.value = row ? field(row, name).value : '';
    }
    choices.addEventListener('change', updateFields);
    dialog.querySelector('[data-footnote-cancel]').addEventListener('click', () => dialog.close());
    dialog.querySelector('[data-footnote-delete]').addEventListener('click', () => {
        if (!editing) return;
        editor.history.cutoff();
        editor.deleteText(range.index, 1, 'user');
        editor.history.cutoff();
        changedEditor = true;
        dialog.close();
    });
    dialog.querySelector('[data-footnote-save]').addEventListener('click', () => {
        if (!Object.values(fields).every(input => input.reportValidity())) return;
        let row = findRow(choices.value);
        if (!row && !fields.title.value.trim()) {
            dialog.querySelector('[data-footnote-error]').hidden = false;
            fields.title.setAttribute('aria-invalid', 'true');
            fields.title.focus();
            return;
        }
        const duplicate = row && dialog.querySelector('input[data-footnote-duplicate]').checked;
        if (duplicate || !row) {
            const original = row;
            const add = form.querySelector('[data-add-row="source"]');
            const previousCount = allRows().length;
            add.click();
            if (allRows().length === previousCount) return;
            row = allRows().at(-1);
            if (original) {
                for (const input of row.querySelectorAll('input, textarea')) {
                    const value = original.querySelector('[name="' + input.name + '"]');
                    if (value) input.value = value.value;
                }
            }
            field(row, 'citation_key').value = newKey();
            if (!original) field(row, 'title').value = fields.title.value.trim();
        }
        for (const name of ['pages', 'quote', 'note']) field(row, name).value = fields[name].value;
        const key = field(row, 'citation_key').value;
        if (!editing || editor.getContents(range.index, 1).ops[0].insert.articleFootnote !== key) {
            editor.history.cutoff();
            editor.updateContents(new Delta().retain(range.index).delete(range.length).insert({ articleFootnote: key }), 'user');
            editor.history.cutoff();
        }
        row.dispatchEvent(new Event('input', {bubbles: true}));
        changedEditor = true;
        dialog.close();
    });
    dialog.addEventListener('close', () => {
        if (editor) editor.setSelection(range.index + (changedEditor && !editing ? 1 : 0), 0);
    });

    return {
        configure(quill) {
            const button = quill.getModule('toolbar').container.querySelector('.ql-articleFootnote');
            button.textContent = '¹';
            button.title = button.ariaLabel = 'Вставить сноску';
            quill.getModule('toolbar').addHandler('articleFootnote', () => open(quill));
            quill.clipboard.addMatcher(selector, (node, delta) => {
                const key = node.dataset.citationKey;
                return valid.test(key) && (loading || findRow(key)) ? new Delta().insert({ articleFootnote: key }) : new Delta();
            });
            quill.root.addEventListener('click', event => {
                const marker = event.target.closest(selector);
                if (marker) open(quill, quill.getIndex(Quill.find(marker)));
            });
            quill.root.addEventListener('keydown', event => {
                if (event.key !== 'Enter' || !(event.altKey)) return;
                const current = quill.getSelection();
                if (!current) return;
                const index = [current.index, current.index - 1].find(i =>
                    i >= 0 && quill.getContents(i, 1).ops[0]?.insert?.articleFootnote);
                if (index !== undefined) {
                    event.preventDefault();
                    open(quill, index);
                }
            }, true);
        },
        load(quill, html) {
            loading = true;
            try { quill.setContents(quill.clipboard.convert({html}), 'silent'); }
            finally { loading = false; }
            quill.history.clear();
            untouched.set(quill, {html, delta: JSON.stringify(quill.getContents())});
        },
        serialize(quill) {
            const numbers = new Map();
            for (const marker of markerNodes(quill)) {
                if (!numbers.has(marker.dataset.citationKey)) numbers.set(marker.dataset.citationKey, numbers.size + 1);
                // Only update the content of Quill's non-editable embed, not its guard nodes.
                const display = marker.querySelector('[contenteditable="false"]');
                const label = '[' + numbers.get(marker.dataset.citationKey) + ']';
                if (display && display.textContent !== label) display.textContent = label;
            }
            const original = untouched.get(quill);
            if (original && !markerNodes(quill).length && original.delta === JSON.stringify(quill.getContents())) {
                // Preserve old markup on a metadata-only save, including formats
                // outside Quill's registry. Server validation still sanitizes it.
                return original.html;
            }
            const copy = quill.root.cloneNode(true);
            for (const marker of copy.querySelectorAll(selector)) marker.textContent = '[]';
            return copy.innerHTML;
        },
        inUse(key) { return key && [...form.querySelectorAll(selector)].some(marker => marker.dataset.citationKey === key); },
    };
};
