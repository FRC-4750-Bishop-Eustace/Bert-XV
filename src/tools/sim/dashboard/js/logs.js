// Log capture, filtering, ANSI rendering and export.

import { ansiToHtml, debounce, el, formatUptime, icon, valuePreview } from "./dom.js";

const LEVELS = ["TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL"];
const LEVEL_INDEX = { TRACE: 0, DEBUG: 1, INFO: 2, WARNING: 3, ERROR: 4, FATAL: 5 };
const LEVEL_CLASS = {
    TRACE: "trace",
    DEBUG: "debug",
    INFO: "info",
    WARNING: "warning",
    ERROR: "error",
    FATAL: "fatal",
};

export class LogsView {
    constructor(store, toast) {
        this.store = store;
        this.toast = toast;
        this.visible = false;
        this.paused = false;
        this.search = "";
        this.source = "";
        this.renderedSeq = 0;
        this.renderedCount = 0;
        this.filterSignature = "";
        this.renderScheduled = false;
        this.searchDebounced = debounce(() => {
            this.search = this.searchInput?.value || "";
            this._rerender();
        }, 140);
    }

    mount(root) {
        this.root = root;
        this.thresholdSelect = el("select", { class: "select compact-select", "aria-label": "Log severity threshold" });
        for (const level of LEVELS) this.thresholdSelect.append(el("option", { value: level }, level));
        this.thresholdSelect.value = this.store.settings.logLevel || "INFO";
        this.thresholdSelect.addEventListener("change", () => {
            this.store.setLogThreshold(this.thresholdSelect.value);
            this.toast("Log threshold", `Showing ${this.thresholdSelect.value} and above.`, "info");
        });

        this.searchInput = el("input", { class: "input search-input", type: "search", placeholder: "Search messages, tags, fields, tracebacks…", "aria-label": "Search logs" });
        this.searchInput.addEventListener("input", () => this.searchDebounced());
        this.sourceSelect = el("select", { class: "select compact-select", "aria-label": "Filter by log source" });
        this.sourceSelect.addEventListener("change", () => {
            this.source = this.sourceSelect.value;
            this._rerender();
        });

        this.autoButton = el("button", {
            class: "button button-tonal",
            onclick: () => {
                this.autoScroll = !this.autoScroll;
                this.store.updateSettings({ autoScrollLogs: this.autoScroll }, { immediate: true });
                this._syncAuto();
            },
        }, icon("expand", 16), "Auto-scroll");
        this.pauseButton = el(
            "button",
            { class: "button button-tonal", onclick: () => this._togglePause() },
            icon("pause", 16),
            "Pause",
        );
        this.summary = el("div", { class: "log-summary" });
        this.banner = el("div", { class: "info-banner log-banner", hidden: true });
        this.list = el("div", { class: "log-list", role: "log", "aria-live": "polite" });
        this.empty = el("div", { class: "empty-state log-empty" }, icon("logs", 32), el("h2", {}, "No log messages"), el("p", {}, "Robot logs appear here as soon as the loop starts."));

        const header = el(
            "div",
            { class: "view-header" },
            el(
                "div",
                { class: "view-title" },
                el("p", { class: "eyebrow" }, "ALL Logger instances"),
                el("h1", {}, "Logs"),
                el("p", { class: "view-subtitle" }, "Every project logger is mirrored here with ANSI formatting, fields and tracebacks."),
            ),
            el(
                "div",
                { class: "toolbar-group" },
                this.summary,
                el("button", { class: "button button-text", onclick: () => this._export("text") }, icon("download", 16), "Text"),
                el("button", { class: "button button-text", onclick: () => this._export("json") }, icon("download", 16), "JSON"),
                el("button", { class: "button button-danger-soft", onclick: () => this.store.clearLogs() }, icon("trash", 16), "Clear"),
            ),
        );

        const toolbar = el(
            "div",
            { class: "log-toolbar" },
            el("label", { class: "field inline" }, el("span", {}, "Level"), this.thresholdSelect),
            this.searchInput,
            el("label", { class: "field inline" }, el("span", {}, "Source"), this.sourceSelect),
            this.autoButton,
            this.pauseButton,
        );

        const panel = el("section", { class: "log-panel-large" }, toolbar, this.banner, this.list, this.empty);
        root.append(header, panel);
        this.autoScroll = this.store.settings.autoScrollLogs !== false;
        this._syncAuto();
        this._syncThreshold();
        this.update();
        this._rerender();
        return root;
    }

    _syncAuto() {
        if (!this.autoButton) return;
        this.autoButton.classList.toggle("button-primary", this.autoScroll);
        this.autoButton.classList.toggle("button-tonal", !this.autoScroll);
        this.autoButton.lastChild.textContent = this.autoScroll ? "Auto-scroll" : "Scroll paused";
    }

    _syncThreshold() {
        const threshold = this.store.settings.logLevel || "INFO";
        if (this.thresholdSelect && document.activeElement !== this.thresholdSelect) this.thresholdSelect.value = threshold;
    }

    _togglePause() {
        this.paused = !this.paused;
        this.pauseButton.classList.toggle("button-primary", this.paused);
        this.pauseButton.lastChild.textContent = this.paused ? "Resume" : "Pause";
        if (!this.paused) this._rerender();
    }

    _filtered() {
        const source = this.source;
        const needle = this.search.trim().toLowerCase();
        // The server streams every level; severity is filtered here so a lower
        // threshold immediately reveals records that were already received.
        const threshold = LEVEL_INDEX[this.store.settings.logLevel] ?? LEVEL_INDEX.INFO;
        return this.store.logs.filter((entry) => {
            if ((LEVEL_INDEX[entry.level] ?? LEVEL_INDEX.INFO) < threshold) return false;
            if (source && entry.tag !== source) return false;
            if (!needle) return true;
            const fields = entry.fields ? Object.entries(entry.fields).map(([key, value]) => `${key}=${valuePreview(value, 200)}`).join(" ") : "";
            return `${entry.tag} ${entry.message} ${entry.level} ${fields} ${entry.traceback || ""}`.toLowerCase().includes(needle);
        });
    }

    _rerender() {
        if (!this.list) return;
        this.filterSignature = `${this.search}|${this.source}|${this.store.settings.logLevel}`;
        this.renderedSeq = 0;
        this.renderedCount = 0;
        this.list.innerHTML = "";
        this._renderBatch(true);
    }

    _renderBatch(reset = false) {
        if (!this.visible && !reset) return;
        const filtered = this._filtered();
        const limit = 2500;
        const visible = filtered.slice(-limit);
        if (reset) {
            this.list.innerHTML = "";
            this.renderedSeq = 0;
            this.renderedCount = 0;
        }
        const fragment = document.createDocumentFragment();
        let added = 0;
        for (const entry of visible) {
            if (entry.seq <= this.renderedSeq) continue;
            fragment.append(this._buildEntry(entry));
            this.renderedSeq = entry.seq;
            added += 1;
            if (this.renderedCount + added >= limit) break;
        }
        if (added) this.list.append(fragment);
        this.renderedCount = Math.min(limit, this.renderedCount + added);
        while (this.list.childElementCount > limit) this.list.firstElementChild?.remove();
        this.empty.hidden = Boolean(this.list.childElementCount);
        if (this.autoScroll && added) {
            this.list.scrollTop = this.list.scrollHeight;
        }
        this._syncBanner(filtered.length);
    }

    _buildEntry(entry) {
        const level = LEVEL_CLASS[entry.level] || "info";
        const row = el("div", { class: "log-entry-large", dataset: { seq: String(entry.seq), level } });
        const time = el(
            "div",
            { class: "log-time" },
            el("span", {}, entry.timestamp ? new Date(entry.timestamp).toLocaleTimeString([], { hour12: false }) : formatUptime(entry.uptime)),
            el("small", {}, `${formatUptime(entry.uptime)}`),
        );
        const levelBadge = el("span", { class: `log-level-pill ${level}` }, entry.level);
        const tag = el("span", { class: "log-tag" }, entry.tag || "robot");
        const message = el("div", { class: "log-message-rich" });
        message.innerHTML = ansiToHtml(entry.message || "");
        if (entry.fields && Object.keys(entry.fields).length) {
            message.append(
                el(
                    "span",
                    { class: "log-fields" },
                    ...Object.entries(entry.fields).map(([key, value]) => el("span", { class: "log-field" }, `${key}=${valuePreview(value, 120)}`)),
                ),
            );
        }
        const main = el("div", { class: "log-entry-main" }, el("div", { class: "log-entry-head" }, levelBadge, tag, time), message);
        row.append(main);
        if (entry.traceback) {
            const details = el(
                "details",
                { class: "log-traceback" },
                el("summary", {}, "Traceback"),
                el("pre", {}, entry.traceback),
            );
            row.append(details);
        }
        return row;
    }

    _syncBanner(total) {
        const lost = this.store.logsLost || 0;
        const dropped = this.store.logs?.filter((entry) => false).length || 0;
        if (lost > 0) {
            this.banner.hidden = false;
            this.banner.innerHTML = "";
            this.banner.append(icon("warning", 16), el("span", {}, `${lost} earlier messages were rotated out of the server buffer.`));
        } else {
            this.banner.hidden = true;
        }
        void dropped;
        void total;
    }

    _syncSummary() {
        const logs = this.store.logs || [];
        let errors = 0;
        let warnings = 0;
        for (const entry of logs) {
            if (entry.level === "ERROR" || entry.level === "FATAL") errors += 1;
            else if (entry.level === "WARNING") warnings += 1;
        }
        this.summary.innerHTML = "";
        this.summary.append(
            el("span", { class: "badge badge-muted" }, `${logs.length} buffered`),
            el("span", { class: "badge badge-warning" }, `${warnings} warnings`),
            el("span", { class: "badge badge-danger" }, `${errors} errors`),
        );
        const sources = [...new Set(logs.map((entry) => entry.tag).filter(Boolean))].sort();
        const signature = sources.join("|");
        if (this.sourceSelect.dataset.signature !== signature) {
            const current = this.source;
            this.sourceSelect.innerHTML = "";
            this.sourceSelect.append(el("option", { value: "" }, "All sources"));
            for (const source of sources) this.sourceSelect.append(el("option", { value: source }, source));
            this.sourceSelect.dataset.signature = signature;
            this.sourceSelect.value = sources.includes(current) ? current : "";
        }
    }

    _export(format) {
        const params = new URLSearchParams({
            format,
            threshold: this.store.settings.logLevel || "INFO",
            search: this.search,
        });
        if (this.source) params.set("tags", this.source);
        const anchor = el("a", { href: `/api/logs?${params.toString()}`, download: `bertxv-logs.${format === "json" ? "json" : "txt"}` });
        document.body.append(anchor);
        anchor.click();
        anchor.remove();
        this.toast("Export started", `${format.toUpperCase()} log download`, "success");
    }

    activate() {
        this.visible = true;
        this._syncThreshold();
        this._syncAuto();
        this._rerender();
    }

    deactivate() {
        this.visible = false;
    }

    update() {
        if (!this.root) return;
        this._syncSummary();
        this._syncThreshold();
        if (this.paused) return;
        if (!this.visible) return;
        const signature = `${this.search}|${this.source}|${this.store.settings.logLevel}`;
        if (signature !== this.filterSignature) {
            this._rerender();
            return;
        }
        this._renderBatch();
    }

    destroy() {
        this.deactivate();
    }
}
