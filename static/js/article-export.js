(function () {
    const panel = document.querySelector('[data-article-export]');
    if (!panel || typeof panel.animate !== 'function') return;
    const summary = panel.querySelector('summary');
    const content = panel.querySelector('.article-export__content');
    if (!summary || !content) return;

    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let targetOpen = panel.open;
    let animation = null;

    function settle() {
        if (animation) animation.cancel();
        animation = null;
        panel.open = targetOpen;
        panel.classList.remove('is-animating');
        content.inert = false;
    }

    function collapsedHeight() {
        const style = getComputedStyle(panel);
        return summary.getBoundingClientRect().height +
            ['paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth']
                .reduce((height, key) => height + parseFloat(style[key]), 0);
    }

    summary.addEventListener('click', event => {
        // Native details remains the actual disclosure, including on touch and keyboard.
        if (motion.matches) {
            if (animation) settle();
            return;
        }
        event.preventDefault();
        const start = panel.getBoundingClientRect().height;
        if (!animation) targetOpen = panel.open;
        else animation.cancel();
        targetOpen = !targetOpen;
        if (targetOpen) panel.open = true;
        if (!targetOpen && content.contains(document.activeElement)) summary.focus();
        content.inert = !targetOpen;
        const end = targetOpen ? panel.getBoundingClientRect().height : collapsedHeight();
        if (Math.abs(end - start) < 1) {
            settle();
            return;
        }
        panel.classList.add('is-animating');
        const running = panel.animate(
            [{height: `${start}px`}, {height: `${end}px`}],
            {duration: 200, easing: 'ease-in-out'}
        );
        animation = running;
        running.onfinish = () => {
            if (animation === running) settle();
        };
    });

    motion.addEventListener('change', () => {
        if (motion.matches && animation) settle();
    });
})();
