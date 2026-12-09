// WebSocket client and application store for the simulation dashboard.

import { clamp, uid } from "./dom.js";

function deepMerge(base, patch) {
    const result = { ...(base || {}) };
    for (const [key, value] of Object.entries(patch || {})) {
        const current = result[key];
        if (value && typeof value === "object" && !Array.isArray(value) && current && typeof current === "object" && !Array.isArray(current)) {
            result[key] = deepMerge(current, value);
        } else {
            result[key] = Array.isArray(value) ? [...value] : value;
        }
    }
    return result;
}

function socketUrl() {
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${location.host}/ws`;
}

export class Store {
    constructor() {
        this.settings = {};
        this.field = { name: "", length: 16.541, width: 8.069, tags: [], startPoses: {} };
        this.runtime = {};
        this.controllers = { ports: [], connectedPorts: [], maxPorts: 6 };
        this.nt = { topics: [], choosers: [], stats: {}, error: "" };
        this.logs = [];
        this.logSequence = 0;
        this.logsLost = 0;
        this.diagnostics = {};
        this.meta = {};
        this.connection = "connecting";
        this.lastError = "";
        this.latency = null;
        this.socket = null;
        this._listeners = new Map();
        this._pending = new Map();
        this._retry = 0;
        this._closed = false;
        this._settingsTimer = 0;
        this._pendingSettings = {};
        this._lastPing = 0;
        this._historyRequested = false;
        this._historyTimer = 0;
        this._gapTimer = 0;
        this.trail = [];
        this.trailVersion = 0;
    }

    // ------------------------------------------------------------------
    // Events
    // ------------------------------------------------------------------

    on(topic, listener) {
        let bucket = this._listeners.get(topic);
        if (!bucket) {
            bucket = new Set();
            this._listeners.set(topic, bucket);
        }
        bucket.add(listener);
        return () => bucket.delete(listener);
    }

    emit(topic, payload) {
        for (const listener of this._listeners.get(topic) || []) {
            try {
                listener(payload);
            } catch (error) {
                console.error(`[store] ${topic} listener failed`, error);
            }
        }
    }

    setConnection(status, error = "") {
        if (this.connection === status && this.lastError === error) return;
        this.connection = status;
        this.lastError = error;
        this.emit("connection", { status, error });
    }

    // ------------------------------------------------------------------
    // Connection
    // ------------------------------------------------------------------

    connect() {
        if (this._closed) return;
        this.setConnection("connecting");
        let socket;
        try {
            socket = new WebSocket(socketUrl());
        } catch (error) {
            this.setConnection("error", String(error));
            this._scheduleReconnect();
            return;
        }
        this.socket = socket;

        socket.addEventListener("open", () => {
            this._retry = 0;
            this.setConnection("open");
            this.send("hello");
            this._lastPing = performance.now();
            this._startHeartbeat();
        });

        socket.addEventListener("message", (event) => {
            let message;
            try {
                message = JSON.parse(event.data);
            } catch (error) {
                console.warn("[store] invalid frame", error);
                return;
            }
            if (message && typeof message === "object") this._receive(message);
        });

        socket.addEventListener("close", () => {
            this._stopHeartbeat();
            this.socket = null;
            if (!this._closed) {
                this.setConnection("closed");
                this._scheduleReconnect();
            }
        });

        socket.addEventListener("error", () => {
            this.setConnection("error", "WebSocket error");
        });
    }

    close() {
        this._closed = true;
        this._stopHeartbeat();
        if (this.socket) {
            try {
                this.socket.close();
            } catch {
                // The socket may already be gone.
            }
        }
        this.socket = null;
        for (const entry of this._pending.values()) {
            clearTimeout(entry.timer);
            entry.reject(new Error("Dashboard closed"));
        }
        this._pending.clear();
    }

    _scheduleReconnect() {
        this._retry = Math.min(this._retry + 1, 8);
        const delay = Math.min(5000, 400 * 2 ** (this._retry - 1));
        setTimeout(() => {
            if (!this._closed && this.connection !== "open") this.connect();
        }, delay);
    }

    _startHeartbeat() {
        this._stopHeartbeat();
        this._heartbeat = setInterval(() => {
            if (this.connection !== "open") return;
            this._lastPing = performance.now();
            this.send("ping", { t: Date.now() });
        }, 5000);
    }

    _stopHeartbeat() {
        if (this._heartbeat) clearInterval(this._heartbeat);
        this._heartbeat = 0;
    }

    send(action, payload = {}) {
        if (!this.socket || this.socket.readyState !== WebSocket.OPEN) {
            this.emit("actionError", { action, message: "Not connected" });
            return false;
        }
        const id = payload.id || uid("req");
        try {
            this.socket.send(JSON.stringify({ action, id, ...payload }));
            return id;
        } catch (error) {
            this.emit("actionError", { action, message: String(error) });
            return false;
        }
    }

    request(action, payload = {}, timeout = 5000) {
        const id = uid("req");
        return new Promise((resolve, reject) => {
            if (!this.socket || this.socket.readyState !== WebSocket.OPEN) {
                reject(new Error("Dashboard is not connected"));
                return;
            }
            const timer = setTimeout(() => {
                this._pending.delete(id);
                reject(new Error(`No response for ${action}`));
            }, timeout);
            this._pending.set(id, { resolve, reject, timer, action });
            if (!this.send(action, { ...payload, id })) {
                clearTimeout(timer);
                this._pending.delete(id);
                reject(new Error("Could not send action"));
            }
        });
    }

    // ------------------------------------------------------------------
    // Inbound frames
    // ------------------------------------------------------------------

    _receive(message) {
        switch (message.type) {
            case "hello":
                this._handleHello(message);
                break;
            case "state":
                this.runtime = message.runtime || {};
                this.controllers = message.controllers || this.controllers;
                this.emit("state", message);
                break;
            case "controllers":
                this.controllers = message.controllers || this.controllers;
                this.emit("controllers", message);
                break;
            case "settings":
                this.settings = message.settings || {};
                this.emit("settings", this.settings);
                break;
            case "nt":
                this.nt = {
                    topics: message.topics || [],
                    choosers: message.choosers || [],
                    stats: message.stats || {},
                    error: message.error || "",
                };
                this.emit("nt", this.nt);
                break;
            case "logs":
                this._appendLogs(message.records || [], {
                    sequence: message.sequence,
                    first: message.first,
                    lost: message.lost,
                });
                break;
            case "logs.history":
                this._appendLogs(message.records || [], {
                    sequence: message.sequence,
                    first: message.first,
                    lost: message.lost,
                });
                this._historyRequested = false;
                break;
            case "logs.reset":
                this.logs = [];
                this.logSequence = Number(message.sequence) || this.logSequence;
                this.logsLost = 0;
                this.emit("logsReset", message);
                this.emit("logs", { reset: true });
                break;
            case "diagnostics":
                this.diagnostics = message;
                this.emit("diagnostics", message);
                break;
            case "pong":
                if (message.t) {
                    const roundTrip = Date.now() - Number(message.t);
                    if (roundTrip >= 0 && roundTrip < 60000) this.latency = roundTrip;
                }
                this.emit("pong", message);
                break;
            case "ack": {
                const pending = this._pending.get(message.id);
                if (pending) {
                    clearTimeout(pending.timer);
                    this._pending.delete(message.id);
                    pending.resolve(message);
                }
                this.emit("ack", message);
                break;
            }
            case "error": {
                if (message.id) {
                    const pending = this._pending.get(message.id);
                    if (pending) {
                        clearTimeout(pending.timer);
                        this._pending.delete(message.id);
                        pending.reject(new Error(message.message || "Action failed"));
                    }
                }
                this.emit("actionError", message);
                break;
            }
            default:
                break;
        }
    }

    _handleHello(message) {
        this.meta = message.meta || {};
        this.settings = message.settings || {};
        this.field = message.field || this.field;
        this.runtime = message.runtime || this.runtime;
        this.controllers = message.controllers || this.controllers;
        this.nt = {
            topics: message.nt?.topics || [],
            choosers: message.nt?.choosers || [],
            stats: message.nt?.stats || {},
            error: message.nt?.error || "",
        };
        this.logs = [];
        this.logSequence = 0;
        this.logsLost = 0;
        this._appendLogs(message.logs?.records || [], {
            sequence: message.logs?.sequence,
            first: message.logs?.first,
            lost: message.logs?.lost,
        });
        this.diagnostics = message.diagnostics || {};
        this.emit("hello", message);
        this.emit("settings", this.settings);
        this.emit("state", { runtime: this.runtime, controllers: this.controllers });
        this.emit("nt", this.nt);
        this.emit("diagnostics", this.diagnostics);
        this.emit("logs", { initial: true });
    }

    _appendLogs(records, meta = {}) {
        const before = this.logSequence;
        let added = 0;
        const known = new Set();
        if (this.logs.length) known.add(this.logs[this.logs.length - 1].seq);
        for (const record of records) {
            const seq = Number(record.seq) || 0;
            if (seq && seq <= this.logSequence && seq !== this._lastGapSeq) {
                // Older than what we already have; ignore duplicates.
                if (this.logs.length && seq <= this.logs[this.logs.length - 1].seq) continue;
            }
            if (this.logs.length && seq <= this.logs[this.logs.length - 1].seq) continue;
            this.logs.push(record);
            this.logSequence = Math.max(this.logSequence, seq);
            added += 1;
        }
        if (meta.sequence) this.logSequence = Math.max(this.logSequence, Number(meta.sequence));
        if (this.logs.length > 12000) {
            this.logs.splice(0, this.logs.length - 12000);
        }
        if (Number(meta.lost) > 0) this.logsLost = Number(meta.lost);
        if (meta.first && before && Number(meta.first) > before + 1) {
            this.logsLost = Math.max(this.logsLost, Number(meta.first) - before - 1);
            this._requestHistory();
        }
        if (added || meta.initial) this.emit("logs", { added, initial: Boolean(meta.initial) });
    }

    _requestHistory() {
        if (this._historyRequested || this._historyTimer) return;
        this._historyRequested = true;
        this._historyTimer = setTimeout(() => {
            this._historyTimer = 0;
            if (this.connection !== "open") {
                this._historyRequested = false;
                return;
            }
            this.request("logs.history", { threshold: "TRACE", limit: 8000 })
                .catch(() => {
                    this._historyRequested = false;
                });
        }, 700);
    }

    // ------------------------------------------------------------------
    // Settings and actions
    // ------------------------------------------------------------------

    updateSettings(patch, { immediate = false } = {}) {
        this.settings = deepMerge(this.settings, patch);
        this.emit("settings", this.settings);
        this._pendingSettings = deepMerge(this._pendingSettings, patch);
        if (immediate) {
            this.flushSettings();
            return;
        }
        clearTimeout(this._settingsTimer);
        this._settingsTimer = setTimeout(() => this.flushSettings(), 220);
    }

    flushSettings() {
        clearTimeout(this._settingsTimer);
        this._settingsTimer = 0;
        const patch = this._pendingSettings;
        this._pendingSettings = {};
        if (Object.keys(patch).length) this.send("settings.update", { patch });
    }

    applySettings(settings) {
        this.settings = settings || {};
        this.emit("settings", this.settings);
    }

    setTheme(theme) {
        const normalized = theme === "light" ? "light" : "dark";
        this.updateSettings({ theme: normalized }, { immediate: true });
        this.applyTheme(normalized);
    }

    applyTheme(theme = this.settings.theme || "dark") {
        const value = theme === "light" ? "light" : "dark";
        document.documentElement.dataset.theme = value;
        const meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.setAttribute("content", value === "light" ? "#f4f5f8" : "#101218");
    }

    setView(view) {
        this.updateSettings({ view }, { immediate: true });
    }

    setMode(mode) {
        this.send("runtime.mode", { mode });
    }

    setEnabled(enabled) {
        this.send("runtime.enabled", { enabled: Boolean(enabled) });
    }

    setAlliance(alliance, station) {
        const next = { alliance: alliance === "red" ? "red" : "blue", station: clamp(station, 1, 3) };
        this.settings = deepMerge(this.settings, next);
        this.send("runtime.alliance", next);
    }

    resetPose(pose = null) {
        this.send("runtime.pose", pose ? { pose } : {});
    }

    setProfile(profile) {
        if (!profile) return;
        this.send("runtime.profile", { profile });
    }

    restart() {
        this.send("runtime.restart");
    }

    resetSettings() {
        this.send("settings.reset");
    }

    saveSettings() {
        this.flushSettings();
        this.send("settings.save");
    }

    setSimRate(rate) {
        const value = clamp(rate, 10, 120);
        this.updateSettings({ simRate: value }, { immediate: true });
        this.send("runtime.simRate", { rate: value });
    }

    // ------------------------------------------------------------------
    // Replay / re-simulation
    // ------------------------------------------------------------------

    replayLoad(name) {
        if (name) this.send("replay.load", { name });
    }

    replayUnload() {
        this.send("replay.unload", {});
    }

    replayPlay(playing) {
        this.send("replay.play", { playing: Boolean(playing) });
    }

    replaySeek(t) {
        this.send("replay.seek", { t: Math.max(0, Number(t) || 0) });
    }

    replayRate(rate) {
        this.send("replay.rate", { rate: clamp(Number(rate) || 1, 0.05, 8) });
    }

    replayResim(enabled) {
        this.send("replay.resim", { enabled: Boolean(enabled) });
    }

    pushTrail(pose) {
        if (!pose || !Number.isFinite(pose.x) || !Number.isFinite(pose.y)) return;
        if (!this.trail) {
            this.trail = [];
            this.trailVersion = 0;
        }
        const last = this.trail[this.trail.length - 1];
        if (last) {
            const dx = pose.x - last.x;
            const dy = pose.y - last.y;
            const distance = Math.hypot(dx, dy);
            if (distance > 1.0) {
                // Pose reset or replay seek: start a fresh trail segment.
                this.trail = [];
                this.trailVersion += 1;
            } else if (distance < 0.02) {
                return;
            }
        }
        this.trail.push({ x: pose.x, y: pose.y, heading: pose.heading || 0 });
        if (this.trail.length > 4000) this.trail.splice(0, this.trail.length - 4000);
        this.trailVersion += 1;
    }

    configureVision(fov, maxDistance) {
        const patch = { vision: { fov: clamp(fov, 20, 170), maxDistance: clamp(maxDistance, 0.5, 30) } };
        this.settings = deepMerge(this.settings, patch);
        this.emit("settings", this.settings);
        this.updateSettings(patch);
        this.send("vision.configure", { fov: patch.vision.fov, maxDistance: patch.vision.maxDistance });
    }

    configureController(port, patch) {
        this.send("controller.configure", { port, patch });
    }

    controllerInput(port, values) {
        this.send("controller.input", { port, ...values });
    }

    writeNt(name, valueType, value) {
        return this.request("nt.write", { name, valueType, value }).catch((error) => {
            this.emit("actionError", { action: "nt.write", message: String(error.message || error) });
            throw error;
        });
    }

    selectChooser(path, value) {
        return this.request("nt.chooser", { path, value }).catch((error) => {
            this.emit("actionError", { action: "nt.chooser", message: String(error.message || error) });
            throw error;
        });
    }

    refreshNt() {
        this.send("nt.refresh");
    }

    refreshDiagnostics() {
        this.send("diagnostics.refresh");
    }

    setLogThreshold(threshold) {
        this.updateSettings({ logLevel: threshold }, { immediate: true });
        this.send("logs.filter", { threshold });
    }

    clearLogs() {
        this.send("logs.clear");
    }

    loadLogHistory({ threshold = "TRACE", search = "", tags = null, limit = 8000 } = {}) {
        return this.request("logs.history", { threshold, search, tags, limit });
    }

    // ------------------------------------------------------------------
    // Derived helpers
    // ------------------------------------------------------------------

    get started() {
        return Boolean(this.runtime?.started);
    }

    get enabled() {
        return Boolean(this.runtime?.enabled);
    }

    get alliance() {
        return this.runtime?.alliance === "red" ? "red" : "blue";
    }

    get station() {
        return clamp(this.runtime?.station ?? 1, 1, 3);
    }

    get fieldLength() {
        return Number(this.field?.length) || 16.541;
    }

    get fieldWidth() {
        return Number(this.field?.width) || 8.069;
    }

    profileList() {
        const fromMeta = Array.isArray(this.meta?.profiles) ? this.meta.profiles : [];
        const current = this.runtime?.profile || this.settings?.profile || "default";
        const list = new Set([...fromMeta, current, "default"]);
        return [...list].filter(Boolean).sort();
    }
}
