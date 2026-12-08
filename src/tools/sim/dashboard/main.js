// Dashboard entry point.

import { Store } from "./js/store.js";
import { Application } from "./js/app.js";
import { el, icon } from "./js/dom.js";

const root = document.getElementById("root");
const store = new Store();

function fatal(error) {
    console.error("[dashboard] fatal", error);
    root.innerHTML = "";
    root.append(
        el(
            "div",
            { class: "boot-screen boot-error" },
            icon("warning", 36),
            el("h1", {}, "Dashboard failed to start"),
            el("p", {}, String(error?.message || error)),
            el("button", { class: "button button-primary", onclick: () => location.reload() }, "Reload"),
        ),
    );
}

let app;

try {
    app = new Application(store, root);
    app.mount();
} catch (error) {
    fatal(error);
}

if (app) {
    store.connect();
    window.addEventListener("beforeunload", () => {
        try {
            store.flushSettings();
        } catch {
            // Best effort on unload.
        }
        app.destroy();
        store.close();
    });
    window.addEventListener("unhandledrejection", (event) => {
        console.error("[dashboard] unhandled rejection", event.reason);
        app.toast("Background action failed", String(event.reason?.message || event.reason || "Unknown error"), "error");
    });
}
