// 2D / 3D field visualisation for the simulation dashboard.

import * as THREE from "../vendor/three.module.min.js";
import { clamp, el, fixed, formatUptime, icon, num, setText, valuePreview } from "./dom.js";

const ALLIANCE_COLORS = {
    blue: { hex: "#4f7cff", css: "#4f7cff", soft: "rgba(79,124,255,.22)", glow: "rgba(79,124,255,.55)" },
    red: { hex: "#ff5b6e", css: "#ff5b6e", soft: "rgba(255,91,110,.22)", glow: "rgba(255,91,110,.55)" },
};

function roundRectPath(context, x, y, width, height, radius) {
    const r = Math.min(radius, width / 2, height / 2);
    context.beginPath();
    context.moveTo(x + r, y);
    context.lineTo(x + width - r, y);
    context.arcTo(x + width, y, x + width, y + r, r);
    context.lineTo(x + width, y + height - r);
    context.arcTo(x + width, y + height, x + width - r, y + height, r);
    context.lineTo(x + r, y + height);
    context.arcTo(x, y + height, x, y + height - r, r);
    context.lineTo(x, y + r);
    context.arcTo(x, y, x + r, y, r);
    context.closePath();
}

function canvasLabel(text, color = "#ffffff", background = "rgba(12,15,21,.85)") {
    const canvas = document.createElement("canvas");
    canvas.width = 128;
    canvas.height = 64;
    const context = canvas.getContext("2d");
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = background;
    roundRectPath(context, 6, 10, 116, 44, 12);
    context.fill();
    context.strokeStyle = color;
    context.lineWidth = 3;
    context.stroke();
    context.fillStyle = color;
    context.font = "bold 30px system-ui, sans-serif";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillText(text, 64, 33);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.needsUpdate = true;
    return texture;
}

class Field3D {
    constructor(host, store) {
        this.host = host;
        this.store = store;
        this.ready = false;
        this.frame = 0;
        this.controls = { az: Math.PI - 0.35, el: 0.62, dist: 19 };
        this.pointer = null;
        this.cameraMode = "orbit";
        this.visible = true;
    }

    init() {
        if (this.ready) return true;
        try {
            this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
        } catch (error) {
            console.warn("WebGL unavailable", error);
            this.host.innerHTML = '<div class="field-fallback">WebGL is unavailable in this browser. Use the 2D view.</div>';
            return false;
        }
        this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        this.renderer.outputColorSpace = THREE.SRGBColorSpace;
        this.renderer.setClearColor(0x000000, 0);
        this.renderer.domElement.classList.add("field-3d-canvas");
        this.host.append(this.renderer.domElement);

        this.scene = new THREE.Scene();
        this.scene.fog = new THREE.Fog(0x0b0f14, 26, 52);
        this.camera = new THREE.PerspectiveCamera(50, 1, 0.05, 200);

        const ambient = new THREE.HemisphereLight(0xdbe7ff, 0x18251f, 1.15);
        this.scene.add(ambient);
        const key = new THREE.DirectionalLight(0xffffff, 2.1);
        key.position.set(-8, 16, 10);
        this.scene.add(key);
        const fill = new THREE.DirectionalLight(0x88aaff, 0.8);
        fill.position.set(12, 8, -12);
        this.scene.add(fill);

        this._buildField();
        this._buildRobot();
        this._bindControls();
        this.ready = true;
        this.resize();
        this.setPreset(this.cameraMode, false);
        return true;
    }

    _buildField() {
        const length = this.store.fieldLength;
        const width = this.store.fieldWidth;
        this.fieldLength = length;
        this.fieldWidth = width;

        this.fieldGroup = new THREE.Group();
        this.scene.add(this.fieldGroup);

        const carpet = new THREE.Mesh(
            new THREE.PlaneGeometry(length, width),
            new THREE.MeshStandardMaterial({ color: 0x12251f, roughness: 0.94, metalness: 0.02 }),
        );
        carpet.rotation.x = -Math.PI / 2;
        carpet.position.set(length / 2, 0, -width / 2);
        this.fieldGroup.add(carpet);

        const border = new THREE.LineSegments(
            new THREE.EdgesGeometry(new THREE.PlaneGeometry(length, width)),
            new THREE.LineBasicMaterial({ color: 0x4a6a62, transparent: true, opacity: 0.9 }),
        );
        border.rotation.x = -Math.PI / 2;
        border.position.set(length / 2, 0.012, -width / 2);
        this.fieldGroup.add(border);

        const gridPoints = [];
        for (let x = 0; x <= length; x += 1) {
            gridPoints.push(new THREE.Vector3(x, 0.008, 0), new THREE.Vector3(x, 0.008, -width));
        }
        for (let y = 0; y <= width; y += 1) {
            gridPoints.push(new THREE.Vector3(0, 0.008, -y), new THREE.Vector3(length, 0.008, -y));
        }
        const grid = new THREE.LineSegments(
            new THREE.BufferGeometry().setFromPoints(gridPoints),
            new THREE.LineBasicMaterial({ color: 0x29433c, transparent: true, opacity: 0.5 }),
        );
        this.fieldGroup.add(grid);

        const midline = new THREE.Line(
            new THREE.BufferGeometry().setFromPoints([
                new THREE.Vector3(length / 2, 0.014, 0),
                new THREE.Vector3(length / 2, 0.014, -width),
            ]),
            new THREE.LineBasicMaterial({ color: 0x55716a, transparent: true, opacity: 0.8 }),
        );
        this.fieldGroup.add(midline);

        this.tagGroup = new THREE.Group();
        this.fieldGroup.add(this.tagGroup);
        this._refreshTags();

        this._buildStartMarkers();
        this._buildVisionCone();
    }

    _refreshTags() {
        if (!this.tagGroup) return;
        // Dispose the previous tag meshes so a rebuild never leaks GPU
        // resources or leaves stale tags behind.
        for (const child of [...this.tagGroup.children]) {
            this.tagGroup.remove(child);
            child.traverse((node) => {
                if (node.geometry) node.geometry.dispose();
                const materials = Array.isArray(node.material) ? node.material : [node.material];
                for (const material of materials) {
                    if (!material) continue;
                    if (material.map) material.map.dispose();
                    material.dispose();
                }
            });
        }
        this.tags = new Map();

        const tagMaterial = new THREE.MeshStandardMaterial({
            color: 0xffb84d,
            emissive: 0x8a4d08,
            emissiveIntensity: 1.0,
            roughness: 0.45,
        });
        const poleMaterial = new THREE.MeshStandardMaterial({
            color: 0x8a6a3b,
            emissive: 0x33240c,
            emissiveIntensity: 0.6,
            roughness: 0.7,
        });
        const ringMaterial = new THREE.MeshBasicMaterial({
            color: 0xffb84d,
            transparent: true,
            opacity: 0.75,
            side: THREE.DoubleSide,
        });
        // Rendered larger than the physical 6" tag so every tag stays
        // locatable from the default orbit distance.
        const plateGeometry = new THREE.BoxGeometry(0.38, 0.52, 0.06);
        const ringGeometry = new THREE.RingGeometry(0.2, 0.3, 28);

        for (const tag of this.store.field.tags || []) {
            const group = new THREE.Group();
            // Y is up in the Three.js scene; use the official tag height when
            // the layout provides it (the 2026 layout does).
            const height = Number.isFinite(Number(tag.z)) ? Number(tag.z) : 0.4;
            group.position.set(tag.x, height, -tag.y);
            group.rotation.y = THREE.MathUtils.degToRad(tag.yaw);

            const plate = new THREE.Mesh(plateGeometry, tagMaterial);
            group.add(plate);

            const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.022, 0.022, height, 8), poleMaterial);
            pole.position.set(0, -height / 2, 0);
            group.add(pole);

            const ring = new THREE.Mesh(ringGeometry, ringMaterial);
            ring.rotation.x = -Math.PI / 2;
            ring.position.set(0, -height + 0.02, 0);
            group.add(ring);

            const sprite = new THREE.Sprite(
                new THREE.SpriteMaterial({ map: canvasLabel(String(tag.id), "#ffe1a8"), depthTest: false, transparent: true }),
            );
            sprite.scale.set(1.15, 0.575, 1);
            sprite.position.set(0, 0.72, 0);
            group.add(sprite);

            this.tagGroup.add(group);
            this.tags.set(tag.id, group);
        }
    }

    _buildStartMarkers() {
        this.startMarkers = new THREE.Group();
        this.scene.add(this.startMarkers);
        const starts = this.store.field.startPoses || {};
        for (const alliance of ["blue", "red"]) {
            for (const [station, pose] of Object.entries(starts[alliance] || {})) {
                const color = alliance === "blue" ? 0x4f7cff : 0xff5b6e;
                const marker = new THREE.Mesh(
                    new THREE.RingGeometry(0.18, 0.26, 24),
                    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.6, side: THREE.DoubleSide }),
                );
                marker.rotation.x = -Math.PI / 2;
                marker.position.set(pose[0], 0.02, -pose[1]);
                this.startMarkers.add(marker);
            }
        }
    }

    _buildVisionCone() {
        const points = [new THREE.Vector3(0, 0, 0)];
        for (let i = 0; i <= 16; i += 1) points.push(new THREE.Vector3(0, 0, 0));
        this.visionGeometry = new THREE.BufferGeometry().setFromPoints(points);
        this.visionLine = new THREE.Line(
            this.visionGeometry,
            new THREE.LineBasicMaterial({ color: 0x64d8ff, transparent: true, opacity: 0.65 }),
        );
        this.scene.add(this.visionLine);
    }

    _buildRobot() {
        this.robotGroup = new THREE.Group();
        this.scene.add(this.robotGroup);

        this.bodyMaterial = new THREE.MeshStandardMaterial({ color: 0x4f7cff, roughness: 0.38, metalness: 0.28 });
        const bumperMaterial = new THREE.MeshStandardMaterial({ color: 0x1b2533, roughness: 0.8 });
        const body = new THREE.Mesh(new THREE.BoxGeometry(0.72, 0.22, 0.76), this.bodyMaterial);
        body.position.y = 0.17;
        this.robotGroup.add(body);
        const bumper = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.14, 0.94), bumperMaterial);
        bumper.position.y = 0.09;
        this.robotGroup.add(bumper);

        const front = new THREE.Mesh(
            new THREE.ConeGeometry(0.13, 0.28, 3),
            new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: 0x445577, emissiveIntensity: 0.6 }),
        );
        front.rotation.z = -Math.PI / 2;
        front.rotation.y = Math.PI / 2;
        front.position.set(0.44, 0.3, 0);
        this.robotGroup.add(front);

        this.moduleMeshes = [];
        const wheelMaterial = new THREE.MeshStandardMaterial({ color: 0x121722, roughness: 0.9 });
        for (const [x, z] of [
            [-0.26, -0.29],
            [0.26, -0.29],
            [-0.26, 0.29],
            [0.26, 0.29],
        ]) {
            const wheel = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.1, 0.24), wheelMaterial);
            wheel.position.set(x, 0.12, z);
            this.robotGroup.add(wheel);
            this.moduleMeshes.push(wheel);
        }

        this.estimateLine = new THREE.LineSegments(
            new THREE.EdgesGeometry(new THREE.BoxGeometry(0.72, 0.22, 0.76)),
            new THREE.LineDashedMaterial({ color: 0x9be7ff, dashSize: 0.1, gapSize: 0.08, transparent: true, opacity: 0.9 }),
        );
        this.estimateLine.position.y = 0.17;
        this.estimateLine.computeLineDistances();
        this.scene.add(this.estimateLine);

        this.startLine = new THREE.Mesh(
            new THREE.RingGeometry(0.28, 0.34, 28),
            new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.4, side: THREE.DoubleSide }),
        );
        this.startLine.rotation.x = -Math.PI / 2;
        this.startLine.position.y = 0.02;
        this.scene.add(this.startLine);

        // Recorded ("ghost") robot shown during playback/re-simulation.
        this.ghostLine = new THREE.LineSegments(
            new THREE.EdgesGeometry(new THREE.BoxGeometry(0.8, 0.34, 0.84)),
            new THREE.LineDashedMaterial({ color: 0xffb84d, dashSize: 0.09, gapSize: 0.07, transparent: true, opacity: 0.95 }),
        );
        this.ghostLine.position.y = 0.17;
        this.ghostLine.computeLineDistances();
        this.ghostLine.visible = false;
        this.scene.add(this.ghostLine);

        // Pose trail polyline (live or replayed path).
        this.trailLine = new THREE.Line(
            new THREE.BufferGeometry(),
            new THREE.LineBasicMaterial({ color: 0xffd37d, transparent: true, opacity: 0.55 }),
        );
        this.trailLine.frustumCulled = false;
        this.trailLine.visible = false;
        this.scene.add(this.trailLine);
        this._trailBuiltVersion = -1;
    }

    _bindControls() {
        const canvas = this.renderer.domElement;
        canvas.addEventListener("pointerdown", (event) => {
            if (event.button !== 0) return;
            this.pointer = { x: event.clientX, y: event.clientY, az: this.controls.az, el: this.controls.el };
            canvas.setPointerCapture(event.pointerId);
            canvas.classList.add("dragging");
        });
        canvas.addEventListener("pointermove", (event) => {
            if (!this.pointer) return;
            const dx = event.clientX - this.pointer.x;
            const dy = event.clientY - this.pointer.y;
            this.controls.az = this.pointer.az - dx * 0.007;
            this.controls.el = clamp(this.pointer.el + dy * 0.006, 0.12, 1.48);
            this.cameraMode = "orbit";
        });
        const end = () => {
            this.pointer = null;
            canvas.classList.remove("dragging");
        };
        canvas.addEventListener("pointerup", end);
        canvas.addEventListener("pointercancel", end);
        canvas.addEventListener(
            "wheel",
            (event) => {
                event.preventDefault();
                this.controls.dist = clamp(this.controls.dist * (event.deltaY > 0 ? 1.1 : 0.9), 3, 42);
            },
            { passive: false },
        );
    }

    setPreset(mode) {
        this.cameraMode = mode;
        const length = this.store.fieldLength;
        if (mode === "top") {
            this.controls = { az: -Math.PI / 2, el: 1.46, dist: Math.max(length, this.store.fieldWidth) * 1.28 };
        } else if (mode === "blue") {
            this.controls = { az: Math.PI - 0.18, el: 0.42, dist: 12.5 };
        } else if (mode === "red") {
            this.controls = { az: 0.18, el: 0.42, dist: 12.5 };
        } else {
            this.controls = { az: Math.PI - 0.35, el: 0.62, dist: 19 };
        }
    }

    resize() {
        if (!this.ready) return;
        const rect = this.host.getBoundingClientRect();
        const width = Math.max(1, Math.floor(rect.width));
        const height = Math.max(1, Math.floor(rect.height));
        this.renderer.setSize(width, height, false);
        this.camera.aspect = width / height;
        this.camera.updateProjectionMatrix();
    }

    setVisible(visible) {
        this.visible = visible;
        if (visible) this.resize();
    }

    update(runtime) {
        if (!this.ready) return;
        // The scene may have been built before the hello frame delivered
        // the field layout; rebuild the tags once they arrive.
        const tagCount = (this.store.field.tags || []).length;
        if (!this.tags || this.tags.size !== tagCount) this._refreshTags();
        const world = runtime.world || {};
        const livePose = runtime.pose || world.true || { x: 0, y: 0, heading: 0 };
        const replay = runtime.replay;
        const ghost = replay?.active ? replay.pose : null;
        const pose = ghost && !replay.resim ? ghost : livePose;
        const alliance = runtime.alliance === "red" ? "red" : "blue";
        this.bodyMaterial.color.set(ALLIANCE_COLORS[alliance].hex);
        this.robotGroup.position.set(pose.x, 0.02, -pose.y);
        this.robotGroup.rotation.y = THREE.MathUtils.degToRad(pose.heading || 0);

        if (this.ghostLine) {
            const showGhost = Boolean(ghost && replay.resim);
            this.ghostLine.visible = showGhost;
            if (showGhost) {
                this.ghostLine.position.set(ghost.x, 0.19, -ghost.y);
                this.ghostLine.rotation.y = THREE.MathUtils.degToRad(ghost.heading || 0);
            }
        }
        if (this.trailLine && this._trailBuiltVersion !== this.store.trailVersion) {
            this._trailBuiltVersion = this.store.trailVersion;
            const trail = this.store.trail || [];
            this.trailLine.visible = trail.length > 1;
            if (trail.length > 1) {
                const positions = new Float32Array(trail.length * 3);
                trail.forEach((point, index) => {
                    positions[index * 3] = point.x;
                    positions[index * 3 + 1] = 0.03;
                    positions[index * 3 + 2] = -point.y;
                });
                this.trailLine.geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
            }
        }

        const estimate = runtime.estimate;
        if (estimate) {
            this.estimateLine.visible = true;
            this.estimateLine.position.set(estimate.x, 0.19, -estimate.y);
            this.estimateLine.rotation.y = THREE.MathUtils.degToRad(estimate.heading || 0);
        } else {
            this.estimateLine.visible = false;
        }

        const start = runtime.start || world.start;
        if (start) {
            this.startLine.position.set(start.x, 0.025, -start.y);
        }

        const modules = world.modules || [];
        this.moduleMeshes.forEach((mesh, index) => {
            const module = modules[index];
            if (!module) return;
            mesh.rotation.y = THREE.MathUtils.degToRad(module.angle || 0);
            mesh.material.color.set(Math.abs(module.speed || 0) > 0.05 ? 0x3e4d63 : 0x121722);
        });

        const settings = this.store.settings.vision || {};
        const fov = num(settings.fov, 70);
        const reach = num(settings.maxDistance, 8);
        const heading = THREE.MathUtils.degToRad(pose.heading || 0);
        const half = THREE.MathUtils.degToRad(fov / 2);
        const positions = [0, 0, 0];
        const fan = 18;
        for (let i = 0; i <= fan; i += 1) {
            const angle = heading - half + (2 * half * i) / fan;
            positions.push(Math.cos(angle) * reach, 0, -Math.sin(angle) * reach);
        }
        this.visionGeometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
        this.visionGeometry.attributes.position.needsUpdate = true;
        this.visionLine.position.set(pose.x, 0.06, -pose.y);
        this.visionLine.material.color.set(alliance === "blue" ? 0x64d8ff : 0xffa8b0);

        this.camera.position.set(
            pose.x + Math.cos(this.controls.el) * Math.cos(this.controls.az) * this.controls.dist,
            Math.sin(this.controls.el) * this.controls.dist,
            -pose.y + Math.cos(this.controls.el) * Math.sin(this.controls.az) * this.controls.dist,
        );
        const targetX = this.cameraMode === "top" ? this.store.fieldLength / 2 : pose.x;
        const targetZ = this.cameraMode === "top" ? -this.store.fieldWidth / 2 : -pose.y;
        this.camera.lookAt(targetX, 0, targetZ);
    }

    render() {
        if (!this.ready || !this.visible) return;
        this.renderer.render(this.scene, this.camera);
    }

    dispose() {
        if (!this.ready) return;
        this.renderer.dispose();
        this.scene.traverse((object) => {
            if (object.geometry) object.geometry.dispose();
            if (object.material) {
                const materials = Array.isArray(object.material) ? object.material : [object.material];
                for (const material of materials) {
                    if (material.map) material.map.dispose();
                    material.dispose();
                }
            }
        });
        this.host.innerHTML = "";
        this.ready = false;
    }
}

class Field2D {
    constructor(canvas, store) {
        this.canvas = canvas;
        this.store = store;
        this.context = canvas.getContext("2d");
        this.width = 1;
        this.height = 1;
        this.zoom = 1;
        this.panX = 0;
        this.panY = 0;
        this.pointer = null;
        this.placePose = false;
        this.onPlace = null;
        this.observer = new ResizeObserver(() => this.resize());
        this.observer.observe(canvas.parentElement || canvas);
        this._bind();
        this.resize();
    }

    _bind() {
        this.canvas.addEventListener(
            "wheel",
            (event) => {
                event.preventDefault();
                const rect = this.canvas.getBoundingClientRect();
                const sx = event.clientX - rect.left;
                const sy = event.clientY - rect.top;
                const before = this.screenToField(sx, sy);
                const factor = event.deltaY > 0 ? 0.88 : 1.14;
                this.zoom = clamp(this.zoom * factor, 1, 8);
                this.updateTransform();
                const after = this.screenToField(sx, sy);
                this.panX += (after.x - before.x) * this.scale;
                this.panY -= (after.y - before.y) * this.scale;
                this.draw();
            },
            { passive: false },
        );
        this.canvas.addEventListener("pointerdown", (event) => {
            if (event.button !== 0) return;
            const rect = this.canvas.getBoundingClientRect();
            if (this.placePose) {
                const point = this.screenToField(event.clientX - rect.left, event.clientY - rect.top);
                if (this.onPlace) this.onPlace(point);
                this.placePose = false;
                this.canvas.classList.remove("placing");
                return;
            }
            this.pointer = { x: event.clientX, y: event.clientY, panX: this.panX, panY: this.panY };
            this.canvas.setPointerCapture(event.pointerId);
            this.canvas.classList.add("dragging");
        });
        this.canvas.addEventListener("pointermove", (event) => {
            if (!this.pointer) return;
            this.panX = this.pointer.panX + (event.clientX - this.pointer.x);
            this.panY = this.pointer.panY + (event.clientY - this.pointer.y);
            this.draw();
        });
        const end = () => {
            this.pointer = null;
            this.canvas.classList.remove("dragging");
        };
        this.canvas.addEventListener("pointerup", end);
        this.canvas.addEventListener("pointercancel", end);
        this.canvas.addEventListener("dblclick", () => this.resetView());
    }

    resetView() {
        this.zoom = 1;
        this.panX = 0;
        this.panY = 0;
        this.draw();
    }

    resize() {
        const parent = this.canvas.parentElement;
        if (!parent) return;
        const rect = parent.getBoundingClientRect();
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        this.width = Math.max(1, Math.floor(rect.width));
        this.height = Math.max(1, Math.floor(rect.height));
        this.canvas.width = Math.max(1, Math.floor(this.width * dpr));
        this.canvas.height = Math.max(1, Math.floor(this.height * dpr));
        this.canvas.style.width = `${this.width}px`;
        this.canvas.style.height = `${this.height}px`;
        this.context.setTransform(dpr, 0, 0, dpr, 0, 0);
        this.updateTransform();
        this.draw();
    }

    updateTransform() {
        const length = this.store.fieldLength;
        const width = this.store.fieldWidth;
        const margin = 28;
        const base = Math.min((this.width - margin * 2) / length, (this.height - margin * 2) / width);
        this.scale = Math.max(1, base * this.zoom);
        this.originX = (this.width - length * this.scale) / 2 + this.panX;
        this.originY = (this.height - width * this.scale) / 2 + this.panY;
    }

    screenToField(sx, sy) {
        if (!this.scale) this.updateTransform();
        return {
            x: (sx - this.originX) / this.scale,
            y: this.store.fieldWidth - (sy - this.originY) / this.scale,
        };
    }

    px(x) {
        return this.originX + x * this.scale;
    }

    py(y) {
        return this.originY + (this.store.fieldWidth - y) * this.scale;
    }

    draw() {
        if (!this.context || !this.scale) return;
        const ctx = this.context;
        const length = this.store.fieldLength;
        const width = this.store.fieldWidth;
        const alliance = this.store.runtime?.alliance === "red" ? "red" : "blue";
        const color = ALLIANCE_COLORS[alliance];
        ctx.clearRect(0, 0, this.width, this.height);

        const pad = 8;
        const x0 = this.px(0);
        const y0 = this.py(width);
        const w = length * this.scale;
        const h = width * this.scale;
        const gradient = ctx.createLinearGradient(x0, y0, x0, y0 + h);
        gradient.addColorStop(0, "#152821");
        gradient.addColorStop(1, "#0f1e19");
        ctx.fillStyle = gradient;
        ctx.fillRect(x0, y0, w, h);

        ctx.save();
        ctx.beginPath();
        ctx.rect(x0, y0, w, h);
        ctx.clip();

        // Alliance driver zones.
        ctx.fillStyle = "rgba(79,124,255,.10)";
        ctx.beginPath();
        ctx.moveTo(this.px(0), this.py(0));
        ctx.lineTo(this.px(2.3), this.py(0));
        ctx.lineTo(this.px(0), this.py(width));
        ctx.closePath();
        ctx.fill();
        ctx.fillStyle = "rgba(255,91,110,.10)";
        ctx.beginPath();
        ctx.moveTo(this.px(length), this.py(0));
        ctx.lineTo(this.px(length - 2.3), this.py(0));
        ctx.lineTo(this.px(length), this.py(width));
        ctx.closePath();
        ctx.fill();

        // Grid.
        ctx.strokeStyle = "rgba(91,124,116,.28)";
        ctx.lineWidth = 1;
        for (let x = 1; x < length; x += 1) {
            ctx.beginPath();
            ctx.moveTo(this.px(x), y0);
            ctx.lineTo(this.px(x), y0 + h);
            ctx.stroke();
        }
        for (let y = 1; y < width; y += 1) {
            ctx.beginPath();
            ctx.moveTo(x0, this.py(y));
            ctx.lineTo(x0 + w, this.py(y));
            ctx.stroke();
        }

        // Center line and center circle.
        ctx.strokeStyle = "rgba(150,190,180,.5)";
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(this.px(length / 2), y0);
        ctx.lineTo(this.px(length / 2), y0 + h);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(this.px(length / 2), this.py(width / 2), 1.5 * this.scale, 0, Math.PI * 2);
        ctx.stroke();

        // Start marker.
        const start = this.store.runtime?.start || this.store.runtime?.world?.start;
        if (start) {
            ctx.strokeStyle = "rgba(255,255,255,.4)";
            ctx.setLineDash([5, 5]);
            ctx.lineWidth = 1.4;
            ctx.beginPath();
            ctx.arc(this.px(start.x), this.py(start.y), 0.38 * this.scale, 0, Math.PI * 2);
            ctx.stroke();
            ctx.setLineDash([]);
        }

        // Camera field of view.
        const vision = this.store.settings?.vision || {};
        const fov = num(vision.fov, 70);
        const reach = num(vision.maxDistance, 8);
        const pose = this.store.runtime?.pose || this.store.runtime?.world?.true;
        if (pose) {
            const heading = ((pose.heading || 0) * Math.PI) / 180;
            const half = (fov * Math.PI) / 360;
            ctx.fillStyle = alliance === "blue" ? "rgba(100,216,255,.10)" : "rgba(255,132,150,.10)";
            ctx.strokeStyle = alliance === "blue" ? "rgba(100,216,255,.45)" : "rgba(255,132,150,.45)";
            ctx.beginPath();
            ctx.moveTo(this.px(pose.x), this.py(pose.y));
            ctx.arc(
                this.px(pose.x),
                this.py(pose.y),
                reach * this.scale,
                -(heading + half),
                -(heading - half),
                false,
            );
            ctx.closePath();
            ctx.fill();
            ctx.stroke();
        }

        // AprilTags.  Drawn at physical scale (with a minimum pixel size)
        // and always labelled so every tag is locatable at any zoom.
        const observed = new Set();
        for (const camera of this.store.runtime?.world?.cameras || []) {
            for (const item of camera.tags || []) observed.add(item.id);
        }
        for (const tag of this.store.field.tags || []) {
            const x = this.px(tag.x);
            const y = this.py(tag.y);
            const seen = observed.has(tag.id);
            const halfW = Math.max(10, 0.2 * this.scale);
            const halfH = Math.max(13, 0.26 * this.scale);

            // Ground pin marking the tag's floor position.
            ctx.fillStyle = seen ? "#ffd37d" : "rgba(243,166,59,.85)";
            ctx.beginPath();
            ctx.arc(x, y, 3, 0, Math.PI * 2);
            ctx.fill();

            ctx.save();
            ctx.translate(x, y);
            ctx.rotate((-tag.yaw * Math.PI) / 180);
            ctx.fillStyle = seen ? "#ffd37d" : "#f3a63b";
            ctx.strokeStyle = "#191006";
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.rect(-halfW, -halfH, halfW * 2, halfH * 2);
            ctx.fill();
            ctx.stroke();
            // Inner aperture keeps the plate readable as a tag, not a blob.
            ctx.strokeStyle = "rgba(25,16,6,.55)";
            ctx.lineWidth = 1;
            ctx.strokeRect(-halfW * 0.45, -halfH * 0.45, halfW * 0.9, halfH * 0.9);
            ctx.restore();

            // ID label with a dark backing pill, visible at every zoom.
            const label = String(tag.id);
            ctx.font = "700 11px ui-monospace, monospace";
            const labelW = ctx.measureText(label).width + 8;
            ctx.fillStyle = "rgba(10,13,18,.85)";
            ctx.fillRect(x - labelW / 2, y - halfH - 20, labelW, 15);
            ctx.fillStyle = seen ? "#ffe2a8" : "#ffcf87";
            ctx.textAlign = "center";
            ctx.fillText(label, x, y - halfH - 8);

            if (seen && pose) {
                ctx.strokeStyle = "rgba(255,211,125,.4)";
                ctx.lineWidth = 1.2;
                ctx.beginPath();
                ctx.moveTo(this.px(pose.x), this.py(pose.y));
                ctx.lineTo(x, y);
                ctx.stroke();
            }
        }

        // Pose trail (live or replayed path).
        this._drawTrail();

        // Robot.  During ghost playback without re-simulation the recorded
        // pose is the robot; during re-simulation the live robot stays
        // solid and the ghost is drawn dashed on top for comparison.
        const replay = this.store.runtime?.replay;
        const ghost = replay?.active ? replay.pose : null;
        const robotPose = ghost && !replay.resim ? ghost : pose;
        if (robotPose) {
            this._drawRobot(robotPose, color, 1, false);
        }
        const estimate = this.store.runtime?.estimate;
        if (estimate) this._drawRobot(estimate, { ...color, css: "#9be7ff", soft: "rgba(155,231,255,.08)" }, 0.9, true);
        if (ghost && replay.resim) {
            this._drawRobot(ghost, { ...color, css: "#ffb84d", soft: "rgba(255,184,77,.08)" }, 0.9, true);
        }

        ctx.restore();

        // Field border.
        ctx.strokeStyle = "rgba(127,163,154,.8)";
        ctx.lineWidth = 2;
        ctx.strokeRect(x0, y0, w, h);

        // Corner labels.
        ctx.fillStyle = "rgba(200,220,214,.55)";
        ctx.font = "700 10px ui-monospace, monospace";
        ctx.textAlign = "left";
        ctx.fillText("BLUE", x0 + 6, y0 + 14);
        ctx.textAlign = "right";
        ctx.fillText("RED", x0 + w - 6, y0 + 14);
        ctx.fillStyle = "rgba(200,220,214,.32)";
        ctx.textAlign = "left";
        ctx.fillText("0,0", x0 + 6, y0 + h - 7);
        ctx.textAlign = "right";
        ctx.fillText(`${fixed(length, 1)} × ${fixed(width, 1)} m`, x0 + w - 6, y0 + h - 7);
    }

    _drawRobot(pose, color, alpha, dashed) {
        const ctx = this.context;
        const scale = this.scale;
        ctx.save();
        ctx.translate(this.px(pose.x), this.py(pose.y));
        ctx.rotate((-pose.heading * Math.PI) / 180);
        ctx.globalAlpha = alpha;
        if (dashed) {
            ctx.setLineDash([5, 4]);
            ctx.strokeStyle = color.css;
            ctx.lineWidth = 1.6;
            ctx.strokeRect((-0.45 * scale) / 1, (-0.45 * scale) / 1, 0.9 * scale, 0.9 * scale);
            ctx.setLineDash([]);
        } else {
            ctx.fillStyle = color.css;
            ctx.shadowColor = color.glow;
            ctx.shadowBlur = 18;
            ctx.strokeStyle = "rgba(255,255,255,.9)";
            ctx.lineWidth = 2;
            roundRectPath(ctx, -0.39 * scale, -0.42 * scale, 0.78 * scale, 0.84 * scale, 5);
            ctx.fill();
            ctx.stroke();
            ctx.shadowBlur = 0;
            ctx.fillStyle = "rgba(255,255,255,.92)";
            ctx.beginPath();
            ctx.moveTo(0.46 * scale, 0);
            ctx.lineTo(0.22 * scale, -0.16 * scale);
            ctx.lineTo(0.22 * scale, 0.16 * scale);
            ctx.closePath();
            ctx.fill();
        }
        ctx.restore();
    }

    _drawTrail() {
        const trail = this.store.trail || [];
        if (trail.length < 2) return;
        const ctx = this.context;
        ctx.save();
        ctx.strokeStyle = "rgba(255,211,125,.55)";
        ctx.lineWidth = 2;
        ctx.beginPath();
        trail.forEach((point, index) => {
            const x = this.px(point.x);
            const y = this.py(point.y);
            if (index === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
        });
        ctx.stroke();
        ctx.restore();
    }

    dispose() {
        this.observer.disconnect();
    }
}

export class FieldView {
    constructor(store, toast) {
        this.store = store;
        this.toast = toast;
        this.visible = false;
        this.dirty = true;
        this.lastDraw = 0;
        this.lastInfo = 0;
        this.frame = 0;
        this.viewMode = "2d";
        this.drawerOpen = true;
        this._onVisibility = () => this._syncVisible();
    }

    mount(root) {
        this.root = root;
        const header = el(
            "div",
            { class: "view-header field-header" },
            el(
                "div",
                { class: "view-title" },
                el("p", { class: "eyebrow" }, "Live field"),
                el("h1", {}, "Field & vision"),
                el("p", { class: "view-subtitle" }, "Official 2026 Rebuilt field geometry, simulated pose and AprilTag observations."),
            ),
            el(
                "div",
                { class: "field-toolbar" },
                (this.viewModeGroup = this._segmented("view-mode", [
                    ["2d", "2D"],
                    ["3d", "3D"],
                    ["split", "Split"],
                ])),
                el(
                    "div",
                    { class: "toolbar-group" },
                    el("span", { class: "toolbar-label" }, "Alliance"),
                    this._allianceControl(),
                    this._stationControl(),
                ),
                el(
                    "div",
                    { class: "toolbar-group" },
                    this._profileSelect(),
                    el("button", { class: "icon-button", title: "Restart robot", onclick: () => this._confirmRestart() }, icon("reset", 19)),
                ),
                el("button", { class: "button button-tonal", onclick: () => this._toggleDrawer() }, icon("tune", 18), "Controls"),
            ),
        );

        this.stage = el("div", { class: "field-stage" });
        this.pane2d = el(
            "section",
            { class: "field-pane field-pane-2d", "aria-label": "2D field view" },
            el("canvas", { class: "field-2d-canvas" }),
            el(
                "div",
                { class: "field-overlay field-overlay-top" },
                el("span", { class: "pill monospace" }, "X / Y"),
                el("span", { class: "pill" }, this.store.field.name || "Field"),
            ),
            el(
                "div",
                { class: "field-overlay field-overlay-bottom" },
                el("button", { class: "chip", onclick: () => this.canvas2d.resetView() }, icon("reset", 15), "Reset view"),
                el("button", { class: "chip", onclick: () => this._placePose() }, icon("map", 15), "Place pose"),
            ),
        );
        this.pane3d = el(
            "section",
            { class: "field-pane field-pane-3d", "aria-label": "3D field view" },
            el("div", { class: "three-host" }),
            el(
                "div",
                { class: "field-overlay field-overlay-top" },
                el("span", { class: "pill monospace" }, "3D · WebGL"),
            ),
            el(
                "div",
                { class: "field-overlay field-overlay-bottom" },
                el("button", { class: "chip", onclick: () => this.scene3d?.setPreset("orbit") }, "Orbit"),
                el("button", { class: "chip", onclick: () => this.scene3d?.setPreset("top") }, "Top"),
                el("button", { class: "chip", onclick: () => this.scene3d?.setPreset("blue") }, "Blue"),
                el("button", { class: "chip", onclick: () => this.scene3d?.setPreset("red") }, "Red"),
            ),
        );
        this.splitHandle = el("div", { class: "split-handle", title: "Drag to resize", role: "separator", "aria-orientation": "vertical" });
        this.stage.append(this.pane2d, this.pane3d, this.splitHandle);

        this.drawer = this._buildDrawer();
        this.drawerResize = el("div", { class: "drawer-resize", title: "Drag to resize panel", role: "separator" });
        this.workbench = el("div", { class: "field-workbench" }, this.stage, el("div", { class: "drawer-shell" }, this.drawerResize, this.drawer));

        root.append(header, this.workbench);
        this.canvas2d = new Field2D(this.pane2d.querySelector("canvas"), this.store);
        this.canvas2d.onPlace = (point) => {
            const heading = num(this.store.runtime?.pose?.heading, 0);
            this.store.resetPose([point.x, point.y, heading]);
            this.toast("Pose updated", `x ${fixed(point.x, 2)} · y ${fixed(point.y, 2)}`, "success");
        };
        this.scene3d = new Field3D(this.pane3d.querySelector(".three-host"), this.store);

        this._bindSplit();
        this._bindDrawer();
        this._bindSettings();
        this._applyViewMode(this.store.settings.viewMode || "2d", { persist: false });
        this._applyLayout();
        document.addEventListener("visibilitychange", this._onVisibility);
        this.update();
        return root;
    }

    _segmented(name, options) {
        const group = el("div", { class: "segmented", role: "group", "aria-label": name });
        for (const [value, label] of options) {
            group.append(
                el("button", {
                    class: "segment",
                    dataset: { value },
                    onclick: () => {
                        if (name === "view-mode") this._applyViewMode(value);
                        if (name === "mode") this.store.setMode(value);
                    },
                    type: "button",
                }, label),
            );
        }
        return group;
    }

    _allianceControl() {
        this.allianceGroup = this._segmented("alliance", [
            ["blue", "Blue"],
            ["red", "Red"],
        ]);
        this.allianceGroup.addEventListener("click", (event) => {
            const button = event.target.closest("[data-value]");
            if (!button) return;
            this.store.setAlliance(button.dataset.value, this.store.station);
        });
        return this.allianceGroup;
    }

    _stationControl() {
        this.stationSelect = el("select", { class: "select compact-select", "aria-label": "Driver station" });
        for (const station of [1, 2, 3]) {
            this.stationSelect.append(el("option", { value: station }, `Station ${station}`));
        }
        this.stationSelect.addEventListener("change", () => {
            this.store.setAlliance(this.store.alliance, Number(this.stationSelect.value));
        });
        return this.stationSelect;
    }

    _profileSelect() {
        this.profileSelect = el("select", { class: "select", "aria-label": "Robot profile" });
        this.profileSelect.addEventListener("change", () => {
            const profile = this.profileSelect.value;
            if (profile && profile !== this.store.runtime.profile) {
                this.toast("Switching profile", `Restarting the robot with “${profile}”`, "info");
                this.store.setProfile(profile);
            }
        });
        return this.profileSelect;
    }

    _buildDrawer() {
        this.modeGroup = this._segmented("mode", [
            ["disabled", "Disabled"],
            ["teleop", "Teleop"],
            ["autonomous", "Auto"],
            ["test", "Test"],
        ]);
        this.modeGroup.addEventListener("click", (event) => {
            const button = event.target.closest("[data-value]");
            if (button) this.store.setMode(button.dataset.value);
        });

        this.enableSwitch = el("button", { class: "switch", role: "switch", "aria-checked": "false", onclick: () => this.store.setEnabled(!this.store.enabled) });
        this.enableButton = el("button", { class: "button button-primary wide", onclick: () => this.store.setEnabled(!this.store.enabled) }, icon("power", 18), "Enable robot");

        this.profileDrawer = el("select", { class: "select" });
        this.profileDrawer.addEventListener("change", () => this.store.setProfile(this.profileDrawer.value));

        this.telemetryGrid = el("div", { class: "telemetry-grid" });
        this.telemetryFields = {};
        for (const [key, label, unit] of [
            ["pose", "True pose", "m"],
            ["estimate", "Estimated", "m"],
            ["speed", "Speed", "m/s"],
            ["gyro", "Gyro", "°"],
            ["loop", "Loop", "Hz"],
            ["time", "Sim time", "s"],
        ]) {
            const value = el("strong", {}, "—");
            this.telemetryFields[key] = value;
            this.telemetryGrid.append(
                el("div", { class: "telemetry-item" }, el("span", {}, label), el("div", { class: "telemetry-value" }, value, el("small", {}, unit))),
            );
        }

        this.moduleList = el("div", { class: "module-list" });
        this.cameraList = el("div", { class: "camera-list" });
        this.tagList = el("div", { class: "tag-list" });
        this.visionSummary = el("span", { class: "chip" }, "—");

        this.fovInput = el("input", { class: "input", type: "number", min: "20", max: "170", step: "1", value: this.store.settings.vision?.fov ?? 70 });
        this.maxInput = el("input", { class: "input", type: "number", min: "0.5", max: "30", step: "0.5", value: this.store.settings.vision?.maxDistance ?? 8 });
        const applyVision = () => this.store.configureVision(Number(this.fovInput.value), Number(this.maxInput.value));
        this.fovInput.addEventListener("change", applyVision);
        this.maxInput.addEventListener("change", applyVision);

        const resetButton = el(
            "button",
            { class: "button button-tonal wide", onclick: () => this.store.resetPose() },
            icon("reset", 18),
            "Reset to station pose",
        );

        this.replaySelect = el("select", { class: "select", "aria-label": "Telemetry session" });
        this.replayLoadButton = el("button", { class: "button button-tonal", onclick: () => this.store.replayLoad(this.replaySelect.value) }, "Load session");
        this.replayPlayLabel = el("span", {}, "Play");
        this.replayPlayButton = el(
            "button",
            { class: "button button-primary", onclick: () => this.store.replayPlay(!this.store.runtime?.replay?.playing) },
            icon("play", 16),
            this.replayPlayLabel,
        );
        this.replayScrub = el("input", { class: "replay-scrub", type: "range", min: "0", max: "1000", value: "0", "aria-label": "Replay position" });
        this.replayScrub.addEventListener("input", () => {
            const duration = num(this.store.runtime?.replay?.duration, 0);
            this.store.replaySeek((Number(this.replayScrub.value) / 1000) * duration);
        });
        this.replayTime = el("span", { class: "monospace replay-time" }, "0:00 / 0:00");
        this.replayRate = el(
            "select",
            { class: "select compact-select", "aria-label": "Playback rate" },
            el("option", { value: "0.25" }, "0.25×"),
            el("option", { value: "0.5" }, "0.5×"),
            el("option", { value: "1" }, "1×"),
            el("option", { value: "2" }, "2×"),
            el("option", { value: "4" }, "4×"),
        );
        this.replayRate.addEventListener("change", () => this.store.replayRate(Number(this.replayRate.value)));
        this.replayResimLabel = el("span", {}, "Re-simulate inputs");
        this.replayResimButton = el(
            "button",
            { class: "button button-tonal wide", onclick: () => this.store.replayResim(!this.store.runtime?.replay?.resim) },
            icon("refresh", 16),
            this.replayResimLabel,
        );
        this.replayInfo = el("div", { class: "replay-info" }, "No session loaded.");

        return el(
            "aside",
            { class: "field-drawer", "aria-label": "Field controls" },
            el(
                "div",
                { class: "drawer-header" },
                el("div", {}, el("h2", {}, "Runtime"), el("p", {}, "Drive the real robot loop")),
                el("button", { class: "icon-button", title: "Close controls", onclick: () => this._toggleDrawer(false) }, icon("close", 18)),
            ),
            el(
                "div",
                { class: "drawer-scroll" },
                el(
                    "section",
                    { class: "drawer-section" },
                    el("div", { class: "drawer-row between" }, el("span", { class: "drawer-label" }, "Mode"), this.enableSwitch),
                    this.modeGroup,
                    this.enableButton,
                    el(
                        "div",
                        { class: "drawer-grid" },
                        el("label", { class: "field" }, el("span", {}, "Profile"), this.profileDrawer),
                        el("label", { class: "field" }, el("span", {}, "Sim rate"), el("div", { class: "input-suffix" }, el("input", { class: "input", type: "number", min: "10", max: "120", step: "5", value: this.store.settings.simRate ?? 50, onchange: (event) => this.store.setSimRate(Number(event.target.value)) }), el("span", {}, "Hz"))),
                    ),
                    resetButton,
                ),
                el(
                    "section",
                    { class: "drawer-section" },
                    el("div", { class: "drawer-row between" }, el("span", { class: "drawer-label" }, "Live telemetry"), el("span", { class: "live-label" }, el("span", { class: "status-dot" }), "live")),
                    this.telemetryGrid,
                ),
                el(
                    "section",
                    { class: "drawer-section" },
                    el("div", { class: "drawer-row between" }, el("span", { class: "drawer-label" }, "Vision"), this.visionSummary),
                    el(
                        "div",
                        { class: "drawer-grid" },
                        el("label", { class: "field" }, el("span", {}, "Horizontal FOV"), el("div", { class: "input-suffix" }, this.fovInput, el("span", {}, "°"))),
                        el("label", { class: "field" }, el("span", {}, "Max range"), el("div", { class: "input-suffix" }, this.maxInput, el("span", {}, "m"))),
                    ),
                    this.cameraList,
                    this.tagList,
                ),
                el(
                    "details",
                    { class: "drawer-section disclosure" },
                    el("summary", {}, "Replay & re-simulation"),
                    el(
                        "div",
                        { class: "replay-stack" },
                        el("div", { class: "replay-row" }, this.replaySelect, this.replayLoadButton),
                        el("div", { class: "replay-row" }, this.replayPlayButton, this.replayScrub, this.replayRate),
                        el("div", { class: "drawer-row between" }, this.replayTime, el("span", { class: "muted small" }, "Dashed = recorded ghost")),
                        this.replayResimButton,
                        this.replayInfo,
                    ),
                ),
                el(
                    "details",
                    { class: "drawer-section disclosure" },
                    el("summary", {}, "Drivetrain modules"),
                    this.moduleList,
                ),
            ),
        );
    }

    _bindSettings() {
        this.unsubscribeSettings = this.store.on("settings", () => {
            this._applyViewMode(this.store.settings.viewMode || this.viewMode, { persist: false });
            this._applyLayout();
            this._syncControls();
        });
        this.unsubscribeState = this.store.on("state", () => {
            this.dirty = true;
        });
    }

    _bindSplit() {
        let dragging = false;
        const move = (event) => {
            if (!dragging) return;
            const rect = this.stage.getBoundingClientRect();
            const ratio = clamp((event.clientX - rect.left) / Math.max(1, rect.width), 0.22, 0.78);
            this.stage.style.setProperty("--split", ratio.toFixed(4));
            this.store.updateSettings({ layout: { fieldSplit: Number(ratio.toFixed(4)) } });
        };
        this.splitHandle.addEventListener("pointerdown", (event) => {
            dragging = true;
            this.splitHandle.setPointerCapture(event.pointerId);
            this.splitHandle.classList.add("active");
        });
        this.splitHandle.addEventListener("pointermove", move);
        const end = () => {
            dragging = false;
            this.splitHandle.classList.remove("active");
            this.store.flushSettings();
        };
        this.splitHandle.addEventListener("pointerup", end);
        this.splitHandle.addEventListener("pointercancel", end);
    }

    _bindDrawer() {
        let dragging = false;
        let startX = 0;
        let startWidth = 0;
        const move = (event) => {
            if (!dragging) return;
            const width = clamp(startWidth - (event.clientX - startX), 260, Math.min(620, window.innerWidth * 0.6));
            this.workbench.style.setProperty("--drawer-width", `${width}px`);
        };
        this.drawerResize.addEventListener("pointerdown", (event) => {
            dragging = true;
            startX = event.clientX;
            startWidth = this.workbench.getBoundingClientRect().width - this.stage.getBoundingClientRect().width;
            this.drawerResize.setPointerCapture(event.pointerId);
            this.drawerResize.classList.add("active");
        });
        this.drawerResize.addEventListener("pointermove", move);
        const end = () => {
            if (!dragging) return;
            dragging = false;
            this.drawerResize.classList.remove("active");
            const width = Number.parseFloat(getComputedStyle(this.workbench).getPropertyValue("--drawer-width")) || 336;
            this.store.updateSettings({ layout: { fieldDrawer: Math.round(width) } });
            this.store.flushSettings();
        };
        this.drawerResize.addEventListener("pointerup", end);
        this.drawerResize.addEventListener("pointercancel", end);
    }

    _applyLayout() {
        const layout = this.store.settings.layout || {};
        const width = clamp(num(layout.fieldDrawer, 336), 260, 620);
        const split = clamp(num(layout.fieldSplit, 0.5), 0.22, 0.78);
        this.workbench?.style.setProperty("--drawer-width", `${width}px`);
        this.stage?.style.setProperty("--split", split.toFixed(4));
        this.drawerOpen = !this.workbench?.classList.contains("drawer-hidden");
    }

    _toggleDrawer(force) {
        const next = force === undefined ? !this.drawerOpen : Boolean(force);
        this.drawerOpen = next;
        this.workbench?.classList.toggle("drawer-hidden", !next);
        if (next) setTimeout(() => this._resizeAll(), 180);
    }

    _applyViewMode(mode, { persist = true } = {}) {
        const valid = mode === "3d" || mode === "split" ? mode : "2d";
        if (this.viewMode === valid && this.stage?.dataset.mode === valid) return;
        this.viewMode = valid;
        if (!this.stage) return;
        this.stage.dataset.mode = valid;
        for (const segment of this.viewModeGroup?.querySelectorAll("[data-value]") || []) {
            segment.classList.toggle("active", segment.dataset.value === valid);
        }
        if (valid !== "2d") {
            this.scene3d?.init();
            this.pane3d.classList.add("loaded");
        }
        if (persist) this.store.updateSettings({ viewMode: valid }, { immediate: true });
        setTimeout(() => this._resizeAll(), 80);
        this._syncVisible();
        this.dirty = true;
    }

    _syncVisible() {
        const active = this.visible && !document.hidden;
        this.pane3d.classList.toggle("paused", !active || this.viewMode === "2d");
        this.scene3d?.setVisible(active && this.viewMode !== "2d");
        if (active) this._startLoop();
    }

    _resizeAll() {
        if (this.viewMode !== "3d") this.canvas2d?.resize();
        if (this.viewMode !== "2d") this.scene3d?.resize();
    }

    _startLoop() {
        if (this.frame) return;
        const loop = (time) => {
            this.frame = requestAnimationFrame(loop);
            if (!this.visible || document.hidden) return;
            if (this.viewMode !== "3d" && time - this.lastDraw > 32) {
                this.canvas2d?.draw();
                this.lastDraw = time;
            }
            if (this.viewMode !== "2d") {
                this.scene3d?.update(this.store.runtime || {});
                this.scene3d?.render();
            }
            if (time - this.lastInfo > 120) {
                this._updateInfo();
                this.lastInfo = time;
            }
        };
        this.frame = requestAnimationFrame(loop);
    }

    _stopLoop() {
        if (this.frame) cancelAnimationFrame(this.frame);
        this.frame = 0;
    }

    activate() {
        this.visible = true;
        this._syncVisible();
        this._resizeAll();
        this.update();
    }

    deactivate() {
        this.visible = false;
        this._stopLoop();
        this.scene3d?.setVisible(false);
    }

    update() {
        if (!this.root) return;
        this._syncControls();
        this._updateProfiles();
        const replay = this.store.runtime?.replay;
        const effectivePose =
            replay?.active && !replay.resim ? replay.pose : this.store.runtime?.pose || this.store.runtime?.world?.true;
        this.store.pushTrail(effectivePose);
        this._syncReplay();
        this._updateInfo();
        this.dirty = true;
        this._syncVisible();
        if (this.viewMode !== "2d") this.scene3d?.update(this.store.runtime || {});
    }

    _syncControls() {
        const runtime = this.store.runtime || {};
        const mode = runtime.mode || "disabled";
        for (const button of this.modeGroup?.querySelectorAll("[data-value]") || []) {
            button.classList.toggle("active", button.dataset.value === mode);
        }
        const enabled = Boolean(runtime.enabled);
        this.enableSwitch?.setAttribute("aria-checked", String(enabled));
        this.enableSwitch?.classList.toggle("on", enabled);
        if (this.enableButton) {
            this.enableButton.classList.toggle("button-danger", enabled);
            this.enableButton.classList.toggle("button-primary", !enabled);
            setText(this.enableButton.lastChild, enabled ? "Disable robot" : "Enable robot");
        }
        if (this.allianceGroup) {
            for (const button of this.allianceGroup.querySelectorAll("[data-value]")) {
                button.classList.toggle("active", button.dataset.value === this.store.alliance);
            }
        }
        if (this.stationSelect && document.activeElement !== this.stationSelect) this.stationSelect.value = String(this.store.station);
        this._updateProfiles();
        const simRate = this.root?.querySelector('input[type="number"][max="120"]');
        if (simRate && document.activeElement !== simRate) simRate.value = String(Math.round(num(runtime.simRate, 50)));
        const vision = this.store.settings.vision || {};
        if (this.fovInput && document.activeElement !== this.fovInput) this.fovInput.value = String(num(vision.fov, 70));
        if (this.maxInput && document.activeElement !== this.maxInput) this.maxInput.value = String(num(vision.maxDistance, 8));
    }

    _syncReplay() {
        if (!this.replaySelect) return;
        const replay = this.store.runtime?.replay || {};
        const files = Array.isArray(replay.files) ? replay.files : [];
        const signature = files.map((file) => file.name).join("|");
        if (this.replaySelect.dataset.signature !== signature) {
            const current = this.replaySelect.value;
            this.replaySelect.innerHTML = "";
            if (!files.length) {
                this.replaySelect.append(el("option", { value: "" }, "No telemetry sessions"));
            }
            for (const file of files) {
                this.replaySelect.append(el("option", { value: file.name }, file.name));
            }
            this.replaySelect.dataset.signature = signature;
            if (current && files.some((file) => file.name === current)) this.replaySelect.value = current;
        }
        const active = Boolean(replay.active);
        if (active && replay.name && document.activeElement !== this.replaySelect) {
            this.replaySelect.value = replay.name;
        }
        for (const control of [this.replayPlayButton, this.replayScrub, this.replayRate, this.replayResimButton]) {
            if (control) control.disabled = !active;
        }
        const clock = (seconds) => {
            const total = Math.max(0, Math.floor(num(seconds, 0)));
            return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
        };
        if (active) {
            const duration = num(replay.duration, 0);
            if (document.activeElement !== this.replayScrub) {
                this.replayScrub.value = String(duration > 0 ? Math.round((1000 * num(replay.t, 0)) / duration) : 0);
            }
            setText(this.replayTime, `${clock(replay.t)} / ${clock(duration)}`);
            setText(this.replayPlayLabel, replay.playing ? "Pause" : "Play");
            if (document.activeElement !== this.replayRate) this.replayRate.value = String(replay.rate ?? 1);
            setText(this.replayResimLabel, replay.resim ? "Stop re-simulation" : "Re-simulate inputs");
            const pose = replay.pose || {};
            const divergence = replay.resim && replay.error != null ? ` · divergence ${fixed(replay.error, 2)} m` : "";
            setText(
                this.replayInfo,
                `${replay.name} · ${replay.mode || ""} · ghost ${fixed(pose.x, 2)}, ${fixed(pose.y, 2)} · ${fixed(pose.heading, 1)}°${divergence}`,
            );
        } else {
            setText(this.replayTime, "0:00 / 0:00");
            setText(this.replayPlayLabel, "Play");
            setText(this.replayResimLabel, "Re-simulate inputs");
            setText(this.replayInfo, "No session loaded. Sessions recorded by the robot appear here; copy a telemetry_*.jsonl from the roboRIO (SCP) into the telemetry folder to replay it.");
        }
    }

    _updateProfiles() {
        const profiles = this.store.profileList();
        const current = this.store.runtime?.profile || this.store.settings.profile || "default";
        for (const select of [this.profileSelect, this.profileDrawer]) {
            if (!select) continue;
            const signature = profiles.join("|");
            if (select.dataset.signature !== signature) {
                select.innerHTML = "";
                for (const profile of profiles) select.append(el("option", { value: profile }, profile));
                select.dataset.signature = signature;
            }
            if (document.activeElement !== select) select.value = current;
        }
    }

    _updateInfo() {
        const runtime = this.store.runtime || {};
        const pose = runtime.pose || {};
        const estimate = runtime.estimate || {};
        const speed = runtime.speed || {};
        const gyro = runtime.gyro || {};
        const set = (key, value) => {
            if (this.telemetryFields[key]) setText(this.telemetryFields[key], value);
        };
        set("pose", `${fixed(pose.x, 2)}, ${fixed(pose.y, 2)} · ${fixed(pose.heading, 1)}°`);
        set("estimate", estimate.x === undefined ? "waiting" : `${fixed(estimate.x, 2)}, ${fixed(estimate.y, 2)} · ${fixed(estimate.heading, 1)}°`);
        set("speed", `${fixed(Math.hypot(num(speed.vx), num(speed.vy)), 2)} · ω ${fixed(speed.omega, 2)}`);
        set("gyro", `${fixed(gyro.yaw, 1)}° · ${fixed(gyro.rate, 1)}°/s`);
        set("loop", fixed(runtime.loopHz, 1));
        set("time", `${fixed(runtime.simTime, 1)} · ${formatUptime(runtime.wallTime)}`);

        const modules = runtime.world?.modules || [];
        if (this.moduleList && this.moduleList.dataset.signature !== String(modules.length)) {
            this.moduleList.innerHTML = "";
            modules.forEach((module, index) => {
                this.moduleList.append(
                    el(
                        "div",
                        { class: "module-row", dataset: { index } },
                        el("span", { class: "module-name" }, module.name || `M${index}`),
                        el("div", { class: "meter" }, el("i", {})),
                        el("strong", {}, "0.00"),
                    ),
                );
            });
            this.moduleList.dataset.signature = String(modules.length);
        }
        modules.forEach((module, index) => {
            const row = this.moduleList?.children[index];
            if (!row) return;
            const ratio = clamp(Math.abs(num(module.speed)) / 5, 0, 1);
            row.querySelector("i").style.width = `${ratio * 100}%`;
            setText(row.querySelector("strong"), fixed(module.speed, 2));
        });

        const cameras = runtime.world?.cameras || [];
        const visible = cameras.reduce((total, camera) => total + (camera.tags?.length || 0), 0);
        if (this.visionSummary) {
            setText(this.visionSummary, `${cameras.length} camera${cameras.length === 1 ? "" : "s"} · ${visible} tag${visible === 1 ? "" : "s"}`);
        }
        if (this.cameraList) {
            const signature = cameras.map((camera) => `${camera.camera}:${camera.tags?.length || 0}`).join("|");
            if (this.cameraList.dataset.signature !== signature) {
                this.cameraList.innerHTML = "";
                if (!cameras.length) {
                    this.cameraList.append(el("p", { class: "muted small" }, "Waiting for a simulated camera."));
                }
                for (const camera of cameras) {
                    this.cameraList.append(
                        el(
                            "div",
                            { class: "camera-row" },
                            icon("camera", 16),
                            el("div", {}, el("strong", {}, camera.camera), el("span", {}, `${fixed(camera.fov, 0)}° · ${(camera.tags || []).length} tags`)),
                            el("span", { class: `badge ${(camera.tags || []).length ? "badge-success" : "badge-muted"}` }, `${(camera.tags || []).length}`),
                        ),
                    );
                }
                this.cameraList.dataset.signature = signature;
            }
        }
        const tagEntries = cameras.flatMap((camera) => (camera.tags || []).map((tag) => ({ ...tag, camera: camera.camera })));
        if (this.tagList) {
            const signature = tagEntries.map((tag) => `${tag.id}:${tag.distance.toFixed(2)}`).join("|");
            if (this.tagList.dataset.signature !== signature) {
                this.tagList.innerHTML = "";
                if (!tagEntries.length) this.tagList.append(el("p", { class: "muted small" }, "No tags in view."));
                for (const tag of tagEntries) {
                    this.tagList.append(
                        el(
                            "div",
                            { class: "tag-row" },
                            el("span", { class: "badge badge-warning" }, `#${tag.id}`),
                            el("span", {}, tag.camera),
                            el("strong", { class: "monospace" }, `${fixed(tag.distance, 2)} m`),
                        ),
                    );
                }
                this.tagList.dataset.signature = signature;
            }
        }
    }

    _placePose() {
        this.canvas2d.placePose = true;
        this.canvas2d.canvas.classList.add("placing");
        this.toast("Place robot", "Click the field to move the simulated robot there.", "info");
    }

    _confirmRestart() {
        if (!window.confirm("Restart the robot loop with the current profile?")) return;
        this.store.restart();
        this.toast("Restarting", "The robot loop will restart from the station pose.", "info");
    }

    destroy() {
        this.deactivate();
        this._stopLoop();
        this.canvas2d?.dispose();
        this.scene3d?.dispose();
        this.unsubscribeSettings?.();
        this.unsubscribeState?.();
        document.removeEventListener("visibilitychange", this._onVisibility);
    }
}
