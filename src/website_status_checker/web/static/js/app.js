// Website Status Checker web GUI
(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const PAGE_SIZE = 50;
    const TERMINAL = ['completed', 'cancelled', 'failed'];
    const KNOWN_STATUSES = ['active', 'inactive', 'error', 'timeout', 'invalid_url',
                            'pending', 'processing', 'completed', 'cancelled', 'failed'];
    const badgeClass = (status) => `badge badge-${KNOWN_STATUSES.includes(status) ? status : 'invalid_url'}`;

    const state = { jobId: null, events: null, poller: null, charts: null, filter: '', page: 1, totalPages: 1 };

    // ------------------------------------------------------------------ helpers

    function show(id) { $(id).classList.remove('hidden'); }
    function hide(id) { $(id).classList.add('hidden'); }

    function showError(message) {
        $('error-text').textContent = message;
        show('error-banner');
        $('error-banner').scrollIntoView({ behavior: 'smooth', block: 'center' });
    }

    function clearError() { hide('error-banner'); }

    async function errorMessage(response) {
        try {
            const body = await response.json();
            if (typeof body.detail === 'string') return body.detail;
            if (Array.isArray(body.detail)) return body.detail.map((d) => d.msg).join('; ');
            if (body.error) return body.error;
        } catch (e) { /* not JSON */ }
        return `Request failed (${response.status})`;
    }

    function formatNumber(n) { return Number(n || 0).toLocaleString(); }

    function formatEta(seconds) {
        if (!seconds || seconds <= 0) return '--:--';
        const h = Math.floor(seconds / 3600);
        const m = Math.floor((seconds % 3600) / 60);
        const s = Math.floor(seconds % 60);
        return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
                     : `${m}:${String(s).padStart(2, '0')}`;
    }

    function clampInput(id) {
        const input = $(id);
        const value = parseInt(input.value, 10);
        const min = parseInt(input.min, 10);
        const max = parseInt(input.max, 10);
        if (Number.isNaN(value)) return min;
        return Math.min(Math.max(value, min), max);
    }

    // ------------------------------------------------------------------ upload

    async function uploadFile(file) {
        if (!file) return;
        clearError();
        show('upload-status');
        const form = new FormData();
        form.append('file', file);
        try {
            const response = await fetch('/api/upload/', { method: 'POST', body: form });
            if (!response.ok) {
                showError(`Upload failed: ${await errorMessage(response)}`);
                return;
            }
            const result = await response.json();
            state.jobId = result.job_id;
            $('file-name').textContent = result.filename;
            $('url-count').textContent = formatNumber(result.url_count);
            const select = $('url-column');
            select.replaceChildren();
            if (result.columns.length) {
                result.columns.forEach((column) => {
                    const option = document.createElement('option');
                    option.value = column;
                    option.textContent = column;
                    option.selected = column === result.suggested_column;
                    select.appendChild(option);
                });
                show('url-column-field');
            } else {
                hide('url-column-field');
            }
            hide('upload-section');
            show('config-section');
            $('start-btn').disabled = false;
        } catch (e) {
            showError('Upload failed: could not reach the server.');
        } finally {
            hide('upload-status');
            $('file-input').value = '';
        }
    }

    function setupUploader() {
        const dropZone = $('drop-zone');
        const input = $('file-input');
        dropZone.addEventListener('click', () => input.click());
        dropZone.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); }
        });
        dropZone.addEventListener('dragover', (e) => { e.preventDefault(); dropZone.classList.add('drag-over'); });
        dropZone.addEventListener('dragleave', () => dropZone.classList.remove('drag-over'));
        dropZone.addEventListener('drop', (e) => {
            e.preventDefault();
            dropZone.classList.remove('drag-over');
            uploadFile(e.dataTransfer.files[0]);
        });
        input.addEventListener('change', (e) => uploadFile(e.target.files[0]));
    }

    // ------------------------------------------------------------------ processing

    async function startProcessing() {
        clearError();
        const config = {
            url_column: $('url-column').value || 'url',
            concurrent: clampInput('concurrent'),
            timeout: clampInput('timeout'),
            retry_count: clampInput('retry-count'),
            batch_size: clampInput('batch-size')
        };
        $('start-btn').disabled = true;
        try {
            const response = await fetch(`/api/process/start/${state.jobId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(config)
            });
            if (!response.ok) {
                showError(`Could not start: ${await errorMessage(response)}`);
                $('start-btn').disabled = false;
                return;
            }
        } catch (e) {
            showError('Could not start: the server did not respond.');
            $('start-btn').disabled = false;
            return;
        }
        hide('config-section');
        show('processing-section');
        $('cancel-btn').disabled = false;
        show('cancel-btn');
        if (state.charts) state.charts.destroy();
        state.charts = new ChartManager();
        follow();
    }

    function follow() {
        if (window.EventSource) {
            const events = new EventSource(`/api/sse/progress/${state.jobId}`);
            state.events = events;
            events.onmessage = (event) => handleProgress(JSON.parse(event.data));
            events.onerror = () => {
                // Stream interrupted (proxy timeout, network): fall back to polling.
                events.close();
                state.events = null;
                startPolling();
            };
        } else {
            startPolling();
        }
    }

    function startPolling() {
        if (state.poller) return;
        state.poller = setInterval(async () => {
            try {
                const response = await fetch(`/api/process/status/${state.jobId}`);
                if (response.ok) handleProgress(await response.json());
            } catch (e) { /* retry on the next tick */ }
        }, 1000);
    }

    function stopFollowing() {
        if (state.events) { state.events.close(); state.events = null; }
        if (state.poller) { clearInterval(state.poller); state.poller = null; }
    }

    function handleProgress(progress) {
        if (progress.error) {
            stopFollowing();
            showError(progress.error);
            return;
        }
        const total = progress.total_urls || 0;
        const done = progress.processed_urls || 0;
        const percent = total > 0 ? Math.min(100, (done / total) * 100) : 0;
        $('progress-bar').style.width = `${percent}%`;
        $('progress-track').setAttribute('aria-valuenow', String(Math.round(percent)));
        $('progress-percent').textContent = `${percent.toFixed(1)}%`;
        $('progress-text').textContent = `${formatNumber(done)} of ${formatNumber(total)} URLs checked`;
        $('stat-active').textContent = formatNumber(progress.active_count);
        $('stat-inactive').textContent = formatNumber(progress.inactive_count);
        $('stat-errors').textContent = formatNumber(progress.error_count);
        $('stat-rate').textContent = `${Number(progress.processing_rate || 0).toFixed(1)}/s`;
        $('stat-eta').textContent = TERMINAL.includes(progress.status) ? '0:00' : formatEta(progress.eta_seconds);
        const badge = $('job-status');
        badge.textContent = progress.status;
        badge.className = badgeClass(progress.status);
        if (state.charts) state.charts.update(progress);

        if (TERMINAL.includes(progress.status)) {
            stopFollowing();
            hide('cancel-btn');
            if (progress.status === 'failed') {
                showError(`Processing failed: ${(progress.errors || []).join('; ') || 'unknown error'}`);
            }
            loadResults();
        }
    }

    async function cancelProcessing() {
        $('cancel-btn').disabled = true;
        try {
            const response = await fetch(`/api/process/cancel/${state.jobId}`, { method: 'POST' });
            if (!response.ok) showError(`Could not cancel: ${await errorMessage(response)}`);
            else $('progress-text').textContent = 'Stopping after the current batch...';
        } catch (e) {
            showError('Could not cancel: the server did not respond.');
            $('cancel-btn').disabled = false;
        }
    }

    // ------------------------------------------------------------------ results

    function loadResults() {
        show('results-section');
        ['csv', 'json', 'xlsx'].forEach((format) => {
            $(`export-${format}`).href = `/api/results/${state.jobId}/export?format=${format}`;
        });
        state.page = 1;
        fetchResults();
    }

    function cell(text, className) {
        const td = document.createElement('td');
        td.className = className;
        td.textContent = text;
        return td;
    }

    async function fetchResults() {
        const params = new URLSearchParams({ page: String(state.page), limit: String(PAGE_SIZE) });
        if (state.filter) params.set('filter_status', state.filter);
        let data;
        try {
            const response = await fetch(`/api/results/${state.jobId}?${params}`);
            if (response.status === 404) {
                data = { results: [], total_count: 0, total_pages: 1, page: 1 };
            } else if (!response.ok) {
                showError(`Could not load results: ${await errorMessage(response)}`);
                return;
            } else {
                data = await response.json();
            }
        } catch (e) {
            showError('Could not load results: the server did not respond.');
            return;
        }

        const tbody = $('results-tbody');
        tbody.replaceChildren();
        data.results.forEach((result) => {
            const row = document.createElement('tr');

            const urlCell = document.createElement('td');
            urlCell.className = 'url';
            const url = document.createElement('div');
            url.textContent = result.url || '(empty)';
            urlCell.appendChild(url);
            if (result.final_url && result.final_url !== result.normalized_url) {
                const final = document.createElement('div');
                final.className = 'final';
                final.textContent = `→ ${result.final_url}`;
                urlCell.appendChild(final);
            }
            row.appendChild(urlCell);

            const statusCell = document.createElement('td');
            statusCell.className = 'nowrap';
            const badge = document.createElement('span');
            badge.className = badgeClass(result.status_result);
            badge.textContent = (result.status_result || '').replace('_', ' ');
            statusCell.appendChild(badge);
            row.appendChild(statusCell);

            row.appendChild(cell(result.status_code ? String(result.status_code) : '-', 'nowrap'));
            const seconds = Number(result.response_time);
            row.appendChild(cell(result.status_code ? `${seconds.toFixed(2)}s` : '-', 'nowrap'));
            row.appendChild(cell(result.error_message || '', 'details'));
            tbody.appendChild(row);
        });

        state.totalPages = data.total_pages || 1;
        data.results.length ? hide('results-empty') : show('results-empty');
        $('results-summary').textContent = `${formatNumber(data.total_count)} rows`;
        $('page-info').textContent = `Page ${state.page} of ${state.totalPages}`;
        $('prev-page').disabled = state.page <= 1;
        $('next-page').disabled = state.page >= state.totalPages;
    }

    function setupResults() {
        document.querySelectorAll('.filter-btn').forEach((button) => {
            button.addEventListener('click', () => {
                document.querySelectorAll('.filter-btn').forEach((b) => {
                    b.classList.remove('active');
                    b.setAttribute('aria-pressed', 'false');
                });
                button.classList.add('active');
                button.setAttribute('aria-pressed', 'true');
                state.filter = button.dataset.filter;
                state.page = 1;
                fetchResults();
            });
        });
        $('prev-page').addEventListener('click', () => { if (state.page > 1) { state.page -= 1; fetchResults(); } });
        $('next-page').addEventListener('click', () => {
            if (state.page < state.totalPages) { state.page += 1; fetchResults(); }
        });
    }

    function reset() {
        stopFollowing();
        if (state.charts) { state.charts.destroy(); state.charts = null; }
        state.jobId = null;
        state.filter = '';
        state.page = 1;
        ['config-section', 'processing-section', 'results-section'].forEach(hide);
        clearError();
        show('upload-section');
        window.scrollTo({ top: 0, behavior: 'smooth' });
    }

    document.addEventListener('DOMContentLoaded', () => {
        setupUploader();
        setupResults();
        $('start-btn').addEventListener('click', startProcessing);
        $('change-file-btn').addEventListener('click', reset);
        $('cancel-btn').addEventListener('click', cancelProcessing);
        $('new-check-btn').addEventListener('click', reset);
        $('error-close').addEventListener('click', clearError);
    });
})();
