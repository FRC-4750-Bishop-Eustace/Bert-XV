// Six-port controller passthrough UI (physical, keyboard, sliders, virtual).

import { clamp, el, fixed, icon, num, setText } from "./dom.js";

const MODES = [
    ["disabled", "Disabled"],
    ["physical", "Physical"],
    ["keyboard", "Keyboard"],
    ["slider", "Sliders"],
    ["virtual", "Virtual"],
];

const TYPES = [
    ["xbox", "Xbox"],
    ["ps4", "PlayStation 4"],
    ["ps5", "PlayStation 5"],
    ["stadia", "Stadia"],
    ["joystick", "Joystick"],
    ["generic", "Generic HID"],
];

const AXIS_LABELS = ["Left X", "Left Y", "Right X", "Right Y", "Left trigger", "Right trigger", "Axis 6", "Axis 7"];
const POV_DIRECTIONS = [
    ["up", "Up", 0],
    ["right", "Right", 90],
    ["down", "Down", 180],
    ["left", "Left", 270],
];

const DEFAULT_KEYBOARD = {
    axes: {
        0: { negative: "KeyA", positive: "KeyD" },
        1: { negative: "KeyS", positive: "KeyW" },
        2: { negative: "ArrowLeft", positive: "ArrowRight" },
        3: { negative: "ArrowDown", positive: "ArrowUp" },
        4: { negative: "KeyQ", positive: "KeyE" },
        5: { negative: "KeyZ", positive: "KeyC" },
    },
    buttons: {
        1: "Space",
        2: "ShiftLeft",
        3: "KeyF",
        4: "KeyG",
        5: "KeyR",
        6: "KeyV",
    },
    povs: {
        0: { up: "KeyI", right: "KeyL", down: "KeyK", left: "KeyJ" },
    },
};

function mergedKeyboard(config = {}) {
    const saved = config && typeof config === "object" ? config : {};
    return {
        axes: { ...structuredClone(DEFAULT_KEYBOARD.axes), ...(saved.axes || {}) },
        buttons: { ...DEFAULT_KEYBOARD.buttons, ...(saved.buttons || {}) },
        povs: { ...structuredClone(DEFAULT_KEYBOARD.povs), ...(saved.povs || {}) },
    };
}

function keyLabel(code) {
    if (!code) return "—";
    return String(code)
        .replace(/^Key/, "")
        .replace(/^Digit/, "")
        .replace("Arrow", "←→"[0] === "←" ? "Arrow " : "Arrow ")
        .replace("ShiftLeft", "L Shift")
        .replace("ShiftRight", "R Shift")
        .replace("ControlLeft", "L Ctrl")
        .replace("ControlRight", "R Ctrl")
        .replace("Space", "Space");
}

function gamepadPov(buttons) {
    const up = Boolean(buttons[12]?.pressed);
    const down = Boolean(buttons[13]?.pressed);
    const left = Boolean(buttons[14]?.pressed);
    const right = Boolean(buttons[15]?.pressed);
    if (up && !down) return right ? 45 : left ? 315 : 0;
    if (down && !up) return right ? 135 : left ? 225 : 180;
    if (right) return 90;
    if (left) return 270;
    return -1;
}

function isTypingTarget(target) {
    if (!(target instanceof HTMLElement)) return false;
    const tag = target.tagName;
    return tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || target.isContentEditable;
}

function bindingSignature(binding) {
    return `${binding.kind}:${binding.index}:${binding.side || ""}`;
}

export class ControllersView {
    constructor(store, toast) {
        this.store = store;
        this.toast = toast;
        this.visible = false;
        this.cards = [];
        this.local = Array.from({ length: 6 }, () => ({
            axes: new Float32Array(8),
            buttons: new Set(),
            pov: -1,
            initialized: false,
        }));
        this.pressed = new Set();
        this.capture = null;
        this.gamepads = [];
        this.gamepadSignature = new Map();
        this.lastPoll = 0;
        this.pollTimer = 0;
        this.keyboardDirty = new Set();
        this._onKeyDown = (event) => this._handleKeyDown(event);
        this._onKeyUp = (event) => this._handleKeyUp(event);
        this._onGamepad = () => this._refreshGamepads();
    }

    mount(root) {
        this.root = root;
        const header = el(
            "div",
            { class: "view-header" },
            el(
                "div",
                { class: "view-title" },
                el("p", { class: "eyebrow" }, "HALSIM passthrough"),
                el("h1", {}, "Controllers"),
                el("p", { class: "view-subtitle" }, "Six HID ports fed to the real robot code. Mix physical gamepads, keyboard, sliders and virtual controls."),
            ),
            el(
                "div",
                { class: "toolbar-group" },
                el("span", { class: "keyboard-capture-pill", id: "keyboardCapturePill", hidden: true }, icon("gamepad", 16), "Keyboard capture active"),
                el("button", { class: "button button-tonal", onclick: () => this._refreshGamepads(true) }, icon("refresh", 18), "Scan gamepads"),
            ),
        );

        this.banner = el("div", { class: "info-banner" }, icon("info", 18), el("span", {}, "Every control source writes into the same simulated HID device, so the robot code cannot tell them apart."));
        this.grid = el("div", { class: "controller-grid" });
        for (let port = 0; port < 6; port += 1) this._buildCard(port);

        root.append(header, this.banner, this.grid);
        document.addEventListener("keydown", this._onKeyDown, true);
        document.addEventListener("keyup", this._onKeyUp, true);
        window.addEventListener("gamepadconnected", this._onGamepad);
        window.addEventListener("gamepaddisconnected", this._onGamepad);
        this.update();
        this._refreshGamepads();
        // Physical gamepads must keep feeding HALSIM while other views are
        // open, so polling starts with the dashboard rather than the view.
        this._schedulePoll();
        return root;
    }

    _buildCard(port) {
        const local = this.local[port];
        const card = { port, refs: {}, config: {}, signature: "" };
        const nameInput = el("input", {
            class: "controller-name",
            value: `Controller ${port}`,
            "aria-label": `Controller ${port} name`,
            onchange: (event) => this.store.configureController(port, { name: event.target.value.trim() || `Controller ${port}` }),
        });
        const statusDot = el("span", { class: "status-dot" });
        const statusLabel = el("span", { class: "controller-status" }, "Disabled");
        const statusPill = el("span", { class: "badge badge-muted" }, "disabled");
        card.refs.name = nameInput;
        card.refs.statusDot = statusDot;
        card.refs.statusLabel = statusLabel;
        card.refs.statusPill = statusPill;

        const modeSelect = el("select", { class: "select compact-select", "aria-label": `Controller ${port} mode` });
        for (const [value, label] of MODES) modeSelect.append(el("option", { value }, label));
        modeSelect.addEventListener("change", () => this.store.configureController(port, { mode: modeSelect.value }));
        card.refs.mode = modeSelect;

        const typeSelect = el("select", { class: "select compact-select", "aria-label": `Controller ${port} type` });
        for (const [value, label] of TYPES) typeSelect.append(el("option", { value }, label));
        typeSelect.addEventListener("change", () => this.store.configureController(port, { type: typeSelect.value }));
        card.refs.type = typeSelect;

        const enabledSwitch = el("button", {
            class: "switch",
            role: "switch",
            "aria-checked": "true",
            "aria-label": `Enable controller ${port}`,
            onclick: () => this.store.configureController(port, { enabled: !card.config.enabled }),
        });
        card.refs.enabled = enabledSwitch;

        const chips = el("div", { class: "controller-chips" });
        card.refs.chips = chips;

        const physical = this._buildPhysical(port, card);
        const keyboard = this._buildKeyboard(port, card);
        const virtual = this._buildVirtual(port, card);

        const values = el("div", { class: "controller-values" });
        const axes = el("div", { class: "axis-readout" });
        const buttons = el("div", { class: "button-readout" });
        for (let axis = 0; axis < 8; axis += 1) {
            const fill = el("i", {});
            const value = el("span", { class: "monospace" }, "0.00");
            axes.append(
                el(
                    "div",
                    { class: "axis-line", dataset: { axis } },
                    el("span", { class: "axis-name" }, AXIS_LABELS[axis]),
                    el("div", { class: "axis-track" }, fill),
                    value,
                ),
            );
            card.refs[`axisFill${axis}`] = fill;
            card.refs[`axisValue${axis}`] = value;
        }
        for (let button = 1; button <= 16; button += 1) {
            buttons.append(el("span", { class: "key-chip", dataset: { button } }, String(button)));
        }
        card.refs.buttons = buttons;
        values.append(axes, buttons);

        const error = el("p", { class: "controller-error", hidden: true });
        card.refs.error = error;

        const header = el(
            "div",
            { class: "controller-card-header" },
            el("span", { class: "port-badge" }, String(port)),
            el("div", { class: "controller-title" }, nameInput, el("div", { class: "controller-status-row" }, statusDot, statusLabel, statusPill)),
            el("div", { class: "controller-header-actions" }, enabledSwitch),
        );

        const controls = el(
            "div",
            { class: "controller-config" },
            el("label", { class: "field" }, el("span", {}, "Mode"), modeSelect),
            el("label", { class: "field" }, el("span", {}, "Type"), typeSelect),
        );

        const element = el(
            "article",
            { class: "controller-card", dataset: { port: String(port) } },
            header,
            controls,
            chips,
            physical.element,
            keyboard.element,
            virtual.element,
            values,
            error,
        );
        card.element = element;
        card.refs.physical = physical.element;
        card.refs.keyboard = keyboard.element;
        card.refs.virtual = virtual.element;
        card.refs.keyboardBody = keyboard.body;
        card.refs.physicalSelect = physical.select;
        card.refs.physicalInfo = physical.info;
        card.refs.physicalButton = physical.button;
        card.refs.sliderAxes = virtual.axes;
        card.refs.virtualButtons = virtual.buttons;
        card.refs.povPad = virtual.pov;
        this.cards.push(card);
        this.grid.append(element);
    }

    _buildPhysical(port, card) {
        const select = el("select", { class: "select", "aria-label": `Host gamepad for controller ${port}` });
        select.addEventListener("change", () => this.store.configureController(port, { gamepad: Number(select.value), mode: "physical" }));
        const info = el("span", { class: "muted small" }, "Press a button on a gamepad, then scan.");
        const button = el(
            "button",
            {
                class: "button button-tonal",
                onclick: () => {
                    this._refreshGamepads(true);
                    const index = this.gamepads[0]?.index ?? -1;
                    if (index < 0) {
                        this.toast("No host gamepad", "Connect a gamepad and press one of its buttons.", "warning");
                        return;
                    }
                    this.store.configureController(port, { mode: "physical", gamepad: index });
                    this.toast("Physical gamepad bound", `Port ${port} is listening to gamepad ${index}.`, "success");
                },
            },
            icon("gamepad", 16),
            "Use this gamepad",
        );
        const element = el(
            "div",
            { class: "controller-panel", dataset: { panel: "physical" } },
            el("div", { class: "panel-grid" }, el("label", { class: "field" }, el("span", {}, "Host gamepad"), select), info),
            button,
        );
        return { element, select, info, button };
    }

    _buildKeyboard(port, card) {
        const body = el("div", { class: "keyboard-mapping" });
        const element = el(
            "div",
            { class: "controller-panel", dataset: { panel: "keyboard" } },
            el("p", { class: "muted small" }, "Click a key, then press the key you want to bind. Capture blocks browser shortcuts while this view is open."),
            body,
            el(
                "button",
                {
                    class: "button button-text",
                    onclick: () => {
                        this.store.configureController(port, { keyboard: structuredClone(DEFAULT_KEYBOARD) });
                        this.toast("Keyboard mapping reset", `Port ${port} uses the default drive mapping.`, "info");
                    },
                },
                icon("reset", 15),
                "Reset mapping",
            ),
        );
        return { element, body };
    }

    _buildVirtual(port, card) {
        const local = this.local[port];
        const axes = el("div", { class: "slider-stack" });
        for (let axis = 0; axis < 8; axis += 1) {
            const range = el("input", { type: "range", min: "-1", max: "1", step: "0.01", value: "0", "aria-label": `Axis ${axis}` });
            const output = el("span", { class: "monospace" }, "0.00");
            range.addEventListener("input", () => {
                local.axes[axis] = Number(range.value);
                local.initialized = true;
                output.textContent = fixed(range.value, 2);
                this._flushLocal(port);
            });
            axes.append(
                el("label", { class: "slider-row" }, el("span", { class: "axis-name" }, AXIS_LABELS[axis]), range, output),
            );
            card.refs[`slider${axis}`] = range;
            card.refs[`sliderOut${axis}`] = output;
        }

        const buttons = el("div", { class: "virtual-buttons" });
        for (let button = 1; button <= 16; button += 1) {
            const node = el("button", {
                class: "virtual-button",
                type: "button",
                dataset: { button: String(button) },
                onclick: () => {
                    const set = local.buttons;
                    if (set.has(button)) set.delete(button);
                    else set.add(button);
                    node.classList.toggle("active", set.has(button));
                    node.setAttribute("aria-pressed", String(set.has(button)));
                    local.initialized = true;
                    this._flushLocal(port);
                },
            }, String(button));
            buttons.append(node);
            card.refs[`virtualButton${button}`] = node;
        }

        const pov = el("div", { class: "pov-pad" });
        const directions = [
            [315, "NW", 0, 0],
            [0, "N", 0, 1],
            [45, "NE", 0, 2],
            [270, "W", 1, 0],
            [-1, "•", 1, 1],
            [90, "E", 1, 2],
            [225, "SW", 2, 0],
            [180, "S", 2, 1],
            [135, "SE", 2, 2],
        ];
        for (const [angle, label, row, column] of directions) {
            const node = el("button", {
                class: `pov-button${angle < 0 ? " center" : ""}`,
                type: "button",
                style: { gridRow: String(row + 1), gridColumn: String(column + 1) },
                onclick: () => {
                    local.pov = angle;
                    for (const child of pov.children) child.classList.toggle("active", Number(child.dataset.angle) === angle);
                    local.initialized = true;
                    this._flushLocal(port);
                },
                dataset: { angle: String(angle) },
            }, label);
            pov.append(node);
        }
        const povLabel = el("span", { class: "badge badge-muted" }, "POV −1");
        card.refs.povLabel = povLabel;

        const element = el(
            "div",
            { class: "controller-panel", dataset: { panel: "virtual" } },
            el("div", { class: "panel-heading" }, el("span", {}, "Axes"), el("span", { class: "muted small" }, "−1 … +1")),
            axes,
            el("div", { class: "panel-heading" }, el("span", {}, "Buttons"), el("span", { class: "muted small" }, "1 … 16")),
            buttons,
            el("div", { class: "panel-heading" }, el("span", {}, "POV"), povLabel),
            el("div", { class: "pov-wrap" }, pov),
        );
        return { element, axes, buttons, pov };
    }

    _applyLocalConfig(card, config) {
        if (!config) return;
        const local = this.local[card.port];
        if (!local.initialized && config.sliders && typeof config.sliders === "object") {
            for (const [key, value] of Object.entries(config.sliders.axes || {})) {
                const index = Number(key);
                if (index >= 0 && index < 8) {
                    local.axes[index] = clamp(value, -1, 1);
                    const range = card.refs[`slider${index}`];
                    const output = card.refs[`sliderOut${index}`];
                    if (range) range.value = String(local.axes[index]);
                    if (output) output.textContent = fixed(local.axes[index], 2);
                }
            }
            for (const key of Object.keys(config.sliders.buttons || {})) {
                if (config.sliders.buttons[key]) local.buttons.add(Number(key));
            }
            if (Number.isFinite(Number(config.sliders.pov))) local.pov = Number(config.sliders.pov);
            local.initialized = true;
        }
        for (let button = 1; button <= 16; button += 1) {
            const node = card.refs[`virtualButton${button}`];
            if (node) {
                node.classList.toggle("active", local.buttons.has(button));
                node.setAttribute("aria-pressed", String(local.buttons.has(button)));
            }
        }
        for (const node of card.refs.povPad?.children || []) {
            node.classList.toggle("active", Number(node.dataset.angle) === local.pov);
        }
        if (card.refs.povLabel) setText(card.refs.povLabel, `POV ${local.pov}`);
    }

    _renderKeyboard(card, config) {
        const mapping = mergedKeyboard(config.keyboard);
        const captureSignature = this.capture && this.capture.port === card.port ? `${this.capture.kind}:${this.capture.index}:${this.capture.side || ""}` : "";
        const signature = `${JSON.stringify(mapping)}|${captureSignature}`;
        if (card.signature === signature) return;
        card.signature = signature;
        const body = card.refs.keyboardBody;
        if (!body) return;
        body.innerHTML = "";

        const captureButton = (label, binding, text) => {
            const active = captureSignature === bindingSignature(binding);
            return el(
                "button",
                {
                    class: `key-binding${active ? " capturing" : ""}`,
                    type: "button",
                    onclick: () => this._beginCapture(card.port, binding),
                },
                el("span", { class: "key-binding-label" }, label),
                el("kbd", {}, active ? "Press a key…" : keyLabel(text)),
            );
        };

        const axisGrid = el("div", { class: "binding-grid" });
        for (let axis = 0; axis < 6; axis += 1) {
            const entry = mapping.axes[axis] || { negative: "", positive: "" };
            axisGrid.append(
                el(
                    "div",
                    { class: "binding-row" },
                    el("span", { class: "binding-name" }, AXIS_LABELS[axis]),
                    captureButton("−", { kind: "axis", index: axis, side: "negative" }, entry.negative),
                    captureButton("+", { kind: "axis", index: axis, side: "positive" }, entry.positive),
                ),
            );
        }
        body.append(el("div", { class: "panel-heading" }, el("span", {}, "Axes"), el("span", { class: "muted small" }, "negative / positive")), axisGrid);

        const buttonGrid = el("div", { class: "binding-buttons" });
        for (let button = 1; button <= 8; button += 1) {
            buttonGrid.append(captureButton(String(button), { kind: "button", index: button }, mapping.buttons[button] || ""));
        }
        body.append(el("div", { class: "panel-heading" }, el("span", {}, "Buttons"), el("span", { class: "muted small" }, "1 … 8")), buttonGrid);

        const pov = mapping.povs[0] || {};
        const povGrid = el("div", { class: "binding-buttons" });
        for (const [direction, label] of POV_DIRECTIONS) {
            povGrid.append(captureButton(label, { kind: "pov", index: 0, side: direction }, pov[direction] || ""));
        }
        body.append(el("div", { class: "panel-heading" }, el("span", {}, "POV"), el("span", { class: "muted small" }, "port 0")), povGrid);
    }

    _beginCapture(port, binding) {
        this.capture = { port, ...binding };
        const card = this.cards[port];
        if (card) card.signature = "";
        this.update();
        const pill = document.getElementById("keyboardCapturePill");
        if (pill) pill.hidden = false;
    }

    _cancelCapture() {
        this.capture = null;
        for (const card of this.cards) card.signature = "";
        this.update();
    }

    _handleKeyDown(event) {
        if (this.capture) {
            event.preventDefault();
            event.stopPropagation();
            if (event.code === "Escape") {
                this._cancelCapture();
                return;
            }
            if (event.repeat) return;
            const card = this.cards[this.capture.port];
            if (!card) return;
            const config = card.config || {};
            const keyboard = mergedKeyboard(config.keyboard);
            if (this.capture.kind === "axis") {
                keyboard.axes[this.capture.index] = keyboard.axes[this.capture.index] || {};
                keyboard.axes[this.capture.index][this.capture.side] = event.code;
            } else if (this.capture.kind === "button") {
                keyboard.buttons[this.capture.index] = event.code;
            } else if (this.capture.kind === "pov") {
                keyboard.povs[0] = keyboard.povs[0] || {};
                keyboard.povs[0][this.capture.side] = event.code;
            }
            this.store.configureController(this.capture.port, { keyboard });
            this.toast("Key bound", `${keyLabel(event.code)} → ${this.capture.kind} ${this.capture.index}`, "success");
            this.capture = null;
            card.signature = "";
            this.update();
            return;
        }

        if (event.repeat || isTypingTarget(event.target)) return;
        const keyboardPorts = this.cards.filter((card) => card.config.mode === "keyboard" && card.config.enabled);
        if (!keyboardPorts.length) return;
        if (event.code === "Escape" || event.ctrlKey || event.metaKey || event.altKey) return;
        // Only swallow keys that are actually mapped to a controller so normal
        // browser shortcuts keep working.
        if (!this._boundCodes(keyboardPorts).has(event.code)) return;
        event.preventDefault();
        this.pressed.add(event.code);
        for (const card of keyboardPorts) this.keyboardDirty.add(card.port);
        this._flushKeyboard();
    }

    _boundCodes(cards = this.cards) {
        const codes = new Set();
        for (const card of cards) {
            if (!card.config.enabled || card.config.mode !== "keyboard") continue;
            const mapping = mergedKeyboard(card.config.keyboard);
            for (const entry of Object.values(mapping.axes)) {
                if (entry?.negative) codes.add(entry.negative);
                if (entry?.positive) codes.add(entry.positive);
            }
            for (const code of Object.values(mapping.buttons)) {
                if (code) codes.add(code);
            }
            for (const entry of Object.values(mapping.povs)) {
                for (const code of Object.values(entry || {})) {
                    if (code) codes.add(code);
                }
            }
        }
        return codes;
    }

    _handleKeyUp(event) {
        if (!this.pressed.has(event.code)) return;
        this.pressed.delete(event.code);
        for (const card of this.cards) {
            if (card.config.mode === "keyboard" && card.config.enabled) this.keyboardDirty.add(card.port);
        }
        if (this.cards.some((card) => card.config.mode === "keyboard" && card.config.enabled) && !isTypingTarget(event.target)) {
            event.preventDefault();
        }
        this._flushKeyboard();
    }

    _flushKeyboard() {
        for (const port of this.keyboardDirty) {
            const card = this.cards[port];
            if (!card || !card.config.enabled || card.config.mode !== "keyboard") continue;
            const mapping = mergedKeyboard(card.config.keyboard);
            const axes = {};
            for (let index = 0; index < 6; index += 1) {
                const entry = mapping.axes[index] || {};
                let value = 0;
                if (entry.positive && this.pressed.has(entry.positive)) value += 1;
                if (entry.negative && this.pressed.has(entry.negative)) value -= 1;
                axes[index] = clamp(value, -1, 1);
            }
            const buttons = {};
            for (const [index, code] of Object.entries(mapping.buttons)) {
                if (code && this.pressed.has(code)) buttons[index] = true;
            }
            const pov = mapping.povs[0] || {};
            let povValue = -1;
            if (pov.up && this.pressed.has(pov.up)) povValue = 0;
            else if (pov.right && this.pressed.has(pov.right)) povValue = 90;
            else if (pov.down && this.pressed.has(pov.down)) povValue = 180;
            else if (pov.left && this.pressed.has(pov.left)) povValue = 270;
            this.store.controllerInput(port, { axes, buttons, povs: { 0: povValue }, connected: true, name: "Keyboard" });
        }
        this.keyboardDirty.clear();
    }

    _flushLocal(port) {
        const local = this.local[port];
        const card = this.cards[port];
        if (!card || !card.config.enabled || (card.config.mode !== "slider" && card.config.mode !== "virtual")) return;
        const axes = {};
        for (let index = 0; index < 8; index += 1) axes[index] = local.axes[index] || 0;
        const buttons = {};
        for (const button of local.buttons) buttons[button] = true;
        this.store.controllerInput(port, {
            axes,
            buttons,
            povs: { 0: local.pov },
            connected: true,
            name: card.config.mode === "slider" ? "Sliders" : "Virtual controller",
        });
    }

    _refreshGamepads(announce = false) {
        const pads = navigator.getGamepads ? [...navigator.getGamepads()].filter(Boolean) : [];
        this.gamepads = pads;
        for (const card of this.cards) {
            const select = card.refs.physicalSelect;
            if (!select) continue;
            const signature = pads.map((pad) => `${pad.index}:${pad.id}`).join("|");
            if (select.dataset.signature !== signature) {
                const current = card.config.gamepad;
                select.innerHTML = "";
                select.append(el("option", { value: "-1" }, "None"));
                for (const pad of pads) select.append(el("option", { value: String(pad.index) }, `${pad.index}: ${pad.id.slice(0, 34)}`));
                select.dataset.signature = signature;
                select.value = String(current ?? -1);
            }
            if (document.activeElement !== select && select.value !== String(card.config.gamepad ?? -1)) {
                select.value = String(card.config.gamepad ?? -1);
            }
            if (card.refs.physicalInfo) {
                const index = card.config.gamepad;
                const pad = index >= 0 ? pads.find((item) => item.index === index) : null;
                setText(card.refs.physicalInfo, pad ? `Detected: ${pad.id.slice(0, 52)}` : "No host gamepad detected. Connect one and press a button.");
            }
        }
        if (announce) {
            this.toast(
                pads.length ? "Gamepads found" : "No gamepads found",
                pads.length ? pads.map((pad) => `${pad.index}: ${pad.id}`).join(" · ") : "Connect a gamepad and press a button, then scan again.",
                pads.length ? "success" : "warning",
            );
        }
        this._pollGamepads(true);
    }

    _pollGamepads(force = false) {
        const now = performance.now();
        if (!force && now - this.lastPoll < 40) return;
        const pads = navigator.getGamepads ? [...navigator.getGamepads()].filter(Boolean) : [];
        this.gamepads = pads;
        const physical = this.cards.filter((card) => card.config.enabled && card.config.mode === "physical");
        if (!physical.length) return;
        this.lastPoll = now;
        for (const card of physical) {
            const index = card.config.gamepad;
            const pad = index >= 0 ? pads.find((item) => item.index === index) : null;
            if (!pad) {
                const key = `${card.port}:missing`;
                if (this.gamepadSignature.get(card.port) !== key || force) {
                    this.gamepadSignature.set(card.port, key);
                    this.store.controllerInput(card.port, { axes: {}, buttons: {}, povs: { 0: -1 }, connected: false, name: "" });
                }
                continue;
            }
            const axes = {};
            for (let axis = 0; axis < 8; axis += 1) axes[axis] = pad.axes[axis] ?? 0;
            const buttons = {};
            for (let button = 1; button <= 16; button += 1) {
                if (pad.buttons[button - 1]?.pressed) buttons[button] = true;
            }
            const pov = gamepadPov(pad.buttons);
            const signature = `${pad.index}:${pad.id}:${Object.entries(axes).map(([k, v]) => `${k}=${v.toFixed(2)}`).join(",")}:${Object.keys(buttons).join(",")}:${pov}`;
            if (signature === this.gamepadSignature.get(card.port)) continue;
            this.gamepadSignature.set(card.port, signature);
            this.store.controllerInput(card.port, { axes, buttons, povs: { 0: pov }, connected: true, name: pad.id.slice(0, 48) });
        }
    }

    _schedulePoll() {
        if (this.pollTimer) return;
        this.pollTimer = setInterval(() => this._pollGamepads(), 40);
    }

    _stopPoll() {
        if (this.pollTimer) clearInterval(this.pollTimer);
        this.pollTimer = 0;
    }

    activate() {
        this.visible = true;
        this.update();
        this._schedulePoll();
        const pill = document.getElementById("keyboardCapturePill");
        if (pill) pill.hidden = !(this.capture || this.cards.some((card) => card.config.mode === "keyboard" && card.config.enabled));
    }

    deactivate() {
        this.visible = false;
        this.capture = null;
        const pill = document.getElementById("keyboardCapturePill");
        if (pill) pill.hidden = true;
    }

    update() {
        if (!this.root) return;
        const ports = this.store.controllers?.ports || [];
        const keyboardActive = this.cards.some((card) => card.config.mode === "keyboard" && card.config.enabled);
        const pill = document.getElementById("keyboardCapturePill");
        if (pill) pill.hidden = !(this.visible && (keyboardActive || this.capture));

        for (const card of this.cards) {
            const state = ports.find((item) => item.port === card.port) || {};
            const config = state.config || {};
            card.config = { ...config, port: card.port };
            this._applyLocalConfig(card, config);

            if (document.activeElement !== card.refs.name) card.refs.name.value = state.name || config.name || `Controller ${card.port}`;
            if (document.activeElement !== card.refs.mode) card.refs.mode.value = config.mode || "disabled";
            if (document.activeElement !== card.refs.type) card.refs.type.value = config.type || "xbox";
            card.refs.enabled.setAttribute("aria-checked", String(config.enabled !== false));
            card.refs.enabled.classList.toggle("on", config.enabled !== false);
            setText(card.refs.statusLabel, state.statusLabel || "Disabled");
            setText(card.refs.statusPill, state.status || "disabled");
            card.refs.statusPill.className = `badge ${
                state.status === "active" || state.status === "connected"
                    ? "badge-success"
                    : state.status === "waiting"
                      ? "badge-warning"
                      : "badge-muted"
            }`;
            card.refs.statusDot.className = `status-dot ${state.status === "active" || state.status === "connected" ? "connected" : state.status === "waiting" ? "connecting" : ""}`;

            card.refs.chips.innerHTML = "";
            card.refs.chips.append(
                el("span", { class: `chip ${state.hardwareConnected ? "chip-success" : ""}` }, icon("link", 13), state.hardwareConnected ? "HALSIM connected" : "HALSIM absent"),
                el("span", { class: `chip ${state.hostConnected ? "chip-success" : ""}` }, icon("gamepad", 13), state.hostConnected ? state.hostName || "host active" : "no host input"),
                el("span", { class: "chip" }, icon("tune", 13), config.type || "xbox"),
            );

            const mode = config.mode || "disabled";
            card.element.dataset.mode = mode;
            card.refs.physical.hidden = mode !== "physical";
            card.refs.keyboard.hidden = mode !== "keyboard";
            card.refs.virtual.hidden = mode !== "slider" && mode !== "virtual";
            card.element.classList.toggle("is-disabled", config.enabled === false || mode === "disabled");
            card.refs.error.hidden = !state.error;
            if (state.error) setText(card.refs.error, state.error);

            this._renderKeyboard(card, config);

            const axes = state.axes || {};
            for (let axis = 0; axis < 8; axis += 1) {
                const value = clamp(num(axes[axis], this.local[card.port].axes[axis]), -1, 1);
                const fill = card.refs[`axisFill${axis}`];
                const label = card.refs[`axisValue${axis}`];
                if (fill) {
                    const ratio = Math.abs(value) * 50;
                    fill.style.left = value >= 0 ? "50%" : `${50 - ratio}%`;
                    fill.style.width = `${ratio}%`;
                    fill.classList.toggle("negative", value < 0);
                }
                if (label) setText(label, fixed(value, 2));
            }
            const pressed = state.buttons || {};
            for (let button = 1; button <= 16; button += 1) {
                card.refs.buttons.children[button - 1]?.classList.toggle("active", Boolean(pressed[button]));
            }
        }
    }

    destroy() {
        this.deactivate();
        this._stopPoll();
        document.removeEventListener("keydown", this._onKeyDown, true);
        document.removeEventListener("keyup", this._onKeyUp, true);
        window.removeEventListener("gamepadconnected", this._onGamepad);
        window.removeEventListener("gamepaddisconnected", this._onGamepad);
    }
}
