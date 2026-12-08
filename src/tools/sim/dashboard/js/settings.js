// Persistent dashboard, runtime, layout and vision settings.

import { clamp, download, el, fixed, icon, num, setText } from "./dom.js";

const LEVELS = ["TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL"];
const LAYOUT_DEFAULTS = { fieldDrawer: 336, fieldSplit: 0.5, ntCatalog: 320, diagnosticsColumns: 3 };

function segmentGroup(name, options, current, onChange) {
    const group = el("div", { class: "segmented", role: "group", "aria-label": name });
    const buttons = new Map();
    for (const [value, label] of options) {
        const button = el("button", {
            class: "segment",
            type: "button",
            dataset: { value },
            onclick: () => onChange(value),
        }, label);
        buttons.set(value, button);
        group.append(button);
    }
    return {
        element: group,
        set(value) {
            for (const [key, button] of buttons) button.classList.toggle("active", key === value);
        },
    };
}

function switchControl(initial, onChange) {
    const button = el("button", {
        class: "switch",
        type: "button",
        role: "switch",
        "aria-checked": String(Boolean(initial)),
    });
    button.classList.toggle("on", Boolean(initial));
    button.addEventListener("click", () => {
        const next = button.getAttribute("aria-checked") !== "true";
        button.setAttribute("aria-checked", String(next));
        button.classList.toggle("on", next);
        onChange(next);
    });
    return {
        element: button,
        set(value) {
            const enabled = Boolean(value);
            button.setAttribute("aria-checked", String(enabled));
            button.classList.toggle("on", enabled);
        },
    };
}

function settingRow(label, hint, control, extraClass = "") {
    return el(
        "div",
        { class: `setting-row${extraClass ? ` ${extraClass}` : ""}` },
        el("div", { class: "setting-text" }, el("span", { class: "setting-label" }, label), hint ? el("span", { class: "setting-hint" }, hint) : null),
        el("div", { class: "setting-control" }, control),
    );
}

function rangeControl(min, max, step) {
    const input = el("input", { class: "range", type: "range", min: String(min), max: String(max), step: String(step) });
    const output = el("span", { class: "range-value monospace" }, "—");
    const wrap = el("div", { class: "range-wrap" }, input, output);
    return { input, output, element: wrap };
}

export class SettingsView {
    constructor(store, toast) {
        this.store = store;
        this.toast = toast;
        this.visible = false;
        this.profileSignature = "";
    }

    mount(root) {
        this.root = root;
        this._buildHeader(root);

        this.theme = segmentGroup("Theme", [["dark", "Dark"], ["light", "Light"]], this.store.settings.theme, (value) => {
            this.store.setTheme(value);
        });

        this.viewModeSelect = el("select", { class: "select", "aria-label": "Default field view" });
        for (const [value, label] of [["2d", "2D field"], ["3d", "3D field"], ["split", "Split 2D + 3D"]]) {
            this.viewModeSelect.append(el("option", { value }, label));
        }
        this.viewModeSelect.addEventListener("change", () => {
            const mode = this.viewModeSelect.value;
            this.store.updateSettings({ viewMode: mode }, { immediate: true });
        });

        this.sidebarSwitch = switchControl(this.store.settings.sidebarCollapsed, (value) => {
            this.store.updateSettings({ sidebarCollapsed: value }, { immediate: true });
        });
        this.logScrollSwitch = switchControl(this.store.settings.autoScrollLogs !== false, (value) => {
            this.store.updateSettings({ autoScrollLogs: value }, { immediate: true });
        });
        this.columnsRange = rangeControl(1, 4, 1);
        this.columnsRange.input.addEventListener("input", () => {
            setText(this.columnsRange.output, String(this.columnsRange.input.value));
        });
        this.columnsRange.input.addEventListener("change", () => {
            this.store.updateSettings(
                { layout: { diagnosticsColumns: Math.round(clamp(this.columnsRange.input.value, 1, 4)) } },
                { immediate: true },
            );
        });

        this.appearanceCard = this._card(
            "Appearance & layout",
            "tune",
            "Theme, navigation and independent panel sizing.",
            settingRow("Theme", "Applies to every view immediately.", this.theme.element),
            settingRow("Default field view", "The field opens in this mode next time.", this.viewModeSelect),
            settingRow("Collapse sidebar", "More room for the field on wide screens.", this.sidebarSwitch.element),
            settingRow("Auto-scroll logs", "Follow new messages unless paused.", this.logScrollSwitch.element),
            settingRow("Diagnostics columns", "Cards per row in the diagnostics details grid.", this.columnsRange.element),
        );

        this.profileSelect = el("select", { class: "select", "aria-label": "Robot profile" });
        this.profileSelect.addEventListener("change", () => {
            const profile = this.profileSelect.value;
            if (profile) this.store.setProfile(profile);
        });

        this.simRate = rangeControl(10, 120, 5);
        this.simRate.input.addEventListener("input", () => {
            setText(this.simRate.output, `${this.simRate.input.value} Hz`);
        });
        this.simRate.input.addEventListener("change", () => {
            this.store.setSimRate(Number(this.simRate.input.value));
        });

        this.alliance = segmentGroup("Alliance", [["blue", "Blue"], ["red", "Red"]], this.store.alliance, (value) => {
            this.store.setAlliance(value, this.store.station);
        });

        this.stationSelect = el("select", { class: "select", "aria-label": "Driver station" });
        for (const station of [1, 2, 3]) this.stationSelect.append(el("option", { value: String(station) }, `Station ${station}`));
        this.stationSelect.addEventListener("change", () => {
            this.store.setAlliance(this.store.alliance, Number(this.stationSelect.value));
        });

        this.logLevelSelect = el("select", { class: "select", "aria-label": "Log threshold" });
        for (const level of LEVELS) this.logLevelSelect.append(el("option", { value: level }, level));
        this.logLevelSelect.addEventListener("change", () => {
            this.store.setLogThreshold(this.logLevelSelect.value);
        });

        this.runtimeCard = this._card(
            "Runtime defaults",
            "power",
            "Applied to the robot loop and persisted for the next launch.",
            settingRow("Robot profile", "Switching profiles rebuilds and restarts the robot.", this.profileSelect),
            settingRow("Target loop rate", "Real-time pacing; the physics step stays at 20 ms.", this.simRate.element),
            settingRow("Alliance", "Affects the driver station and starting pose.", this.alliance.element),
            settingRow("Driver station", "Starting position on the selected alliance side.", this.stationSelect),
            settingRow("Log threshold", "Messages below this level are hidden; lowering it reveals buffered records.", this.logLevelSelect),
        );

        this.fovInput = el("input", { class: "input", type: "number", min: "20", max: "170", step: "1", "aria-label": "Camera horizontal field of view" });
        this.maxDistanceInput = el("input", { class: "input", type: "number", min: "0.5", max: "30", step: "0.5", "aria-label": "Camera maximum range" });
        const applyVision = () => {
            this.store.configureVision(Number(this.fovInput.value), Number(this.maxDistanceInput.value));
        };
        this.fovInput.addEventListener("change", applyVision);
        this.maxDistanceInput.addEventListener("change", applyVision);

        this.visionCard = this._card(
            "Vision",
            "camera",
            "Simulated camera coverage for AprilTag observations.",
            settingRow("Horizontal FOV", "Degrees of the camera's horizontal field of view.", el("div", { class: "input-suffix" }, this.fovInput, el("span", {}, "°"))),
            settingRow("Maximum range", "Tags farther than this are not reported.", el("div", { class: "input-suffix" }, this.maxDistanceInput, el("span", {}, "m"))),
        );

        this.drawerRange = rangeControl(260, 620, 4);
        this.splitRange = rangeControl(22, 78, 1);
        this.ntRange = rangeControl(240, 520, 4);
        const bindRange = (control, key, transform, formatter) => {
            control.input.addEventListener("input", () => setText(control.output, formatter(control.input.value)));
            control.input.addEventListener("change", () => {
                this.store.updateSettings({ layout: { [key]: transform(control.input.value) } });
            });
        };
        bindRange(this.drawerRange, "fieldDrawer", (value) => Math.round(clamp(value, 260, 620)), (value) => `${Math.round(value)} px`);
        bindRange(this.splitRange, "fieldSplit", (value) => Number((clamp(value, 22, 78) / 100).toFixed(3)), (value) => `${Math.round(value)}%`);
        bindRange(this.ntRange, "ntCatalog", (value) => Math.round(clamp(value, 240, 520)), (value) => `${Math.round(value)} px`);

        this.layoutCard = this._card(
            "Panel sizing",
            "drag",
            "Drag inside the views too — these values are shared with the handles.",
            settingRow("Field controls drawer", "Width of the runtime and vision drawer.", this.drawerRange.element),
            settingRow("Split view ratio", "Share of the field stage used by the 2D view.", this.splitRange.element),
            settingRow("NetworkTables catalog", "Width of the topic catalog.", this.ntRange.element),
            el(
                "div",
                { class: "settings-actions" },
                el("button", { class: "button button-danger-soft", onclick: () => this._resetLayout() }, icon("reset", 16), "Reset panel sizes"),
            ),
        );

        this.metaList = el("div", { class: "kv-list" });
        this.dataCard = this._card(
            "Data & about",
            "info",
            "Settings save automatically to your user configuration directory.",
            this.metaList,
            el(
                "div",
                { class: "settings-actions" },
                el("button", { class: "button button-tonal", onclick: () => this._saveNow() }, icon("download", 16), "Save now"),
                el("button", { class: "button button-tonal", onclick: () => this._exportSettings() }, icon("download", 16), "Export JSON"),
                el("button", { class: "button button-danger-soft", onclick: () => this._resetAll() }, icon("trash", 16), "Reset all settings"),
            ),
        );

        this.grid = el("div", { class: "settings-grid" });
        this.grid.append(this.appearanceCard, this.runtimeCard, this.visionCard, this.layoutCard, this.dataCard);
        root.append(this.grid);
        this._sync();
        return root;
    }

    _buildHeader(root) {
        const header = el(
            "div",
            { class: "view-header" },
            el(
                "div",
                { class: "view-title" },
                el("p", { class: "eyebrow" }, "Persistent configuration"),
                el("h1", {}, "Settings"),
                el("p", { class: "view-subtitle" }, "Defaults for the runtime, vision model, dashboard theme and independently sized panels."),
            ),
            el(
                "div",
                { class: "toolbar-group" },
                el(
                    "button",
                    {
                        class: "button button-tonal",
                        onclick: () => {
                            const runtime = this.store.runtime || {};
                            if (runtime.alliance) this.store.setAlliance(runtime.alliance, runtime.station ?? 1);
                            if (runtime.profile) this.store.setProfile(runtime.profile);
                            this.toast("Runtime values adopted", "Alliance, station and profile now match the running robot.", "success");
                        },
                    },
                    icon("link", 16),
                    "Use runtime values",
                ),
            ),
        );
        root.append(header);
    }

    _card(title, iconName, subtitle, ...children) {
        return el(
            "section",
            { class: "settings-card" },
            el("div", { class: "settings-card-header" }, el("div", { class: "settings-card-title" }, icon(iconName, 18), el("h2", {}, title)), el("p", { class: "settings-card-subtitle" }, subtitle)),
            el("div", { class: "settings-card-body" }, ...children),
        );
    }

    _resetLayout() {
        this.store.updateSettings({ layout: { ...LAYOUT_DEFAULTS } }, { immediate: true });
        this.toast("Panel sizes reset", "Field drawer, split ratio and catalog width restored.", "success");
    }

    _saveNow() {
        this.store.saveSettings();
        this.toast("Settings saved", "The settings file has been written to disk.", "success");
    }

    _exportSettings() {
        download("bertxv-sim-settings.json", `${JSON.stringify(this.store.settings, null, 2)}\n`);
        this.toast("Settings exported", "Downloaded bertxv-sim-settings.json.", "success");
    }

    _resetAll() {
        if (!window.confirm("Reset every dashboard setting, including widget tabs and controller mappings?")) return;
        this.store.resetSettings();
        this.toast("Settings reset", "Defaults restored. The dashboard will apply them immediately.", "info");
    }

    _sync() {
        const settings = this.store.settings || {};
        const runtime = this.store.runtime || {};
        const layout = settings.layout || {};
        const vision = settings.vision || {};

        this.theme.set(settings.theme === "light" ? "light" : "dark");
        if (document.activeElement !== this.viewModeSelect) this.viewModeSelect.value = settings.viewMode || "2d";
        this.sidebarSwitch.set(Boolean(settings.sidebarCollapsed));
        this.logScrollSwitch.set(settings.autoScrollLogs !== false);

        const columns = Math.round(clamp(num(layout.diagnosticsColumns, 3), 1, 4));
        if (document.activeElement !== this.columnsRange.input) this.columnsRange.input.value = String(columns);
        setText(this.columnsRange.output, String(columns));

        const profiles = this.store.profileList();
        const signature = profiles.join("|");
        if (signature !== this.profileSignature) {
            this.profileSignature = signature;
            this.profileSelect.innerHTML = "";
            for (const profile of profiles) this.profileSelect.append(el("option", { value: profile }, profile));
        }
        const profile = runtime.profile || settings.profile || "default";
        if (document.activeElement !== this.profileSelect) this.profileSelect.value = profile;

        const rate = Math.round(num(settings.simRate, 50));
        if (document.activeElement !== this.simRate.input) this.simRate.input.value = String(rate);
        setText(this.simRate.output, `${rate} Hz`);

        this.alliance.set(this.store.alliance);
        if (document.activeElement !== this.stationSelect) this.stationSelect.value = String(this.store.station);
        if (document.activeElement !== this.logLevelSelect) this.logLevelSelect.value = settings.logLevel || "INFO";

        if (document.activeElement !== this.fovInput) this.fovInput.value = String(num(vision.fov, 70));
        if (document.activeElement !== this.maxDistanceInput) this.maxDistanceInput.value = String(num(vision.maxDistance, 8));

        const drawer = Math.round(clamp(num(layout.fieldDrawer, 336), 260, 620));
        const split = Math.round(clamp(num(layout.fieldSplit, 0.5) * 100, 22, 78));
        const catalog = Math.round(clamp(num(layout.ntCatalog, 320), 240, 520));
        if (document.activeElement !== this.drawerRange.input) this.drawerRange.input.value = String(drawer);
        if (document.activeElement !== this.splitRange.input) this.splitRange.input.value = String(split);
        if (document.activeElement !== this.ntRange.input) this.ntRange.input.value = String(catalog);
        setText(this.drawerRange.output, `${drawer} px`);
        setText(this.splitRange.output, `${split}%`);
        setText(this.ntRange.output, `${catalog} px`);

        this._syncMeta();
    }

    _syncMeta() {
        if (!this.metaList) return;
        const meta = this.store.meta || {};
        const ntStats = this.store.nt?.stats || {};
        const awareness = [
            ["Version", meta.app || "—"],
            ["Python", meta.python || "—"],
            ["Platform", meta.platform || "—"],
            ["PID", meta.pid ?? "—"],
            ["Uptime", meta.uptime ? `${fixed(meta.uptime, 0)} s` : "—"],
            ["Profiles", (meta.profiles || []).join(", ") || "default"],
            ["Settings file", meta.settingsPath || "—"],
            ["NT4 server", ntStats.serverRunning ? `port ${ntStats.port ?? 5810}` : "not running"],
            ["Dashboard", location.host || "—"],
        ];
        const signature = JSON.stringify(awareness);
        if (this.metaList.dataset.signature === signature) return;
        this.metaList.dataset.signature = signature;
        this.metaList.innerHTML = "";
        for (const [label, value] of awareness) {
            this.metaList.append(
                el("div", { class: "diagnostic-row" }, el("span", {}, label), el("strong", { class: "monospace", title: String(value) }, String(value))),
            );
        }
    }

    activate() {
        this.visible = true;
        this._sync();
    }

    deactivate() {
        this.visible = false;
    }

    update() {
        if (!this.root || !this.visible) return;
        this._sync();
    }

    destroy() {
        this.deactivate();
    }
}
