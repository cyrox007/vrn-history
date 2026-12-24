"""Общая проверка базовых стилей видимых полей административных форм."""

def assert_admin_fields(scope, min_height=32):
    """Видимые обычные поля используют общий UI, не имитируют нативную рамку."""
    result = scope.evaluate("""(root, minHeight) => {
        const controls = [...root.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]):not([type=submit]):not([type=button]):not([type=reset]),select,textarea')]
            .filter(e => e.getClientRects().length && e.offsetWidth > 3 && e.offsetHeight > 3 && !e.closest('[hidden]'));
        return {count: controls.length, bad: controls.filter(e => {
            const css = getComputedStyle(e);
            const base = e.matches('.form__input,.form__select') || e.closest('.text-input,.select-input');
            const named = e.labels?.length || e.hasAttribute('aria-label') || e.hasAttribute('aria-labelledby');
            return !base || !named || e.offsetHeight < minHeight || parseFloat(css.borderRadius) < 6
                || (e.tagName === 'SELECT' && css.appearance !== 'none');
        }).map(e => ({name:e.name || e.getAttribute('aria-label'), height:e.offsetHeight, class:e.className}))};
    }""", min_height)
    assert result["count"] > 0 and not result["bad"], result
