// Health, wiring and lifecycle diagnostics for the simulation dashboard.

import { debounce, el, fixed, formatUptime, icon, num, setText } from "./dom.js";

const STATUS_RANK = { error: 0, warn: 1, unknown: 2, info: 3, ok: 4 };
const STATUS_LABEL = { ok: "Healthy", info: "Info", warn: "Warning", error: "Error", unknown: "Unknown" };
const STATUS_ICON = { ok: "check", info: "info", warn: "warning", error: "error", unknown: "warning" };
const CATEGORY_ORDER = ["runtime", "subsystems", "controllers", "networktables", "vision", "halsim", "logging", "general"];
const CATEGORY_LABEL = {
    runtime: "Runtime",
    subsystems: "Subsystems",
    controllers: "Controllers",
    networktables: "NetworkTables",
    vision: "Vision",
    halsim: "HALSIM",
    logging: "Logging",
    general: "General",
};

function row(container, label, value, { kind = "", title = "" } = {}) {
    const valueNode = el("strong", { class: `diagnostic-value${kind ? ` ${kind}` : ""}`, title: title || undefined }, value);
    container.append(el("div", { class: "diagnostic-row" }, el("span", {}, label), valueNode));
    return valueNode;
}

function statCard(iconName, label, value, detail, tone = "") {
    const valueNode = el("strong", { class: "diagnostic-stat-value" }, value);
    const detailNode = el("span", { class: "diagnostic-stat-detail" }, detail);
    const card = el(
        "article",
        { class: `diagnostic-stat${tone ? ` tone-${tone}` : ""}` },
        el("div", { class: "diagnostic-stat-icon" }, icon(iconName, 18)),
        el("div", { class: "diagnostic-stat-body" }, el("span", { class: "diagnostic-stat-label" }, label), valueNode, detailNode),
    );
    return { card, valueNode, detailNode };
}

export class DiagnosticsView {
    constructor(store, toast) {
        this.store = store;
        this.toast = toast;
        this.visible = false;
        this.statusFilter = "all";
        this.search = "";
        this.checkSignature = "";
        this.detailsSignature = "";
        this.searchDebounced = debounce(() => {
            this.search = this.searchInput?.value || "";
            this.checkSignature = "";
            this._renderChecks();
        }, 120);
    }

    mount(root) {
        this.root = root;

        this.refreshButton = el(
            "button",
            {
                class: "button button-tonal",
                onclick: () => {
                    this.store.refreshDiagnostics();
                    this.toast("Diagnostics", "Requested a fresh health report.", "info");
                },
            },
            icon("refresh", 17),
            "Refresh",
        );

        const header = el(
            "div",
            { class: "view-header" },
            el(
                "div",
                { class: "view-title" },
                el("p", { class: "eyebrow" }, "Self checks"),
                el("h1", {}, "Diagnostics"),
                el("p", { class: "view-subtitle" }, "Robot loop, subsystems, controllers, NetworkTables, cameras and HALSIM in one report."),
            ),
            el("div", { class: "toolbar-group" }, el("span", { class: "badge badge-muted", id: "diagUpdated" }, "waiting"), this.refreshButton),
        );

        this.summary = el("div", { class: "diagnostics-summary" });
        this.overall = statCard("health", "Overall", "—", "Waiting for the first report");
        this.checksStat = statCard("check", "Checks", "—", "—");
        this.loopStat = statCard("power", "Loop", "—", "—");
        this.controllerStat = statCard("gamepad", "Controllers", "—", "—");
        this.ntStat = statCard("network", "NetworkTables", "—", "—");
        this.visionStat = statCard("camera", "Vision", "—", "—");
        this.summary.append(
            this.overall.card,
            this.checksStat.card,
            this.loopStat.card,
            this.controllerStat.card,
            this.ntStat.card,
            this.visionStat.card,
        );

        this.statusSelect = el("select", { class: "select compact-select", "aria-label": "Filter checks by status" });
        for (const [value, label] of [
            ["all", "All checks"],
            ["problems", "Problems"],
            ["errors", "Errors only"],
            ["ok", "Healthy only"],
        ]) {
            this.statusSelect.append(el("option", { value }, label));
        }
        this.statusSelect.addEventListener("change", () => {
            this.statusFilter = this.statusSelect.value;
            this.checkSignature = "";
            this._renderChecks();
        });

        this.searchInput = el("input", {
            class: "input search-input",
            type: "search",
            placeholder: "Search checks, subsystems, details…",
            "aria-label": "Search diagnostics",
        });
        this.searchInput.addEventListener("input", () => this.searchDebounced());

        this.checkSummary = el("span", { class: "badge badge-muted" }, "0 checks");
        this.checkList = el("div", { class: "check-list", role: "list" });
        this.checkEmpty = el("div", { class: "empty-state small" }, "No checks match this filter.");

        this.checkCard = el(
            "section",
            { class: "diagnostics-card diagnostics-checks" },
            el(
                "div",
                { class: "diagnostics-card-header" },
                el("div", { class: "diagnostics-card-title" }, icon("check", 18), el("h2", {}, "Checks"), this.checkSummary),
                el("div", { class: "diagnostics-filters" }, this.statusSelect, this.searchInput),
            ),
            this.checkList,
            this.checkEmpty,
        );

        const runtimeCard = this._card("Runtime", "power");
        this.runtimeBody = runtimeCard.body;
        const subsystemCard = this._card("Subsystems", "cube");
        this.subsystemBody = subsystemCard.body;
        const controllerCard = this._card("Controllers", "gamepad");
        this.controllerBody = controllerCard.body;
        const ntCard = this._card("NetworkTables", "network");
        this.ntBody = ntCard.body;
        const visionCard = this._card("Cameras & vision", "camera");
        this.visionBody = visionCard.body;
        const halsimCard = this._card("HALSIM & power", "power");
        this.halsimBody = halsimCard.body;
        const loggingCard = this._card("Logging", "logs");
        this.loggingBody = loggingCard.body;

        this.details = el(
            "div",
            { class: "diagnostics-details" },
            runtimeCard.card,
            subsystemCard.card,
            controllerCard.card,
            ntCard.card,
            visionCard.card,
            halsimCard.card,
            loggingCard.card,
        );

        const layout = el("div", { class: "diagnostics-layout" }, this.checkCard, this.details);
        root.append(header, this.summary, layout);

        this._applyColumns();
        this.update();
        return root;
    }

    _card(title, iconName) {
        const body = el("div", { class: "diagnostics-card-body" });
        const card = el(
            "section",
            { class: "diagnostics-card" },
            el("div", { class: "diagnostics-card-header" }, el("div", { class: "diagnostics-card-title" }, icon(iconName, 17), el("h2", {}, title))),
            body,
        );
        return { card, body };
    }

    _data() {
        const data = this.store.diagnostics;
        return data && typeof data === "object" && data.checks ? data : null;
    }

    _applyColumns() {
        const columns = Math.max(1, Math.min(4, Math.round(num(this.store.settings.layout?.diagnosticsColumns, 3))));
        this.details?.style.setProperty("--diag-columns", String(columns));
    }

    _checked(check) {
        if (this.statusFilter === "errors" && check.status !== "error") return false;
        if (this.statusFilter === "ok" && check.status !== "ok") return false;
        if (this.statusFilter === "problems" && check.status !== "error" && check.status !== "warn") return false;
        const needle = this.search.trim().toLowerCase();
        if (!needle) return true;
        return `${check.label} ${check.detail} ${check.category} ${check.id}`.toLowerCase().includes(needle);
    }

    _renderChecks() {
        if (!this.checkList) return;
        const data = this._data();
        if (!data) {
            this.checkList.innerHTML = "";
            this.checkSummary.textContent = "0 checks";
            this.checkEmpty.hidden = false;
            this.checkEmpty.textContent = "Waiting for the robot diagnostics report…";
            return;
        }
        const checks = [...(data.checks || [])].sort((a, b) => {
            const rank = (STATUS_RANK[a.status] ?? 9) - (STATUS_RANK[b.status] ?? 9);
            if (rank !== 0) return rank;
            const category = CATEGORY_ORDER.indexOf(a.category) - CATEGORY_ORDER.indexOf(b.category);
            if (category !== 0) return category;
            return String(a.label).localeCompare(String(b.label));
        });
        const visible = checks.filter((check) => this._checked(check));
        const signature = JSON.stringify(visible.map((check) => [check.id, check.status, check.detail, check.label])) + `|${checks.length}`;
        this.checkSummary.textContent = `${visible.length} of ${checks.length} checks`;
        this.checkEmpty.hidden = visible.length > 0;
        if (signature === this.checkSignature) return;
        this.checkSignature = signature;

        const fragment = document.createDocumentFragment();
        for (const check of visible) {
            const status = STATUS_LABEL[check.status] ? check.status : "unknown";
            const node = el(
                "article",
                { class: `check-row status-${status}`, role: "listitem", dataset: { id: check.id } },
                el("span", { class: `check-icon status-${status}` }, icon(STATUS_ICON[status], 16)),
                el(
                    "div",
                    { class: "check-main" },
                    el(
                        "div",
                        { class: "check-head" },
                        el("strong", {}, check.label || check.id),
                        el("span", { class: "check-category" }, CATEGORY_LABEL[check.category] || check.category || "general"),
                        el("span", { class: `badge ${status === "ok" ? "badge-success" : status === "error" ? "badge-danger" : status === "warn" ? "badge-warning" : "badge-muted"}` }, STATUS_LABEL[status]),
                    ),
                    el("span", { class: "check-detail" }, check.detail || "No detail reported"),
                ),
            );
            fragment.append(node);
        }
        this.checkList.innerHTML = "";
        this.checkList.append(fragment);
    }

    _renderSummary(data) {
        const runtime = data?.runtime || {};
        const summary = data?.summary || {};
        const status = summary.status || "warn";
        const checks = data?.checks || [];
        const errors = Number(summary.errors) || 0;
        const warnings = Number(summary.warnings) || 0;
        const ports = data?.controllers?.ports || [];
        const active = ports.filter((port) => port.active).length;
        const topics = data?.networktables?.topics ?? 0;
        const cameras = data?.vision?.cameras ?? 0;
        const tags = data?.vision?.visibleTags ?? 0;

        this.overall.card.dataset.status = status;
        setText(this.overall.valueNode, STATUS_LABEL[status] || "Unknown");
        setText(
            this.overall.detailNode,
            data ? `${checks.length} checks · ${formatUptime(data.uptime)} uptime` : "Waiting for the first report",
        );
        this.checksStat.card.dataset.status = errors ? "error" : warnings ? "warn" : "ok";
        setText(this.checksStat.valueNode, `${errors} / ${warnings}`);
        setText(this.checksStat.detailNode, "errors / warnings");
        this.loopStat.card.dataset.status = runtime.loopHz ? "ok" : "warn";
        setText(this.loopStat.valueNode, `${fixed(runtime.loopHz, 1)} Hz`);
        setText(this.loopStat.detailNode, runtime.started ? `${runtime.mode || "disabled"} · ${runtime.enabled ? "enabled" : "disabled"}` : "loop stopped");
        this.controllerStat.card.dataset.status = active ? "ok" : "warn";
        setText(this.controllerStat.valueNode, `${active} / ${ports.length}`);
        setText(this.controllerStat.detailNode, "active / configured ports");
        this.ntStat.card.dataset.status = data?.networktables?.stats?.serverRunning ? "ok" : "warn";
        setText(this.ntStat.valueNode, String(topics));
        setText(this.ntStat.detailNode, `${data?.networktables?.connections ?? 0} client connections`);
        this.visionStat.card.dataset.status = cameras && tags ? "ok" : cameras ? "warn" : "warn";
        setText(this.visionStat.valueNode, `${cameras} · ${tags}`);
        setText(this.visionStat.detailNode, "cameras · visible tags");

        const updated = document.getElementById("diagUpdated");
        if (updated) setText(updated, data ? `updated ${new Date((data.time || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour12: false })}` : "waiting");
    }

    _renderDetails(data) {
        const signature = JSON.stringify(data);
        if (signature === this.detailsSignature) return;
        this.detailsSignature = signature;
        this._applyColumns();

        const runtime = data?.runtime || {};
        const pose = runtime.pose || {};
        const estimate = runtime.estimate || {};
        const health = runtime.health || {};
        this.runtimeBody.innerHTML = "";
        row(this.runtimeBody, "Loop", runtime.started ? `${fixed(runtime.loopHz, 1)} Hz · ${runtime.loopHz ? "running" : "starting"}` : "stopped", {
            kind: runtime.started && runtime.robotAlive ? "ok" : "warn",
        });
        row(this.runtimeBody, "Mode", `${runtime.mode || "disabled"}${runtime.enabled ? " · enabled" : " · disabled"}`, {
            kind: runtime.enabled ? "ok" : "",
        });
        row(this.runtimeBody, "Profile", runtime.profile || "—");
        row(this.runtimeBody, "Alliance", `${runtime.alliance || "blue"} · station ${runtime.station ?? 1}`);
        row(this.runtimeBody, "Drivetrain", runtime.kind ? `${runtime.kind} · ${runtime.modules || 0} modules` : "not detected");
        row(this.runtimeBody, "True pose", pose.x === undefined ? "—" : `${fixed(pose.x, 2)}, ${fixed(pose.y, 2)} m · ${fixed(pose.heading, 1)}°`);
        row(
            this.runtimeBody,
            "Estimated",
            estimate.x === undefined ? "waiting" : `${fixed(estimate.x, 2)}, ${fixed(estimate.y, 2)} m · ${fixed(estimate.heading, 1)}°`,
        );
        row(this.runtimeBody, "Sim time", `${fixed(runtime.simTime, 1)} s · rate ${fixed(runtime.simRate, 0)} Hz`);
        row(this.runtimeBody, "Threads", `${runtime.robotAlive ? "robot ✓" : "robot ✗"} · ${runtime.driverAlive ? "driver ✓" : "driver ✗"}`, {
            kind: runtime.robotAlive && runtime.driverAlive ? "ok" : "warn",
        });
        row(this.runtimeBody, "Restarts", String(runtime.restarts ?? 0));
        row(this.runtimeBody, "Health", health.fatal ? "fatal fault latched" : "nominal", { kind: health.fatal ? "error" : "ok" });
        if (runtime.error) row(this.runtimeBody, "Error", String(runtime.error), { kind: "error", title: String(runtime.error) });

        this.subsystemBody.innerHTML = "";
        const subsystems = data?.subsystems || [];
        if (!subsystems.length) {
            this.subsystemBody.append(el("p", { class: "muted small" }, "No subsystems registered with the CommandScheduler."));
        } else {
            const table = el("div", { class: "diagnostic-table" });
            table.append(
                el(
                    "div",
                    { class: "diagnostic-table-row head" },
                    el("span", {}, "Subsystem"),
                    el("span", {}, "State"),
                    el("span", {}, "Command"),
                ),
            );
            for (const subsystem of subsystems) {
                const state = !subsystem.initialized ? "initializing" : subsystem.enabled ? "ready" : "disabled";
                table.append(
                    el(
                        "div",
                        { class: "diagnostic-table-row" },
                        el("span", { class: "diagnostic-name" }, subsystem.name || "—", el("small", {}, subsystem.type || "")),
                        el("span", { class: `badge ${subsystem.initialized && subsystem.enabled ? "badge-success" : "badge-warning"}` }, state),
                        el("span", { class: "diagnostic-command", title: subsystem.currentCommand || subsystem.defaultCommand || "" }, subsystem.currentCommand || subsystem.defaultCommand || "idle"),
                    ),
                );
            }
            this.subsystemBody.append(table);
        }

        this.controllerBody.innerHTML = "";
        const ports = data?.controllers?.ports || [];
        if (!ports.length) {
            this.controllerBody.append(el("p", { class: "muted small" }, "No controller provider is registered."));
        } else {
            for (const port of ports) {
                const status = port.error ? "error" : port.active ? "active" : port.status === "waiting" ? "waiting" : "disabled";
                row(
                    this.controllerBody,
                    `Port ${port.port} · ${port.name || "Controller"}`,
                    `${port.mode || "disabled"} · ${status}${port.hostName ? ` · ${port.hostName}` : ""}`,
                    { kind: port.error ? "error" : port.active ? "ok" : "warn", title: port.error || "" },
                );
            }
        }

        this.ntBody.innerHTML = "";
        const ntStats = data?.networktables?.stats || {};
        row(this.ntBody, "Topics", String(data?.networktables?.topics ?? ntStats.topics ?? 0), { kind: "ok" });
        row(this.ntBody, "Choosers", String((data?.networktables?.choosers || []).length));
        row(this.ntBody, "Server", ntStats.serverRunning ? `port ${ntStats.port ?? 5810}` : "not running", {
            kind: ntStats.serverRunning ? "ok" : "warn",
        });
        row(this.ntBody, "Connections", String(data?.networktables?.connections ?? 0));
        row(this.ntBody, "Publish / subscribe", `${ntStats.publishers ?? 0} / ${ntStats.subscribers ?? 0}`);
        if (ntStats.error) row(this.ntBody, "Error", String(ntStats.error), { kind: "error" });

        this.visionBody.innerHTML = "";
        const cameras = data?.vision?.observations || [];
        row(this.visionBody, "Cameras", String(data?.vision?.cameras ?? cameras.length), { kind: cameras.length ? "ok" : "warn" });
        row(this.visionBody, "Visible tags", String(data?.vision?.visibleTags ?? 0));
        if (!cameras.length) {
            this.visionBody.append(el("p", { class: "muted small" }, "No simulated camera has produced an observation yet."));
        } else {
            for (const camera of cameras) {
                const tags = camera.tags || [];
                row(
                    this.visionBody,
                    camera.camera || "camera",
                    `${fixed(camera.fov, 0)}° · ${tags.length} tag${tags.length === 1 ? "" : "s"}`,
                    { kind: tags.length ? "ok" : "warn" },
                );
                if (tags.length) {
                    const list = el("div", { class: "diagnostic-tags" });
                    for (const tag of tags.slice(0, 6)) {
                        list.append(el("span", { class: "chip" }, `#${tag.id}`, el("small", {}, `${fixed(tag.distance, 1)} m`)));
                    }
                    this.visionBody.append(list);
                }
            }
        }

        this.halsimBody.innerHTML = "";
        const halsim = data?.halsim || {};
        row(this.halsimBody, "Driver station", halsim.dsAttached ? "attached" : "not attached", { kind: halsim.dsAttached ? "ok" : "warn" });
        row(this.halsimBody, "DS mode", `${halsim.mode || "disabled"} · ${halsim.enabled ? "enabled" : "disabled"}`, {
            kind: halsim.enabled ? "ok" : "",
        });
        row(this.halsimBody, "Alliance", halsim.alliance || "—");
        row(this.halsimBody, "Battery", `${fixed(halsim.voltage, 2)} V`, {
            kind: halsim.brownedOut ? "error" : num(halsim.voltage) > 0 && num(halsim.voltage) < 10 ? "warn" : "ok",
        });
        row(this.halsimBody, "CPU temperature", `${fixed(halsim.temperature, 1)} °C`);
        row(this.halsimBody, "CAN bus", `${fixed(halsim.canUtilization, 1)} % · ${halsim.canTxFull ?? 0} TX full`, {
            kind: num(halsim.canUtilization) >= 85 ? "warn" : "ok",
        });
        row(this.halsimBody, "Joysticks", (halsim.joysticks || []).length ? (halsim.joysticks || []).map((port) => `#${port}`).join(", ") : "none");
        row(this.halsimBody, "Brownout", halsim.brownedOut ? "detected" : "clear", { kind: halsim.brownedOut ? "error" : "ok" });

        this.loggingBody.innerHTML = "";
        const logging = data?.logging || {};
        const levels = logging.levels || {};
        row(this.loggingBody, "Buffered", String(logging.buffered ?? 0), { kind: "ok" });
        row(this.loggingBody, "Threshold", logging.threshold || this.store.settings.logLevel || "INFO");
        row(
            this.loggingBody,
            "Levels",
            ["TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "FATAL"]
                .map((level) => `${level.slice(0, 1)}${level.slice(1).toLowerCase()} ${levels[level] ?? 0}`)
                .join(" · "),
        );
        row(this.loggingBody, "Listeners", String(logging.listeners ?? 0));
        row(this.loggingBody, "Dropped", String(logging.dropped ?? 0), { kind: Number(logging.dropped) ? "warn" : "ok" });
        if (data?.error) row(this.loggingBody, "Collector error", String(data.error), { kind: "error" });
    }

    _render() {
        const data = this._data();
        this._renderSummary(data);
        this._renderChecks();
        if (data) this._renderDetails(data);
    }

    activate() {
        this.visible = true;
        this.update();
    }

    deactivate() {
        this.visible = false;
    }

    update() {
        if (!this.root || !this.visible) return;
        this._render();
    }

    destroy() {
        this.deactivate();
    }
}
