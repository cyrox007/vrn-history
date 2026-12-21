/* Quill 2.0.3 article citation embed, backed by the existing source rows. */
window.initArticleFootnotes = function (Quill, form) {
    const Embed = Quill.import('blots/embed');
    const Delta = Quill.import('delta');
    const History = Quill.import('modules/history');
    // Keep bibliography patches on Quill's own undo entries, so keyboard,
    // native beforeinput and the History API all replay one ordered operation.
    class CitationHistory extends History {
        commitCitation(delta, citation) {
            this.cutoff();
            if (delta) {
                this.quill.updateContents(delta, 'user');
                const entry = this.stack.undo.at(-1);
                if (entry && citation) entry.citation = citation;
            } else if (citation) {
                this.stack.redo = [];
                this.stack.undo.push({delta: new Delta(), range: this.currentRange, citation});
                if (this.stack.undo.length > this.options.maxStack) this.stack.undo.shift();
            }
            this.cutoff();
        }
        change(source, destination) {
            const citation = this.stack[source].at(-1)?.citation;
            if (citation) citation.apply(source === 'undo' ? citation.before : citation.after);
            super.change(source, destination);
            if (citation) {
                this.stack[destination].at(-1).citation = citation;
                citation.changed();
            }
        }
    }
    Quill.register('modules/history', CitationHistory, true);

    const valid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
    const markerSelector = 'sup[data-citation-key]';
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
    const sourceRows = form.querySelector('#source-rows');
    const allRows = () => [...sourceRows.querySelectorAll(':scope > .research-source-row')];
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
    let editor, range, editing, cursor;
    const untouched = new WeakMap();
    const markerNodes = quill => [...quill.root.querySelectorAll(selector)];
    function repairMarker(marker) {
        marker.removeAttribute('data-citation-key');
        marker.classList.remove('ql-article-footnote');
        const text = marker.textContent.replace(/\uFEFF/g, '').trim();
        marker.textContent = text && text !== '[]' ? text : '[?]';
    }
    const open = (quill, index = null) => {
        editor = quill;
        range = quill.getSelection() || editor.lastRange || { index: editor.getLength() - 1, length: 0 };
        editing = index !== null;
        if (editing) range = { index, length: 1 };
        cursor = range.index;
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
        const isNew = duplicate || !row;
        if (isNew) {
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
        const bibliographic = ['pages', 'quote', 'note'];
        const changes = bibliographic.filter(name => field(row, name).value !== fields[name].value);
        const before = isNew ? null : Object.fromEntries(changes.map(name => [name, field(row, name).value]));
        for (const name of changes) field(row, name).value = fields[name].value;
        const after = Object.fromEntries(changes.map(name => [name, field(row, name).value]));
        const rowPosition = allRows().indexOf(row);
        const citation = isNew || changes.length ? {
            before, after,
            apply(values) {
                if (!values) {
                    row.remove(); // Undo of an automatically created row.
                    return;
                }
                if (!row.isConnected) sourceRows.insertBefore(row, sourceRows.children[rowPosition] || null);
                for (const [name, value] of Object.entries(values)) field(row, name).value = value;
            },
            changed() { sourceRows.dispatchEvent(new Event('input', {bubbles: true})); },
        } : null;
        const key = field(row, 'citation_key').value;
        let delta = null;
        if (!editing || editor.getContents(range.index, 1).ops[0]?.insert?.articleFootnote !== key) {
            // The selection identifies what is cited, not text to replace.
            const insertion = editing ? range.index : Math.min(range.index + range.length, editor.getLength() - 1);
            delta = new Delta().retain(insertion).delete(editing ? 1 : 0).insert({ articleFootnote: key });
            cursor = insertion + 1;
        }
        editor.history.commitCitation(delta, citation);
        citation?.changed();
        dialog.close();
    });
    dialog.addEventListener('close', () => {
        if (editor) editor.setSelection(cursor, 0);
    });

    return {
        configure(quill) {
            const button = quill.getModule('toolbar').container.querySelector('.ql-articleFootnote');
            button.textContent = '¹';
            button.title = button.ariaLabel = 'Вставить сноску';
            quill.getModule('toolbar').addHandler('articleFootnote', () => open(quill));
            quill.clipboard.addMatcher(markerSelector, node => {
                const key = node.dataset.citationKey;
                if (valid.test(key) && findRow(key)) return new Delta().insert({ articleFootnote: key });
                // Keep legible fallback text rather than a dangling embedded key.
                return new Delta().insert(node.textContent.replace(/\uFEFF/g, '') || '[?]', {script: 'super'});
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
            const original = document.createElement('template');
            original.innerHTML = html;
            let repaired = false;
            for (const marker of original.content.querySelectorAll(markerSelector)) {
                if (valid.test(marker.dataset.citationKey) && findRow(marker.dataset.citationKey)) continue;
                repairMarker(marker);
                repaired = true;
            }
            const safeOriginal = repaired ? original.innerHTML : html;
            quill.setContents(quill.clipboard.convert({html: safeOriginal}), 'silent');
            quill.history.clear();
            untouched.set(quill, {html: safeOriginal, delta: JSON.stringify(quill.getContents())});
        },
        serialize(quill) {
            const original = untouched.get(quill);
            const markers = markerNodes(quill);
            const known = new Set(allRows().map(row => field(row, 'citation_key').value));
            const unchanged = original && original.delta === JSON.stringify(quill.getContents())
                && markers.every(marker => known.has(marker.dataset.citationKey));
            const numbers = new Map();
            for (const marker of markers) {
                const key = marker.dataset.citationKey;
                if (known.has(key) && !numbers.has(key)) numbers.set(key, numbers.size + 1);
                // Only update the content of Quill's non-editable embed, not its guard nodes.
                const display = marker.querySelector('[contenteditable="false"]');
                const label = '[' + (numbers.get(key) || '?') + ']';
                if (display && display.textContent !== label) display.textContent = label;
            }
            // Metadata-only saves and Undo to the loaded delta retain the exact stored HTML.
            if (unchanged) return original.html;
            const copy = quill.root.cloneNode(true);
            for (const marker of copy.querySelectorAll(selector)) {
                if (known.has(marker.dataset.citationKey)) marker.textContent = '[]';
                else repairMarker(marker);
            }
            return copy.innerHTML;
        },
        inUse(key) { return key && [...form.querySelectorAll(selector)].some(marker => marker.dataset.citationKey === key); },
    };
};
