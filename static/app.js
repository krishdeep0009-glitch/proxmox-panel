
"use strict";

/* =========================================
   THEME MANAGEMENT
========================================= */

const root = document.documentElement;
const themeButton = document.getElementById("theme");

function applyTheme(theme) {
    const isLight = theme === "light";
    root.classList.toggle("light", isLight);
    root.dataset.theme = isLight ? "light" : "dark";
}

try {
    applyTheme(localStorage.getItem("theme") || "dark");
} catch (error) {
    applyTheme("dark");
    console.warn("Theme storage unavailable:", error);
}

themeButton?.addEventListener("click", () => {
    const nextTheme = root.classList.contains("light") ? "dark" : "light";

    applyTheme(nextTheme);

    try {
        localStorage.setItem("theme", nextTheme);
    } catch (error) {
        console.warn("Unable to save theme:", error);
    }
});


/* =========================================
   CONFIRMATION HANDLER
========================================= */

document.addEventListener("click", event => {
    const button = event.target.closest("[data-confirm]");

    if (!button) return;

    const message = button.dataset.confirm;

    if (message && !window.confirm(message)) {
        event.preventDefault();
        event.stopPropagation();
    }
});


/* =========================================
   FORM SUBMISSION STATE
========================================= */

document.addEventListener("submit", event => {
    const form = event.target;
    const button = event.submitter;

    if (!button || form.dataset.submitting === "true") {
        return;
    }

    form.dataset.submitting = "true";

    // Allow the browser to complete native validation first.
    setTimeout(() => {
        if (form.dataset.submitting === "true") {
            button.classList.add("busy");
        }
    }, 0);
});


/* =========================================
   VPS DEPLOYMENT TYPE HANDLER
========================================= */

const type = document.getElementById("type");
const node = document.getElementById("node");

function syncType() {
    if (!type) return;

    const selectedType = type.value;

    // Show fields matching the selected virtualization type.
    document.querySelectorAll("[data-for]").forEach(element => {
        element.hidden = element.dataset.for !== selectedType;
    });

    // Filter available nodes.
    if (node) {
        node.querySelectorAll("[data-type]").forEach(option => {
            const allowed = option.dataset.type === selectedType;

            option.hidden = !allowed;
            option.disabled = !allowed;
        });

        const selectedOption = node.selectedOptions[0];

        if (selectedOption?.disabled) {
            node.value = "auto";
        }
    }
}

type?.addEventListener("change", syncType);

if (type) {
    syncType();
}


/* =========================================
   NODE TEMPLATE LOADER
========================================= */

const templateList = document.getElementById("template");

let templateRequest;

async function loadTemplates() {
    if (!node || !type || !templateList) return;

    const nodeId = node.value;

    templateList.replaceChildren();

    if (type.value !== "proxmox" || !nodeId || nodeId === "auto") {
        return;
    }

    // Cancel previous request when node selection changes.
    templateRequest?.abort();
    templateRequest = new AbortController();

    templateList.disabled = true;

    try {
        const response = await fetch(
            `/admin/nodes/${encodeURIComponent(nodeId)}/templates`,
            {
                headers: {
                    "Accept": "application/json"
                },
                signal: templateRequest.signal
            }
        );

        const data = await response.json();

        if (!response.ok) {
            throw new Error(data.error || "Unable to load templates.");
        }

        if (!Array.isArray(data)) {
            throw new Error("Invalid template response.");
        }

        const fragment = document.createDocumentFragment();

        data.forEach(template => {
            fragment.appendChild(new Option(template, template));
        });

        templateList.replaceChildren(fragment);

    } catch (error) {
        if (error.name === "AbortError") return;

        console.error("Template loading failed:", error);

        alert(error.message || "Failed to load templates.");

    } finally {
        templateList.disabled = false;
    }
}

node?.addEventListener("change", loadTemplates);


/* =========================================
   VPS LIVE MONITORING
========================================= */

const live = document.getElementById("live");

let pollingTimer = null;
let pollingController = null;
let pollingStopped = false;

function formatNumber(value, digits = 1) {
    const number = Number(value);

    return Number.isFinite(number) ? number.toFixed(digits) : "0";
}

function formatUptime(seconds) {
    const total = Math.max(0, Number(seconds) || 0);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);

    if (hours > 0) {
        return `${hours}h ${minutes}m`;
    }

    return `${minutes}m`;
}

function stopPolling() {
    pollingStopped = true;

    clearTimeout(pollingTimer);
    pollingController?.abort();
}

function updateLiveDisplay(data) {
    const log = document.getElementById("log");
    const metrics = document.getElementById("metrics");
    const progress = live?.querySelector("progress");

    if (log) {
        log.textContent = data.log || "No logs available.";
    }

    if (progress) {
        const deploying = data.status === "deploying";

        progress.hidden = !deploying;

        if (deploying) {
            progress.value = Math.max(
                0,
                Math.min(100, Number(data.progress) || 0)
            );
        }
    }

    if (!metrics) return;

    if (data.error) {
        metrics.textContent = `Error: ${data.error}`;
        return;
    }

    if (data.cpu_pct === undefined) {
        metrics.textContent =
            `Status: ${data.status || "Unknown"} | ${data.progress ?? 0}%`;

        return;
    }

    metrics.textContent =
        `CPU: ${formatNumber(data.cpu_pct)}%  ` +
        `RAM: ${formatNumber(data.ram_mb, 0)} MB  ` +
        `Disk: ${data.disk_gb ?? "N/A"} GB\n` +
        `Network In: ${formatNumber((data.net_in || 0) / 1048576)} MB  ` +
        `Network Out: ${formatNumber((data.net_out || 0) / 1048576)} MB\n` +
        `Uptime: ${formatUptime(data.uptime)}`;
}

async function poll() {
    if (!live || pollingStopped) return;

    pollingController = new AbortController();

    let nextDelay = 8000;

    try {
        const response = await fetch(live.dataset.url, {
            headers: {
                "Accept": "application/json"
            },
            cache: "no-store",
            signal: pollingController.signal
        });

        if (!response.ok) {
            throw new Error(`Server returned HTTP ${response.status}`);
        }

        const data = await response.json();

        if (pollingStopped) return;

        // Reload after deployment completes.
        if (
            live.dataset.state === "deploying" &&
            data.status !== "deploying"
        ) {
            stopPolling();
            location.reload();
            return;
        }

        updateLiveDisplay(data);

        nextDelay = data.status === "deploying" ? 2000 : 8000;

    } catch (error) {
        if (error.name !== "AbortError") {
            console.error("Live monitoring error:", error);

            const metrics = document.getElementById("metrics");

            if (metrics) {
                metrics.textContent = "Connection interrupted. Retrying...";
            }
        }

        nextDelay = 10000;

    } finally {
        pollingController = null;

        if (!pollingStopped) {
            pollingTimer = setTimeout(poll, nextDelay);
        }
    }
}

// Start monitoring only when the live container exists.
if (live?.dataset.url) {
    poll();
}

// Stop requests when leaving the page.
window.addEventListener("pagehide", stopPolling);
