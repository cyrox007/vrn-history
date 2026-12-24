document.addEventListener('DOMContentLoaded', () => {
    const button = document.getElementById('genealogy-print');
    if (!button) return;
    button.hidden = false;
    button.addEventListener('click', () => window.print());
    const chart = document.querySelector('.genealogy__chart');
    const root = chart?.querySelector('.genealogy__chart-node--root');
    if (chart && root && chart.scrollWidth > chart.clientWidth) {
        const box = root.getBoundingClientRect();
        const viewport = chart.getBoundingClientRect();
        chart.scrollLeft += box.left + box.width / 2 - viewport.left - viewport.width / 2;
    }
    let closed = [];
    window.addEventListener('beforeprint', () => {
        closed = [...document.querySelectorAll('.genealogy__edge details:not([open])')];
        closed.forEach(detail => { detail.open = true; });
    });
    window.addEventListener('afterprint', () => {
        closed.forEach(detail => { detail.open = false; });
        closed = [];
    });
});
