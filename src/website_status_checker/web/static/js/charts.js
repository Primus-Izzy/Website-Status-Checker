// Small SVG charts for the progress section (no third-party library).
class ChartManager {
    constructor() {
        this.ns = 'http://www.w3.org/2000/svg';
        this.statusSvg = document.getElementById('status-chart');
        this.rateSvg = document.getElementById('rate-chart');
        this.rates = [];
        this.reset();
    }

    reset() {
        this.rates = [];
        this.statusSvg.replaceChildren();
        this.rateSvg.replaceChildren();
        this.drawStatus(0, 0, 0);
    }

    element(name, attributes) {
        const node = document.createElementNS(this.ns, name);
        Object.entries(attributes).forEach(([key, value]) => {
            // Colours use CSS variables, which are applied as styles (CSSOM) for broad support.
            if (key === 'fill' || key === 'stroke') node.style.setProperty(key, String(value));
            else node.setAttribute(key, String(value));
        });
        return node;
    }

    // Horizontal stacked bar: active / inactive / errors.
    drawStatus(active, inactive, errors) {
        const total = active + inactive + errors;
        this.statusSvg.replaceChildren(this.element('rect', { x: 0, y: 0, width: 100, height: 10, fill: 'var(--gray-soft)' }));
        const parts = [[active, 'var(--green)'], [inactive, 'var(--orange)'], [errors, 'var(--red)']];
        let x = 0;
        parts.forEach(([count, color]) => {
            if (!total || !count) return;
            const width = (count / total) * 100;
            this.statusSvg.appendChild(this.element('rect', { x, y: 0, width, height: 10, fill: color }));
            x += width;
        });
        const pct = (n) => (total ? `${Math.round((n / total) * 100)}%` : '0%');
        document.getElementById('legend-active').textContent = pct(active);
        document.getElementById('legend-inactive').textContent = pct(inactive);
        document.getElementById('legend-errors').textContent = pct(errors);
    }

    // Line of the last 60 rate samples.
    drawRate() {
        const width = 300;
        const height = 80;
        const max = Math.max(1, ...this.rates);
        const step = this.rates.length > 1 ? width / (this.rates.length - 1) : width;
        const points = this.rates.map((rate, i) => `${(i * step).toFixed(1)},${(height - (rate / max) * (height - 6) - 3).toFixed(1)}`);
        this.rateSvg.replaceChildren(
            this.element('rect', { x: 0, y: 0, width, height, fill: 'var(--surface-muted)' })
        );
        if (points.length > 1) {
            this.rateSvg.appendChild(this.element('polyline', {
                points: points.join(' '), fill: 'none', stroke: 'var(--primary)', 'stroke-width': 2,
                'vector-effect': 'non-scaling-stroke', 'stroke-linejoin': 'round'
            }));
        }
    }

    update(progress) {
        this.drawStatus(progress.active_count || 0, progress.inactive_count || 0, progress.error_count || 0);
        this.rates.push(Number(progress.processing_rate) || 0);
        if (this.rates.length > 60) this.rates.shift();
        this.drawRate();
        document.getElementById('legend-rate').textContent = `${(Number(progress.processing_rate) || 0).toFixed(1)}/s`;
    }

    destroy() {
        this.reset();
    }
}
