'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');

function fixture() {
    // At this boundary Quill owns text deltas, cursor recovery, keyboard undo
    // and max stack length. Test bibliography patches against the same stack
    // entry interface (Quill 2.0.3); the browser smoke test uses real Quill.
    class NativeHistory {
        stack = {undo: [], redo: []};
        options = {maxStack: 2};
        quill = {updateContents: delta => this.stack.undo.push({delta, range: null})};
        cutoff() {}
        change(source, destination) {
            const entry = this.stack[source].pop();
            if (entry) this.stack[destination].push({delta: entry.delta, range: entry.range});
        }
    }
    const registry = new Map([
        ['blots/embed', class {}], ['delta', class {}], ['modules/history', NativeHistory],
    ]);
    const Quill = {
        import: name => registry.get(name),
        register(name, Module) { if (typeof name === 'string') registry.set(name, Module); },
    };
    const field = {addEventListener() {}};
    const dialog = {querySelector: () => field, querySelectorAll: () => [], addEventListener() {}};
    const context = {window: {}};
    const script = path.join(__dirname, '../static/js/article-footnotes.js');
    vm.runInNewContext(fs.readFileSync(script, 'utf8'), context, {filename: script});
    context.window.initArticleFootnotes(Quill, {querySelector: () => dialog});
    return new (registry.get('modules/history'))();
}

test('citation data moves with marker history and is not replayed for unrelated deltas', () => {
    const history = fixture();
    let row = {title: 'Источник', pages: '17'};
    const present = row;
    let notifications = 0;
    history.commitCitation({insertedMarker: true}, {
        before: null, after: present,
        apply(value) { row = value; }, changed() { notifications++; },
    });
    history.quill.updateContents({insertedOrdinaryText: true});
    history.change('undo', 'redo');
    assert.equal(row, present);
    history.change('undo', 'redo');
    assert.equal(row, null);
    history.change('redo', 'undo');
    assert.equal(row, present);
    history.change('redo', 'undo');
    assert.equal(row, present);
    assert.equal(notifications, 2);
});

test('bibliography-only edits participate in Undo/Redo and a new edit clears redo', () => {
    const history = fixture();
    let pages = '41';
    function edit(after) {
        const before = pages;
        pages = after;
        history.commitCitation(null, {
            before, after, apply(value) { pages = value; }, changed() {},
        });
    }
    edit('42');
    edit('43');
    history.change('undo', 'redo');
    assert.equal(pages, '42');
    history.change('redo', 'undo');
    assert.equal(pages, '43');
    history.change('undo', 'redo');
    edit('44');
    history.change('redo', 'undo');
    assert.equal(pages, '44');
    assert.equal(history.stack.undo.length, 2);
});
