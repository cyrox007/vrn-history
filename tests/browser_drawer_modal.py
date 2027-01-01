"""Modal drawer isolates the real page, not just keyboard navigation."""


def ax_contains(page, role, name):
    """Use the browser accessibility tree, not DOM visibility alone."""
    def visit(node):
        return bool(node) and (
            (node.get("role"), node.get("name")) == (role, name)
            or any(visit(child) for child in node.get("children", []))
        )

    return visit(page.accessibility.snapshot(interesting_only=False))


def check_drawer_modal(page):
    drawer = page.locator("#floating-categories")
    header = page.locator(".header")
    original_width = page.viewport_size["width"]
    try:
        # Keep an already-inert node inert on close, and simulate a late widget.
        page.evaluate("""() => {
            const node = document.createElement('section');
            node.id = 'modal-original-inert-test';
            node.inert = true;
            document.body.append(node);
        }""")
        for width in (320, 390, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            opener = page.locator("#desktop-menu-btn" if width <= 768 else "#top-categories-btn")
            assert ax_contains(page, "link", "Церковная генеалогия")
            opener.click()
            page.wait_for_function("document.activeElement.id === 'close-categories'")
            assert page.get_by_role("dialog").count() == 1
            assert drawer.get_attribute("aria-modal") == "true"
            assert not ax_contains(page, "link", "Церковная генеалогия")
            assert header.evaluate("el => el.inert")
            assert page.evaluate("""() => [...document.body.children].every(el =>
                ['floating-categories', 'mobile-sections', 'categories-backdrop'].includes(el.id)
                || ['SCRIPT', 'STYLE', 'LINK', 'TEMPLATE'].includes(el.tagName) || el.inert
            )""")
            # Programmatic focus cannot escape into the inert background either.
            page.locator(".sitename a").evaluate("el => el.focus()")
            assert page.evaluate("document.activeElement.id") == "close-categories"
            page.evaluate("""() => {
                const node = document.createElement('section');
                node.id = 'modal-late-widget-test';
                node.innerHTML = '<button>Тестовый виджет</button>';
                document.body.append(node);
            }""")
            page.wait_for_function("document.querySelector('#modal-late-widget-test').inert")
            assert not ax_contains(page, "button", "Тестовый виджет")
            if width == 320:
                drawer.locator("#close-categories").click()
            elif width == 390:
                page.keyboard.press("Escape")
            else:
                page.locator("#categories-backdrop").click(position={"x": width - 10, "y": 30})
            assert drawer.get_attribute("inert") is not None
            assert ax_contains(page, "link", "Церковная генеалогия")
            assert page.get_by_role("dialog").count() == 0
            assert not header.evaluate("el => el.inert")
            assert opener.evaluate("el => el === document.activeElement")
            assert page.locator("#modal-original-inert-test").evaluate("el => el.inert")
            assert ax_contains(page, "button", "Тестовый виджет")
            page.locator("#modal-late-widget-test").evaluate("el => el.remove()")
    finally:
        page.evaluate("""() => {
            document.querySelector('#modal-original-inert-test')?.remove();
            document.querySelector('#modal-late-widget-test')?.remove();
        }""")
        page.set_viewport_size({"width": original_width, "height": 900})
