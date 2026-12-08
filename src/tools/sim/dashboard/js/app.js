// Application shell: navigation, topbar, view lifecycle and notifications.

import { clear, el, formatUptime, icon, num, setText } from "./dom.js";
import { DiagnosticsView } from "./diagnostics.js";
import { FieldView } from "./field.js";
import { ControllersView } from "./controllers.js";
import { LogsView } from "./logs.js";
import { NtView } from "./nt.js";
import { SettingsView } from "./settings.js";

const VIEWS = [
    { id: "field", label: "Field", title: "Field & vision", icon: "field" },
    { id: "controllers", label: "Controllers", title: "Controllers", icon: "gamepad" },
    { id: "nt", label: "NetworkTables", title: "NetworkTables", icon: "network" },
    { id: "logs", label: "Logs", title: "Logs", icon: "logs" },
    { id: "diagnostics", label: "Diagnostics", title: "Diagnostics", icon: "health" },
    { id: "settings", label: "Settings", title: "Settings", icon: "settings" },
];

const SCOPE_LABEL = {
    field: "Simulation",
    controllers: "Input",
    nt: "NetworkTables",
    logs: "Observability",
    diagnostics: "Observability",
    settings: "Configuration",
};

export class Application {
    constructor(store, root) {
        this.store = store;
        this.root = root;
        this.views = {};
        this.sections = {};
        this.activeId = null;
        this.ready = false;
        this.updateQueued = false;
        this.connection = store.connection;
        this.lastError = "";
        this.errorAt = 0;
        this.unsubscribers = [];

        this.toast = (title, message = "", kind = "info") => this._toast(title, message, kind);
    }

    mount() {
        clear(this.root);
        this.shell = el("div", { class: "app-shell" });
        this.sidebar = this._buildSidebar();
        this.backdrop = el("div", { class: "mobile-backdrop", onclick: () => this._setSidebar(false) });
        this.main = el("div", { class: "main-content" });
        this.topbar = this._buildTopbar();
        this.page = el("main", { class: "page-container", id: "viewHost" });
        this.banner = el("div", { class: "connection-banner", hidden: true });
        this.main.append(this.topbar, this.banner, this.page);
        this.toasts = el("div", { class: "toast-container", role: "status", "aria-live": "polite" });
        this.shell.append(this.sidebar, this.backdrop, this.main, this.toasts);
        this.root.append(this.shell);

        this._mountViews();
        this._bindStore();
        this._bindWindow();
        this._applyTheme();
        this._applyChrome();

        const initial = this._initialView();
        this.activateView(initial, { persist: false });
        this._syncConnection({ status: this.store.connection, error: this.store.lastError });
        this._syncTopbar();
        this._syncNavCounts();
        return this;
    }

    // ------------------------------------------------------------------
    // Shell construction
    // ------------------------------------------------------------------

    _buildSidebar() {
        this.navItems = new Map();
        this.navCounts = new Map();
        const navigation = el("nav", { class: "navigation", "aria-label": "Dashboard sections" });

        for (const view of VIEWS) {
            const count = el("span", { class: "nav-count", hidden: true });
            const button = el(
                "button",
                {
                    class: "nav-item",
                    type: "button",
                    dataset: { view: view.id },
                    title: view.title,
                    onclick: () => {
                        this.activateView(view.id);
                        this._setSidebar(false);
                    },
                },
                icon(view.icon, 18),
                el("span", { class: "nav-label" }, view.label),
                count,
            );
            this.navItems.set(view.id, button);
            this.navCounts.set(view.id, count);
            navigation.append(button);
        }

        this.connectionDot = el("span", { class: "status-dot connecting" });
        this.connectionTitle = el("span", {}, "Connecting to simulation");
        this.connectionDetail = el("p", {}, "Waiting for the dashboard server…");
        this.connectionLatency = el("span", { class: "connection-latency monospace" }, "— ms");

        this.footerVersion = el("span", { class: "mono" }, "v1.0.0");
        this.footerHost = el("span", { class: "mono" }, "localhost");

        return el(
            "aside",
            { class: "sidebar", id: "sidebar", "aria-label": "Primary navigation" },
            el(
                "div",
                { class: "brand" },
                el("div", { class: "brand-icon" }, "B"),
                el("div", { class: "brand-info" }, el("span", { class: "brand-name" }, "Beʳᵗ XV"), el("span", { class: "brand-subtitle" }, "SIMULATION ENGINE")),
            ),
            el(
                "div",
                { class: "sidebar-section" },
                el("p", { class: "section-label" }, "WORKSPACE"),
                navigation,
            ),
            el(
                "div",
                { class: "sidebar-bottom" },
                el(
                    "div",
                    { class: "connection-card" },
                    el("div", { class: "connection-heading" }, this.connectionDot, this.connectionTitle, this.connectionLatency),
                    this.connectionDetail,
                ),
                el("div", { class: "sidebar-footer" }, this.footerVersion, this.footerHost),
            ),
        );
    }

    _buildTopbar() {
        this.menuButton = el(
            "button",
            { class: "icon-button mobile-menu", title: "Toggle navigation", "aria-label": "Toggle navigation", onclick: () => this._setSidebar(true) },
            icon("menu", 20),
        );

        this.breadcrumbScope = el("span", {}, "Simulation");
        this.breadcrumbCurrent = el("strong", {}, "Field & vision");
        this.breadcrumbs = el(
            "div",
            { class: "breadcrumbs" },
            this.breadcrumbScope,
            el("span", { class: "breadcrumb-divider" }, "/"),
            this.breadcrumbCurrent,
        );

        this.modeChip = el("button", { class: "runtime-chip", title: "Open runtime controls", onclick: () => this.activateView("field") });
        this.modeDot = el("span", { class: "status-dot" });
        this.modeText = el("span", {}, "Disabled");
        this.modeChip.append(this.modeDot, this.modeText);

        this.allianceChip = el("span", { class: "alliance-chip blue" }, "Blue · 1");
        this.loopChip = el("span", { class: "loop-chip monospace", title: "Robot loop rate" }, "— Hz");
        this.connectionChipDot = el("span", { class: "status-dot connecting" });
        this.connectionChipText = el("span", {}, "Connecting");
        this.connectionChip = el("span", { class: "connection-chip" }, this.connectionChipDot, this.connectionChipText);

        this.themeButton = el(
            "button",
            { class: "icon-button", title: "Toggle theme", "aria-label": "Toggle theme", onclick: () => this._toggleTheme() },
            icon("sun", 18),
            icon("moon", 18),
        );
        this.themeButton.firstChild.classList.add("theme-icon-sun");
        this.themeButton.lastChild.classList.add("theme-icon-moon");

        this.restartButton = el(
            "button",
            {
                class: "icon-button",
                title: "Restart robot loop",
                "aria-label": "Restart robot loop",
                onclick: () => this._restart(),
            },
            icon("reset", 19),
        );

        return el(
            "header",
            { class: "topbar" },
            el("div", { class: "topbar-left" }, this.menuButton, this.breadcrumbs),
            el(
                "div",
                { class: "topbar-right" },
                this.modeChip,
                this.allianceChip,
                this.loopChip,
                this.connectionChip,
                this.themeButton,
                this.restartButton,
            ),
        );
    }

    _mountViews() {
        const factories = {
            field: () => new FieldView(this.store, this.toast),
            controllers: () => new ControllersView(this.store, this.toast),
            nt: () => new NtView(this.store, this.toast),
            logs: () => new LogsView(this.store, this.toast),
            diagnostics: () => new DiagnosticsView(this.store, this.toast),
            settings: () => new SettingsView(this.store, this.toast),
        };
        for (const view of VIEWS) {
            const section = el("section", { class: "view", dataset: { view: view.id }, "aria-label": view.title });
            const instance = factories[view.id]();
            try {
                instance.mount(section);
            } catch (error) {
                console.error(`[dashboard] failed to mount ${view.id}`, error);
                section.append(
                    el(
                        "div",
                        { class: "empty-state" },
                        icon("warning", 34),
                        el("h2", {}, `${view.title} failed to load`),
                        el("p", {}, String(error?.message || error)),
                    ),
                );
            }
            this.views[view.id] = instance;
            this.sections[view.id] = section;
            this.page.append(section);
        }
    }

    // ------------------------------------------------------------------
    // Navigation and lifecycle
    // ------------------------------------------------------------------

    _initialView() {
        const stored = this.store.settings?.view;
        return VIEWS.some((view) => view.id === stored) ? stored : "field";
    }

    activateView(id, { persist = true } = {}) {
        const view = VIEWS.find((entry) => entry.id === id) ? id : "field";
        if (this.activeId === view) {
            if (persist) this.store.setView(view);
            return;
        }
        if (this.activeId) {
            try {
                this.views[this.activeId]?.deactivate?.();
            } catch (error) {
                console.error(`[dashboard] deactivate ${this.activeId}`, error);
            }
        }
        this.activeId = view;
        for (const [key, section] of Object.entries(this.sections)) {
            const active = key === view;
            section.classList.toggle("active", active);
            section.hidden = !active;
        }
        for (const [key, button] of this.navItems) {
            const active = key === view;
            button.classList.toggle("active", active);
            button.setAttribute("aria-current", active ? "page" : "false");
        }
        const meta = VIEWS.find((entry) => entry.id === view);
        setText(this.breadcrumbScope, SCOPE_LABEL[view] || "Simulation");
        setText(this.breadcrumbCurrent, meta?.title || view);
        document.title = `Beʳᵗ · ${meta?.title || "Simulation"}`;

        try {
            this.views[view]?.activate?.();
        } catch (error) {
            console.error(`[dashboard] activate ${view}`, error);
        }
        if (persist) this.store.setView(view);
        this._setSidebar(false);
    }

    destroy() {
        for (const unsubscribe of this.unsubscribers) {
            try {
                unsubscribe();
            } catch {
                // The store may already be closed.
            }
        }
        this.unsubscribers = [];
        for (const view of Object.values(this.views)) {
            try {
                view.destroy?.();
            } catch (error) {
                console.error("[dashboard] destroy view", error);
            }
        }
    }

    // ------------------------------------------------------------------
    // Store events
    // ------------------------------------------------------------------

    _bindStore() {
        const listen = (name, handler) => this.unsubscribers.push(this.store.on(name, handler));

        listen("connection", (payload) => this._syncConnection(payload));
        listen("hello", () => this._handleHello());
        listen("settings", () => {
            this._applyTheme();
            this._applyChrome();
            this._syncNavCounts();
            this._queueViewUpdate();
        });
        listen("state", (payload) => {
            this._syncTopbar(payload?.runtime);
            this._syncNavCounts();
            this._queueViewUpdate();
        });
        listen("controllers", () => {
            this._syncNavCounts();
            this._queueViewUpdate();
        });
        listen("nt", () => {
            this._syncNavCounts();
            if (this.activeId === "nt") this._queueViewUpdate();
        });
        listen("logs", () => {
            this._syncNavCounts();
            if (this.activeId === "logs") this._queueViewUpdate();
        });
        listen("logsReset", () => {
            if (this.activeId === "logs") this._queueViewUpdate();
        });
        listen("diagnostics", () => {
            this._syncNavCounts();
            if (this.activeId === "diagnostics") this._queueViewUpdate();
        });
        listen("pong", () => this._syncLatency());
        listen("actionError", (payload) => {
            const message = String(payload?.message || payload?.action || "Action failed");
            const now = performance.now();
            if (message === this.lastError && now - this.errorAt < 1500) return;
            this.lastError = message;
            this.errorAt = now;
            this._toast("Action failed", message, "error");
        });
    }

    _bindWindow() {
        this._onKeyDown = (event) => {
            if (event.defaultPrevented || event.ctrlKey || event.metaKey) return;
            if (event.altKey && /^[1-6]$/.test(event.key)) {
                const view = VIEWS[Number(event.key) - 1];
                if (view) {
                    event.preventDefault();
                    this.activateView(view.id);
                }
                return;
            }
            if (event.key === "Escape") this._setSidebar(false);
        };
        window.addEventListener("keydown", this._onKeyDown);
        window.addEventListener("resize", () => this._applyChrome());
    }

    _handleHello() {
        this.ready = true;
        this._applyTheme();
        this._applyChrome();
        this._syncTopbar();
        this._syncNavCounts();
        const target = this._initialView();
        if (target !== this.activeId) this.activateView(target, { persist: false });
        else this._queueViewUpdate();
        const meta = this.store.meta || {};
        setText(this.footerVersion, `v${meta.app || "1.0.0"}`);
        setText(this.footerHost, meta.platform ? `${meta.platform} · ${meta.pid ?? "—"}` : "localhost");
        if (!this._welcomed) {
            this._welcomed = true;
            const profile = this.store.runtime?.profile || this.store.settings?.profile || "default";
            this._toast("Simulation connected", `Robot profile “${profile}” is streaming over WebSocket.`, "success");
        }
    }

    _queueViewUpdate() {
        if (this.updateQueued) return;
        this.updateQueued = true;
        requestAnimationFrame(() => {
            this.updateQueued = false;
            if (!this.activeId) return;
            try {
                this.views[this.activeId]?.update?.();
            } catch (error) {
                console.error(`[dashboard] update ${this.activeId}`, error);
            }
        });
    }

    // ------------------------------------------------------------------
    // Chrome state
    // ------------------------------------------------------------------

    _applyTheme() {
        this.store.applyTheme(this.store.settings?.theme === "light" ? "light" : "dark");
    }

    _toggleTheme() {
        this.store.setTheme(this.store.settings?.theme === "light" ? "dark" : "light");
        this._toast("Theme changed", this.store.settings?.theme === "light" ? "Light theme enabled." : "Dark theme enabled.", "info");
    }

    _applyChrome() {
        const collapsed = Boolean(this.store.settings?.sidebarCollapsed) && window.innerWidth > 1100;
        this.shell?.classList.toggle("sidebar-collapsed", collapsed);
        const collapsedMobile = window.innerWidth <= 1100;
        if (!collapsedMobile) this._setSidebar(false);
    }

    _setSidebar(open) {
        this.shell?.classList.toggle("sidebar-open", Boolean(open));
        this.backdrop?.classList.toggle("visible", Boolean(open));
    }

    _syncConnection({ status, error } = {}) {
        const next = status || this.store.connection || "connecting";
        const previous = this.connection;
        this.connection = next;
        const open = next === "open";

        const classes = open ? "status-dot connected" : next === "connecting" ? "status-dot connecting" : "status-dot error";
        this.connectionDot.className = classes;
        this.connectionChipDot.className = classes;
        const label = open ? "Live" : next === "connecting" ? "Connecting" : next === "closed" ? "Offline" : "Error";
        setText(this.connectionChipText, label);
        setText(this.connectionTitle, open ? "Simulation connected" : next === "connecting" ? "Connecting to simulation" : "Simulation disconnected");
        const detail = open
            ? `WebSocket live · ${this.store.latency == null ? "—" : `${this.store.latency} ms`}`
            : error || (next === "closed" ? "Server closed the socket, retrying…" : "Waiting for the dashboard server…");
        setText(this.connectionDetail, detail);
        this._syncLatency();

        if (this.banner) {
            const disconnected = !open;
            this.banner.hidden = !disconnected;
            if (disconnected) {
                this.banner.innerHTML = "";
                this.banner.append(
                    icon(next === "connecting" ? "refresh" : "warning", 17),
                    el("strong", {}, next === "connecting" ? "Connecting to the simulation…" : "Simulation link lost"),
                    el("span", {}, next === "connecting" ? "The dashboard will attach automatically." : "Retrying in the background; your settings are preserved."),
                );
            }
        }

        this.connectionChip.title = open ? `WebSocket connected · ${this.store.latency ?? "—"} ms` : detail;
        if (!open && previous === "open") this._toast("Connection lost", "The dashboard is reconnecting to the simulation.", "warning");
        if (open && previous !== "open" && previous !== "connecting") this._toast("Connection restored", "Live frames are flowing again.", "success");
        void error;
    }

    _syncLatency() {
        const latency = this.store.latency;
        setText(this.connectionLatency, latency == null ? "— ms" : `${Math.round(latency)} ms`);
        if (this.connection === "open" && this.connectionDetail) {
            setText(this.connectionDetail, `WebSocket live · ${latency == null ? "—" : `${Math.round(latency)} ms`}`);
        }
        this.connectionChip.title = this.connection === "open" ? `WebSocket connected · ${latency ?? "—"} ms` : "Disconnected";
    }

    _syncTopbar(runtime = this.store.runtime || {}) {
        const mode = runtime.mode || "disabled";
        const enabled = Boolean(runtime.enabled);
        this.modeChip.dataset.mode = mode;
        this.modeDot.className = `status-dot ${enabled ? "connected" : mode !== "disabled" ? "connecting" : ""}`;
        setText(this.modeText, `${mode === "autonomous" ? "Auto" : mode === "teleop" ? "Teleop" : mode === "test" ? "Test" : "Disabled"}${enabled ? " · enabled" : ""}`);
        this.modeChip.classList.toggle("enabled", enabled);

        const alliance = this.store.alliance;
        this.allianceChip.className = `alliance-chip ${alliance}`;
        setText(this.allianceChip, `${alliance === "red" ? "Red" : "Blue"} · ${this.store.station}`);

        setText(this.loopChip, `${num(runtime.loopHz, 0).toFixed(1)} Hz`);
        this.loopChip.title = `Loop ${num(runtime.loopHz, 0).toFixed(2)} Hz · uptime ${formatUptime(runtime.wallTime)}`;
        this.restartButton.title = `Restart robot loop${runtime.profile ? ` (${runtime.profile})` : ""}`;
    }

    _syncNavCounts() {
        const connected = this.store.controllers?.connectedPorts || [];
        const topics = this.store.nt?.topics?.length || 0;
        const logs = this.store.logs || [];
        const errors = logs.filter((entry) => entry.level === "ERROR" || entry.level === "FATAL").length;
        const warnings = logs.filter((entry) => entry.level === "WARNING").length;
        const diagnosticErrors = Number(this.store.diagnostics?.summary?.errors) || 0;
        const counts = {
            controllers: connected.length || null,
            nt: topics || null,
            logs: errors || warnings || null,
            diagnostics: diagnosticErrors || null,
        };
        for (const [view, node] of this.navCounts) {
            const value = counts[view];
            node.hidden = value == null;
            if (value != null) setText(node, String(value));
            node.classList.toggle("alert", view === "logs" ? Boolean(errors) : view === "diagnostics" ? Boolean(diagnosticErrors) : false);
        }
    }

    // ------------------------------------------------------------------
    // Actions and notifications
    // ------------------------------------------------------------------

    _restart() {
        const profile = this.store.runtime?.profile || this.store.settings?.profile || "default";
        if (!window.confirm(`Restart the robot loop with profile “${profile}”?`)) return;
        this.store.restart();
        this._toast("Restart requested", `Rebuilding the robot with “${profile}”.`, "info");
    }

    _toast(title, message = "", kind = "info") {
        if (!this.toasts) return;
        const kinds = new Set(["info", "success", "warning", "error"]);
        const tone = kinds.has(kind) ? kind : "info";
        const node = el(
            "div",
            { class: `toast ${tone}` },
            el("span", { class: "toast-indicator" }),
            el(
                "div",
                { class: "toast-content" },
                el("strong", { class: "toast-title" }, String(title || "")),
                message ? el("span", { class: "toast-message" }, String(message)) : null,
            ),
        );
        node.addEventListener("click", () => this._dismissToast(node));
        this.toasts.append(node);
        while (this.toasts.childElementCount > 4) this._dismissToast(this.toasts.firstElementChild);
        setTimeout(() => this._dismissToast(node), tone === "error" ? 6500 : 4200);
    }

    _dismissToast(node) {
        if (!node || !node.isConnected || node.classList.contains("leaving")) return;
        node.classList.add("leaving");
        setTimeout(() => node.remove(), 220);
    }
}

export { VIEWS };
