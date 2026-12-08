// NetworkTables catalog, widget tabs, SendableChooser support and graphs.

import { debounce, el, fixed, icon, setText, uid, valuePreview } from "./dom.js";

const NUMERIC_TYPES = new Set(["double", "float", "int", "double[]", "float[]", "int[]"]);

function typeKind(topic) {
    const type = String(topic?.type || "").toLowerCase();
    if (type === "boolean") return "boolean";
    if (type === "string") return "string";
    if (type === "string[]") return "string-array";
    if (type === "raw") return "raw";
    if (type.endsWith("[]")) return "array";
    if (type === "json") return "sendable";
    if (NUMERIC_TYPES.has(type)) return "number";
    return "sendable";
}

function isNumeric(topic) {
    const type = String(topic?.type || "").toLowerCase();
    return type === "double" || type === "float" || type === "int";
}

function topicColor(name) {
    let hash = 0;
    for (let index = 0; index < name.length; index += 1) hash = (hash * 31 + name.charCodeAt(index)) | 0;
    const hue = Math.abs(hash) % 360;
    return `hsl(${hue} 75% 64%)`;
}

function topicLeaf(name) {
    const parts = String(name).split("/").filter(Boolean);
    return parts[parts.length - 1] || name;
}

function topicParent(name) {
    const parts = String(name).split("/").filter(Boolean);
    parts.pop();
    return parts.length ? `/${parts.join("/")}` : "/";
}

function formatType(type) {
    return String(type || "unknown").replaceAll("[]", "[]");
}

function chooserMatches(topic, choosers) {
    return choosers.find((chooser) => chooser.path === topic.name);
}

export class NtView {
    constructor(store, toast) {
        this.store = store;
        this.toast = toast;
        this.visible = false;
        this.filter = "";
        this.typeFilter = "";
        this.selectedTopic = "";
        this.rowNodes = new Map();
        this.widgetRefs = new Map();
        this.tabsSignature = "";
        this.catalogSignature = "";
        this.chooserSignature = "";
        this.detailSignature = "";
        this.graphTimer = 0;
        this.pendingSamples = false;
        this.samples = new Map();
        this.searchDebounced = debounce(() => {
            this.filter = this.searchInput?.value || "";
            this.catalogSignature = "";
            this._syncCatalog(true);
        }, 120);
    }

    mount(root) {
        this.root = root;
        this.tabBar = el("div", { class: "nt-tabbar", role: "tablist" });
        this.tabBar.append(
            el("div", { class: "nt-tabs", id: "ntTabs" }),
            el("button", { class: "icon-button", title: "New widget tab", onclick: () => this._createTab() }, icon("plus", 18)),
        );
        this.workspace = el("div", { class: "nt-workspace-body" });
        this.detail = el("div", { class: "nt-detail" });

        this.searchInput = el("input", { class: "input search-input", type: "search", placeholder: "Search topics, paths, types…", "aria-label": "Search NetworkTables topics" });
        this.searchInput.addEventListener("input", () => this.searchDebounced());
        this.typeSelect = el("select", { class: "select compact-select", "aria-label": "Filter by type" });
        this.typeSelect.addEventListener("change", () => {
            this.typeFilter = this.typeSelect.value;
            this.catalogSignature = "";
            this._syncCatalog(true);
        });

        this.catalogMeta = el("p", { class: "muted small" }, "Discovering topics…");
        this.catalogList = el("div", { class: "nt-catalog-list" });
        this.chooserList = el("div", { class: "chooser-list" });

        this.statsBar = el("div", { class: "nt-stats" });
        this.catalog = el(
            "aside",
            { class: "nt-catalog", "aria-label": "NetworkTables catalog" },
            el(
                "div",
                { class: "nt-catalog-header" },
                el("div", { class: "nt-catalog-title" }, el("h2", {}, "NetworkTables"), this.statsBar),
                el(
                    "div",
                    { class: "nt-catalog-tools" },
                    this.searchInput,
                    this.typeSelect,
                    el("button", { class: "icon-button", title: "Refresh topics", onclick: () => this.store.refreshNt() }, icon("refresh", 17)),
                ),
            ),
            this.catalogMeta,
            el("div", { class: "nt-catalog-scroll" }, this.chooserList, this.catalogList),
            this.detail,
        );

        const header = el(
            "div",
            { class: "view-header" },
            el(
                "div",
                { class: "view-title" },
                el("p", { class: "eyebrow" }, "SmartDashboard / NT4"),
                el("h1", {}, "NetworkTables"),
                el("p", { class: "view-subtitle" }, "Discover every robot topic, build your own widget pages and select SendableChoosers."),
            ),
            el(
                "div",
                { class: "toolbar-group" },
                el("span", { class: "badge badge-muted", id: "ntPortBadge" }, "NT4 :5810"),
                el("button", { class: "button button-tonal", onclick: () => this._createTab() }, icon("plus", 18), "New tab"),
            ),
        );

        const workspace = el(
            "section",
            { class: "nt-workspace", "aria-label": "Widget workspace" },
            this.tabBar,
            this.workspace,
        );
        this.splitHandle = el("div", {
            class: "nt-split",
            role: "separator",
            "aria-orientation": "vertical",
            "aria-label": "Resize NetworkTables catalog",
            title: "Drag to resize the catalog",
        });
        const layout = el("div", { class: "nt-layout" }, this.catalog, this.splitHandle, workspace);
        root.append(header, layout);
        this.layout = layout;

        this.dialog = this._buildDialog();
        document.body.append(this.dialog);
        this._bindSplit();
        this._applyLayout();
        this._syncTypeFilter();
        this._syncTabs(true);
        this.update();
        this.graphTimer = setInterval(() => this._drawGraphs(), 120);
        return root;
    }

    _bindSplit() {
        let dragging = false;
        let startX = 0;
        let startWidth = 0;
        const move = (event) => {
            if (!dragging) return;
            const width = Math.min(720, Math.max(220, startWidth + (event.clientX - startX)));
            this.catalog.style.width = `${width}px`;
        };
        this.splitHandle.addEventListener("pointerdown", (event) => {
            dragging = true;
            startX = event.clientX;
            startWidth = this.catalog.getBoundingClientRect().width;
            this.splitHandle.setPointerCapture(event.pointerId);
            this.splitHandle.classList.add("active");
        });
        this.splitHandle.addEventListener("pointermove", move);
        const end = () => {
            if (!dragging) return;
            dragging = false;
            this.splitHandle.classList.remove("active");
            const width = Math.round(this.catalog.getBoundingClientRect().width);
            this.store.updateSettings({ layout: { ntCatalog: width } });
            this.store.flushSettings();
        };
        this.splitHandle.addEventListener("pointerup", end);
        this.splitHandle.addEventListener("pointercancel", end);
    }

    _applyLayout() {
        const width = Math.min(720, Math.max(220, Number(this.store.settings?.layout?.ntCatalog) || 320));
        if (this.catalog) this.catalog.style.width = `${width}px`;
    }

    _buildDialog() {
        const form = el("form", { class: "dialog-form", method: "dialog" });
        const dialog = el("dialog", { class: "app-dialog" }, form);
        dialog.addEventListener("close", () => {
            if (this.dialogResolve) {
                const resolve = this.dialogResolve;
                this.dialogResolve = null;
                resolve(dialog.returnValue === "ok" ? this.dialogValue?.value ?? "" : null);
            }
        });
        return dialog;
    }

    _prompt(title, label, value = "") {
        return new Promise((resolve) => {
            const form = this.dialog.querySelector("form");
            form.innerHTML = "";
            const input = el("input", { class: "input", value, required: true, "aria-label": label });
            this.dialogValue = input;
            this.dialogResolve = resolve;
            // Enter should confirm, not activate the first (Cancel) button.
            input.addEventListener("keydown", (event) => {
                if (event.key !== "Enter") return;
                event.preventDefault();
                if (!input.value.trim()) return;
                this.dialog.close("ok");
            });
            form.append(
                el("h2", {}, title),
                el("label", { class: "field" }, el("span", {}, label), input),
                el(
                    "div",
                    { class: "dialog-actions" },
                    el("button", { class: "button button-text", value: "cancel", type: "submit" }, "Cancel"),
                    el("button", { class: "button button-primary", value: "ok", type: "submit" }, "Save"),
                ),
            );
            this.dialog.returnValue = "cancel";
            this.dialog.showModal();
            setTimeout(() => input.select(), 30);
        });
    }

    // ------------------------------------------------------------------
    // Tabs and settings persistence
    // ------------------------------------------------------------------

    _tabs() {
        const tabs = this.store.settings?.nt?.tabs;
        return Array.isArray(tabs) ? tabs : [];
    }

    _activeId() {
        const tabs = this._tabs();
        const active = this.store.settings?.nt?.activeTab;
        if (tabs.some((tab) => tab.id === active)) return active;
        return tabs[0]?.id || null;
    }

    _persist(tabs, active = this._activeId()) {
        this.store.updateSettings({ nt: { tabs, activeTab: active } }, { immediate: true });
    }

    async _createTab() {
        const name = await this._prompt("New widget tab", "Tab name", `Tab ${this._tabs().length + 1}`);
        if (!name) return;
        const tabs = [...this._tabs(), { id: uid("tab"), name: name.trim().slice(0, 32) || "Tab", widgets: [] }];
        this._persist(tabs, tabs[tabs.length - 1].id);
        this.toast("Tab created", `“${name}” is ready for widgets.`, "success");
        this._syncTabs(true);
    }

    async _renameTab(tab) {
        const name = await this._prompt("Rename tab", "Tab name", tab.name);
        if (!name) return;
        const tabs = this._tabs().map((item) => (item.id === tab.id ? { ...item, name: name.trim().slice(0, 32) || item.name } : item));
        this._persist(tabs);
        this._syncTabs(true);
    }

    _closeTab(tab) {
        const tabs = this._tabs().filter((item) => item.id !== tab.id);
        const active = this._activeId() === tab.id ? tabs[0]?.id || null : this._activeId();
        this._persist(tabs, active);
        this._syncTabs(true);
    }

    _selectTab(id) {
        this.store.updateSettings({ nt: { activeTab: id } }, { immediate: true });
        this._syncTabs(true);
    }

    _activeTab() {
        const id = this._activeId();
        return this._tabs().find((tab) => tab.id === id) || null;
    }

    _addWidget(topic, type = "auto") {
        let tabs = this._tabs();
        let active = this._activeTab();
        if (!active) {
            active = { id: uid("tab"), name: "Dashboard", widgets: [] };
            tabs = [...tabs, active];
        }
        const widget = { id: uid("widget"), topic: topic.name, type };
        const updated = tabs.map((tab) => (tab.id === active.id ? { ...tab, widgets: [...(tab.widgets || []), widget] } : tab));
        this._persist(updated, active.id);
        this._syncTabs(true);
        this.toast("Widget added", `${topicLeaf(topic.name)} → ${active.name}`, "success");
    }

    _removeWidget(widget) {
        const active = this._activeTab();
        if (!active) return;
        const tabs = this._tabs().map((tab) =>
            tab.id === active.id ? { ...tab, widgets: (tab.widgets || []).filter((item) => item.id !== widget.id) } : tab,
        );
        this._persist(tabs, active.id);
        this._syncTabs(true);
    }

    _setWidgetType(widget, type) {
        const active = this._activeTab();
        if (!active) return;
        const tabs = this._tabs().map((tab) =>
            tab.id === active.id
                ? { ...tab, widgets: (tab.widgets || []).map((item) => (item.id === widget.id ? { ...item, type } : item)) }
                : tab,
        );
        this._persist(tabs, active.id);
        this._syncTabs(true);
    }

    // ------------------------------------------------------------------
    // Tabs and workspace DOM
    // ------------------------------------------------------------------

    _syncTabs(force = false) {
        const tabs = this._tabs();
        const activeId = this._activeId();
        const signature = JSON.stringify(tabs.map((tab) => [tab.id, tab.name, (tab.widgets || []).map((widget) => [widget.id, widget.topic, widget.type])])) + `|${activeId}`;
        if (!force && signature === this.tabsSignature) return;
        this.tabsSignature = signature;
        const tabsHost = this.tabBar?.querySelector("#ntTabs");
        if (!tabsHost) return;
        tabsHost.innerHTML = "";
        if (!tabs.length) {
            this.workspace.innerHTML = "";
            this.workspace.append(
                el(
                    "div",
                    { class: "empty-state nt-empty" },
                    icon("graph", 34),
                    el("h2", {}, "No widget pages yet"),
                    el("p", {}, "Create a tab, then add topics from the catalog. Nothing is pre-populated."),
                    el("button", { class: "button button-primary", onclick: () => this._createTab() }, icon("plus", 17), "Create first tab"),
                ),
            );
            return;
        }
        for (const tab of tabs) {
            const button = el(
                "button",
                {
                    class: `nt-tab${tab.id === activeId ? " active" : ""}`,
                    role: "tab",
                    "aria-selected": String(tab.id === activeId),
                    onclick: () => this._selectTab(tab.id),
                    ondblclick: () => this._renameTab(tab),
                },
                icon("graph", 15),
                el("span", {}, tab.name),
                el("span", { class: "tab-count" }, String((tab.widgets || []).length)),
            );
            if (tab.id === activeId) {
                button.append(
                    el("span", {
                        class: "tab-close",
                        role: "button",
                        title: "Close tab",
                        onclick: (event) => {
                            event.stopPropagation();
                            this._closeTab(tab);
                        },
                    }, "×"),
                );
            }
            tabsHost.append(button);
        }
        this._renderWorkspace();
    }

    _renderWorkspace() {
        const active = this._activeTab();
        this.workspace.innerHTML = "";
        if (!active) {
            this.workspace.append(el("div", { class: "empty-state small" }, "Select a tab."));
            return;
        }
        const widgets = active.widgets || [];
        if (!widgets.length) {
            this.workspace.append(
                el(
                    "div",
                    { class: "empty-state nt-empty" },
                    icon("graph", 30),
                    el("h2", {}, active.name),
                    el("p", {}, "Empty tab. Add a topic from the catalog, or drop a SendableChooser widget in."),
                    el("button", { class: "button button-tonal", onclick: () => this._renameTab(active) }, icon("edit", 16), "Rename tab"),
                ),
            );
            return;
        }
        const grid = el("div", { class: "widget-grid" });
        this.widgetRefs.clear();
        for (const widget of widgets) {
            const topic = this.store.nt.topics.find((item) => item.name === widget.topic) || { name: widget.topic, type: "unknown", value: null };
            grid.append(this._buildWidget(widget, topic));
        }
        this.workspace.append(grid);
        this._syncWidgetValues();
    }

    _buildWidget(widget, topic) {
        const resolved = widget.type === "auto" ? this._inferType(topic) : widget.type;
        const card = el("article", { class: `nt-widget nt-widget-${resolved}`, dataset: { id: widget.id } });
        const typeBadge = el("span", { class: "badge badge-muted" }, formatType(topic.type));
        const controlHost = el("div", { class: "widget-control" });
        const refs = { card, controlHost, topic, widget, resolved, value: null, input: null, initialized: false };
        this.widgetRefs.set(widget.id, refs);

        const menu = el(
            "div",
            { class: "widget-actions" },
        );
        if (isNumeric(topic)) {
            menu.append(
                el(
                    "button",
                    {
                        class: `icon-button small${resolved === "graph" ? " active" : ""}`,
                        title: resolved === "graph" ? "Show numeric control" : "Show graph",
                        onclick: () => this._setWidgetType(widget, resolved === "graph" ? "auto" : "graph"),
                    },
                    icon("graph", 16),
                ),
            );
        }
        menu.append(
            el("button", { class: "icon-button small", title: "Remove widget", onclick: () => this._removeWidget(widget) }, icon("close", 16)),
        );

        card.append(
            el(
                "div",
                { class: "widget-header" },
                el(
                    "div",
                    { class: "widget-title", title: topic.name },
                    el("strong", {}, topicLeaf(topic.name)),
                    el("span", { class: "widget-path" }, topicParent(topic.name)),
                ),
                el("div", { class: "widget-meta" }, typeBadge, menu),
            ),
            controlHost,
        );

        this._buildControl(refs, topic, resolved);
        return card;
    }

    _inferType(topic) {
        if (this.store.nt.choosers.some((chooser) => chooser.path === topic.name)) return "chooser";
        return typeKind(topic);
    }

    _buildControl(refs, topic, type) {
        const host = refs.controlHost;
        const typeName = String(topic.type || "").toLowerCase();
        host.innerHTML = "";
        if (type === "chooser") {
            const chooser = this.store.nt.choosers.find((item) => item.path === topic.name);
            const select = el("select", { class: "select", "aria-label": `Select ${topic.name}` });
            for (const option of chooser?.options || []) select.append(el("option", { value: option }, option));
            select.value = chooser?.selected || chooser?.default || "";
            select.addEventListener("change", () => {
                this.store
                    .selectChooser(topic.name, select.value)
                    .then(() => this.toast("Chooser updated", `${chooser?.title || topicLeaf(topic.name)} → ${select.value}`, "success"))
                    .catch((error) => this.toast("Chooser failed", String(error.message || error), "error"));
            });
            refs.input = select;
            host.append(select, el("p", { class: "widget-hint" }, chooser ? `${chooser.options.length} options · SendableChooser` : "SendableChooser"));
            return;
        }
        if (type === "graph") {
            const canvas = el("canvas", { class: "widget-graph", "aria-label": `Graph of ${topic.name}` });
            refs.canvas = canvas;
            refs.value = el("strong", { class: "graph-value monospace" }, valuePreview(topic.value));
            host.append(el("div", { class: "graph-head" }, refs.value, el("span", { class: "muted small" }, "live samples")), canvas);
            return;
        }
        if (type === "boolean") {
            const button = el("button", { class: "switch large", role: "switch", "aria-checked": "false", "aria-label": topic.name });
            button.addEventListener("click", () => {
                const next = button.getAttribute("aria-checked") !== "true";
                this._write(topic, "boolean", next);
                button.setAttribute("aria-checked", String(next));
                button.classList.toggle("on", next);
            });
            refs.input = button;
            host.append(
                el("div", { class: "boolean-row" }, button, el("span", { class: "widget-live" }, valuePreview(topic.value))),
                el("p", { class: "widget-hint" }, typeName === "boolean" ? "Click to publish a boolean." : "Read-only value."),
            );
            return;
        }
        if (type === "number") {
            const isInt = typeName === "int";
            const input = el("input", {
                class: "input widget-input",
                type: "number",
                step: isInt ? "1" : "any",
                value: topic.value === null || topic.value === undefined ? "" : String(topic.value),
                "aria-label": topic.name,
            });
            const apply = () => {
                const value = input.value === "" ? 0 : Number(input.value);
                if (!Number.isFinite(value)) return;
                this._write(topic, this._writeType(topic), value);
            };
            input.addEventListener("change", apply);
            input.addEventListener("keydown", (event) => {
                if (event.key === "Enter") {
                    event.preventDefault();
                    input.blur();
                    apply();
                }
            });
            refs.input = input;
            host.append(
                el("div", { class: "input-row" }, input, el("button", { class: "button button-tonal", onclick: apply }, icon("upload", 15), "Set")),
                el("p", { class: "widget-hint" }, `${typeName} · editable NetworkTables entry`),
            );
            return;
        }
        if (type === "string") {
            const input = el("input", { class: "input widget-input", type: "text", value: topic.value ?? "", "aria-label": topic.name });
            const apply = () => this._write(topic, "string", input.value);
            input.addEventListener("change", apply);
            input.addEventListener("keydown", (event) => {
                if (event.key === "Enter") {
                    event.preventDefault();
                    input.blur();
                    apply();
                }
            });
            refs.input = input;
            host.append(
                el("div", { class: "input-row" }, input, el("button", { class: "button button-tonal", onclick: apply }, icon("upload", 15), "Set")),
                el("p", { class: "widget-hint" }, "string · editable NetworkTables entry"),
            );
            return;
        }
        if (type === "string-array") {
            const input = el("input", {
                class: "input widget-input",
                type: "text",
                value: Array.isArray(topic.value) ? topic.value.join(", ") : "",
                "aria-label": topic.name,
            });
            const apply = () => this._write(topic, "string[]", input.value.split(",").map((item) => item.trim()).filter(Boolean));
            input.addEventListener("change", apply);
            refs.input = input;
            host.append(
                el("div", { class: "input-row" }, input, el("button", { class: "button button-tonal", onclick: apply }, icon("upload", 15), "Set")),
                el("p", { class: "widget-hint" }, "Comma separated string[]"),
            );
            return;
        }
        if (type === "array") {
            const input = el("input", {
                class: "input widget-input",
                type: "text",
                value: Array.isArray(topic.value) ? topic.value.join(", ") : "",
                "aria-label": topic.name,
            });
            const apply = () => {
                const items = input.value.split(",").map((item) => item.trim()).filter(Boolean);
                const target = typeName === "int[]" || typeName === "double[]" || typeName === "float[]" ? items.map(Number) : items;
                this._write(topic, this._writeType(topic), target);
            };
            input.addEventListener("change", apply);
            refs.input = input;
            host.append(
                el("div", { class: "input-row" }, input, el("button", { class: "button button-tonal", onclick: apply }, icon("upload", 15), "Set")),
                el("p", { class: "widget-hint" }, `${typeName} · comma separated`),
            );
            return;
        }
        if (type === "raw") {
            host.append(
                el("pre", { class: "raw-value" }, valuePreview(topic.value, 400)),
                el("p", { class: "widget-hint" }, "raw · read-only"),
            );
            return;
        }
        host.append(
            el("pre", { class: "raw-value" }, valuePreview(topic.value, 400)),
            el("p", { class: "widget-hint" }, `${formatType(topic.type)} · read-only / Sendable`),
        );
    }

    _writeType(topic) {
        const type = String(topic.type || "double").toLowerCase();
        if (type === "int") return "int";
        if (type === "float") return "float";
        return "double";
    }

    _write(topic, type, value) {
        this.store
            .writeNt(topic.name, type, value)
            .then(() => this.toast("Value published", `${topicLeaf(topic.name)} = ${valuePreview(value)}`, "success"))
            .catch((error) => this.toast("Write failed", `${topic.name}: ${error.message || error}`, "error"));
    }

    _syncWidgetValues() {
        for (const refs of this.widgetRefs.values()) {
            const latest = this.store.nt.topics.find((topic) => topic.name === refs.topic.name) || refs.topic;
            const topic = latest;
            refs.topic = topic;
            if (refs.resolved === "graph") {
                this._sample(topic);
                if (refs.value) setText(refs.value, valuePreview(topic.value));
                continue;
            }
            if (!refs.input) continue;
            if (refs.input instanceof HTMLSelectElement) {
                const chooser = this.store.nt.choosers.find((item) => item.path === topic.name);
                if (chooser) {
                    const options = chooser.options || [];
                    const current = chooser.selected || chooser.default || "";
                    if (refs.input.dataset.signature !== options.join("|")) {
                        refs.input.innerHTML = "";
                        for (const option of options) refs.input.append(el("option", { value: option }, option));
                        refs.input.dataset.signature = options.join("|");
                    }
                    if (document.activeElement !== refs.input) refs.input.value = current;
                }
                continue;
            }
            if (document.activeElement === refs.input) continue;
            if (refs.input.getAttribute("role") === "switch") {
                const value = Boolean(topic.value);
                refs.input.setAttribute("aria-checked", String(value));
                refs.input.classList.toggle("on", value);
                if (refs.input.nextElementSibling) setText(refs.input.nextElementSibling, valuePreview(value));
                continue;
            }
            if (topic.value === undefined || topic.value === null) continue;
            const next = Array.isArray(topic.value) ? topic.value.join(", ") : String(topic.value);
            if (refs.input.value !== next) refs.input.value = next;
        }
    }

    _sample(topic) {
        const value = Number(topic.value);
        if (!Number.isFinite(value)) return;
        let samples = this.samples.get(topic.name);
        if (!samples) {
            samples = [];
            this.samples.set(topic.name, samples);
        }
        const now = performance.now();
        const last = samples[samples.length - 1];
        if (last && now - last.t < 90) {
            last.v = value;
        } else {
            samples.push({ t: now, v: value });
            if (samples.length > 240) samples.splice(0, samples.length - 240);
        }
    }

    _drawGraphs() {
        if (!this.visible) return;
        let hasGraph = false;
        for (const refs of this.widgetRefs.values()) {
            if (refs.resolved !== "graph" || !refs.canvas) continue;
            hasGraph = true;
            this._drawGraph(refs);
        }
        this.pendingSamples = hasGraph;
    }

    _drawGraph(refs) {
        const canvas = refs.canvas;
        const rect = canvas.getBoundingClientRect();
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const width = Math.max(1, Math.floor(rect.width));
        const height = Math.max(1, Math.floor(rect.height));
        if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
            canvas.width = width * dpr;
            canvas.height = height * dpr;
        }
        const ctx = canvas.getContext("2d");
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, width, height);
        const samples = this.samples.get(refs.topic.name) || [];
        if (samples.length < 2) return;
        let min = Infinity;
        let max = -Infinity;
        for (const sample of samples) {
            min = Math.min(min, sample.v);
            max = Math.max(max, sample.v);
        }
        if (!Number.isFinite(min) || !Number.isFinite(max)) return;
        if (max - min < 1e-6) {
            min -= 1;
            max += 1;
        }
        const pad = 6;
        const scaleX = (width - pad * 2) / Math.max(1, samples.length - 1);
        const scaleY = (height - pad * 2) / (max - min);
        ctx.strokeStyle = "rgba(120,145,165,.18)";
        ctx.lineWidth = 1;
        for (let line = 0; line < 4; line += 1) {
            const y = pad + (line / 3) * (height - pad * 2);
            ctx.beginPath();
            ctx.moveTo(pad, y);
            ctx.lineTo(width - pad, y);
            ctx.stroke();
        }
        const color = topicColor(refs.topic.name);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        samples.forEach((sample, index) => {
            const x = pad + index * scaleX;
            const y = pad + (max - sample.v) * scaleY;
            if (index === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        });
        ctx.stroke();
        const last = samples[samples.length - 1];
        const lx = pad + (samples.length - 1) * scaleX;
        const ly = pad + (max - last.v) * scaleY;
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(lx, ly, 2.4, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = "rgba(210,225,235,.55)";
        ctx.font = "10px ui-monospace, monospace";
        ctx.textAlign = "left";
        ctx.fillText(fixed(max, 2), pad, 12);
        ctx.textAlign = "right";
        ctx.fillText(fixed(min, 2), width - pad, height - 4);
    }

    // ------------------------------------------------------------------
    // Catalog
    // ------------------------------------------------------------------

    _syncTypeFilter() {
        const types = [...new Set((this.store.nt.topics || []).map((topic) => topic.type).filter(Boolean))].sort();
        const signature = types.join("|");
        if (this.typeSelect.dataset.signature === signature) return;
        const current = this.typeSelect.value;
        this.typeSelect.innerHTML = "";
        this.typeSelect.append(el("option", { value: "" }, "All types"));
        for (const type of types) this.typeSelect.append(el("option", { value: type }, type));
        this.typeSelect.dataset.signature = signature;
        this.typeSelect.value = types.includes(current) ? current : "";
    }

    _syncStats() {
        const stats = this.store.nt.stats || {};
        const topics = this.store.nt.topics?.length || 0;
        const choosers = this.store.nt.choosers?.length || 0;
        this.statsBar.innerHTML = "";
        this.statsBar.append(
            el("span", { class: `status-dot ${stats.connected ? "connected" : stats.serverRunning ? "connecting" : ""}` }),
            el("span", {}, stats.connected ? "client connected" : stats.serverRunning ? "server ready" : "offline"),
            el("span", { class: "dot-separator" }, "·"),
            el("span", {}, `${topics} topics`),
            el("span", { class: "dot-separator" }, "·"),
            el("span", {}, `${choosers} choosers`),
        );
        const badge = document.getElementById("ntPortBadge");
        if (badge) setText(badge, `NT4 :${stats.port || 5810} · ${stats.connections || 0} clients`);
    }

    _syncChoosers() {
        const choosers = this.store.nt.choosers || [];
        const signature = JSON.stringify(choosers.map((chooser) => [chooser.path, chooser.options, chooser.selected, chooser.default]));
        if (signature === this.chooserSignature) return;
        this.chooserSignature = signature;
        this.chooserList.innerHTML = "";
        if (!choosers.length) return;
        this.chooserList.append(el("div", { class: "catalog-heading" }, icon("tune", 15), "SendableChoosers"));
        for (const chooser of choosers) {
            const select = el("select", { class: "select compact-select", "aria-label": chooser.title });
            for (const option of chooser.options || []) select.append(el("option", { value: option }, option));
            select.value = chooser.selected || chooser.default || "";
            select.addEventListener("change", () => {
                this.store
                    .selectChooser(chooser.path, select.value)
                    .then(() => this.toast("Chooser updated", `${chooser.title} → ${select.value}`, "success"))
                    .catch((error) => this.toast("Chooser failed", String(error.message || error), "error"));
            });
            this.chooserList.append(
                el(
                    "div",
                    { class: "chooser-row" },
                    el("div", { class: "chooser-info" }, el("strong", {}, chooser.title), el("span", {}, chooser.path)),
                    select,
                    el("button", {
                        class: "icon-button small",
                        title: "Add chooser widget",
                        onclick: () => this._addWidget({ name: chooser.path, type: "string", value: chooser.selected }, "chooser"),
                    }, icon("plus", 15)),
                ),
            );
        }
    }

    _syncCatalog(force = false) {
        this._syncTypeFilter();
        this._syncStats();
        this._syncChoosers();
        const topics = this.store.nt.topics || [];
        const needle = this.filter.trim().toLowerCase();
        const filtered = topics.filter((topic) => {
            if (this.typeFilter && topic.type !== this.typeFilter) return false;
            if (!needle) return true;
            return `${topic.name} ${topic.type} ${valuePreview(topic.value, 120)}`.toLowerCase().includes(needle);
        });
        const names = filtered.map((topic) => `${topic.name}|${topic.type}`).join("\n");
        if (force || names !== this.catalogSignature) {
            this.catalogSignature = names;
            this.catalogList.innerHTML = "";
            this.rowNodes.clear();
            if (!filtered.length) {
                this.catalogMeta.textContent = topics.length ? "No topics match this filter." : "No topics discovered yet. The robot publishes them through SmartDashboard.";
                this.catalogList.append(el("div", { class: "empty-state small" }, "No NetworkTables topics."));
                return;
            }
            const limit = Math.min(filtered.length, 400);
            this.catalogMeta.textContent = `${filtered.length} topic${filtered.length === 1 ? "" : "s"}${filtered.length > limit ? ` · showing first ${limit}` : ""}`;
            for (const topic of filtered.slice(0, limit)) {
                const row = this._buildTopicRow(topic);
                this.rowNodes.set(topic.name, row);
                this.catalogList.append(row);
            }
        }
        for (const topic of filtered.slice(0, 400)) {
            const row = this.rowNodes.get(topic.name);
            if (!row) continue;
            const value = row.querySelector(".topic-value");
            if (value) setText(value, valuePreview(topic.value));
            const changed = row.querySelector(".topic-changed");
            if (changed) setText(changed, topic.lastChange ? new Date(topic.lastChange * 1000).toLocaleTimeString([], { hour12: false }) : "");
        }
        this._syncDetail();
    }

    _buildTopicRow(topic) {
        const row = el(
            "div",
            {
                class: "topic-row",
                dataset: { name: topic.name },
                title: `${topic.name}\n${topic.type}\n${valuePreview(topic.value, 200)}`,
                onclick: () => {
                    this.selectedTopic = topic.name;
                    this.detailSignature = "";
                    this._syncDetail();
                    for (const node of this.catalogList.querySelectorAll(".topic-row")) node.classList.toggle("selected", node.dataset.name === topic.name);
                },
                ondblclick: () => this._addWidget(topic),
            },
            el(
                "div",
                { class: "topic-main" },
                el("span", { class: "topic-name" }, topicLeaf(topic.name)),
                el("span", { class: "topic-path" }, topicParent(topic.name)),
            ),
            el("span", { class: "badge badge-muted topic-type" }, formatType(topic.type)),
            el("span", { class: "topic-value monospace" }, valuePreview(topic.value)),
            el("span", { class: "topic-changed monospace" }, topic.lastChange ? new Date(topic.lastChange * 1000).toLocaleTimeString([], { hour12: false }) : ""),
            el("button", {
                class: "icon-button small topic-add",
                title: "Add widget to active tab",
                onclick: (event) => {
                    event.stopPropagation();
                    this._addWidget(topic);
                },
            }, icon("plus", 15)),
        );
        if (topic.name === this.selectedTopic) row.classList.add("selected");
        return row;
    }

    _syncDetail() {
        const topic = this.store.nt.topics.find((item) => item.name === this.selectedTopic);
        if (!topic) {
            this.detail.innerHTML = "";
            this.detail.hidden = true;
            return;
        }
        this.detail.hidden = false;
        const signature = `${topic.name}|${topic.type}|${valuePreview(topic.value, 400)}|${JSON.stringify(topic.properties)}`;
        if (!this.detailSignature || this.detailSignature !== signature) {
            this.detailSignature = signature;
            this.detail.innerHTML = "";
            this.detail.append(
                el(
                    "div",
                    { class: "detail-head" },
                    el("strong", {}, topicLeaf(topic.name)),
                    el("span", { class: "badge badge-muted" }, formatType(topic.type)),
                    el("button", { class: "icon-button small", title: "Close details", onclick: () => { this.selectedTopic = ""; this._syncDetail(); } }, icon("close", 14)),
                ),
                el("p", { class: "detail-path monospace" }, topic.name),
                el("pre", { class: "detail-value" }, valuePreview(topic.value, 1000)),
            );
            const properties = Object.entries(topic.properties || {});
            if (properties.length) {
                this.detail.append(
                    el(
                        "div",
                        { class: "detail-properties" },
                        ...properties.map(([key, value]) => el("span", { class: "property-chip" }, `${key}: ${valuePreview(value, 36)}`)),
                    ),
                );
            }
            this.detail.append(
                el(
                    "div",
                    { class: "detail-actions" },
                    el("button", { class: "button button-tonal", onclick: () => this._addWidget(topic) }, icon("plus", 15), "Add widget"),
                ),
            );
        }
    }

    // ------------------------------------------------------------------
    // Lifecycle
    // ------------------------------------------------------------------

    activate() {
        this.visible = true;
        this.update();
    }

    deactivate() {
        this.visible = false;
    }

    update() {
        if (!this.root) return;
        this._applyLayout();
        this._syncTabs();
        this._syncCatalog();
        this._syncWidgetValues();
        if (this.visible) this._drawGraphs();
    }

    destroy() {
        this.deactivate();
        clearInterval(this.graphTimer);
        this.dialog?.remove();
    }
}
