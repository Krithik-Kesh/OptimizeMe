"use strict";

const byId = id => document.getElementById(id);
let token;
let demoStarting = false;
let appRows = "";
let stopped = false;

async function post(path, data) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-OptimizeMe-Token": token},
    body: JSON.stringify(data)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

async function requestQuit(app, button) {
  if (!window.confirm(`Ask ${app.name} to quit? It may prompt you to save your work.`)) return;
  button.disabled = true;
  try {
    const result = await post("/api/quit", {pid: app.pid, launched: app.launched});
    byId("notice").textContent = result.message;
  } catch (error) {
    byId("notice").textContent = error.message;
    button.disabled = false;
  }
}

function renderApps(apps) {
  const serialized = JSON.stringify(apps);
  if (serialized === appRows) return;
  appRows = serialized;
  const focused = document.activeElement?.dataset.appKey;
  const rows = apps.map(app => {
    const row = document.createElement("tr");
    const activity = app.active ? "Foreground" : `Background · ${Math.floor(app.idle_seconds / 60)} min`;
    for (const value of [app.name || `PID ${app.pid}`, `${app.cpu.toFixed(1)}%`,
      app.baseline === null ? "Learning" : `${app.baseline.toFixed(1)}%`, activity]) {
      row.insertCell().textContent = value;
    }
    const action = row.insertCell();
    if (app.flagged) {
      row.className = "flagged";
      const button = document.createElement("button");
      button.textContent = "Review quit";
      button.dataset.appKey = `${app.pid}-${app.launched}`;
      button.setAttribute("aria-label", `Review quitting ${app.name || app.pid}`);
      button.addEventListener("click", () => requestQuit(app, button));
      action.append(button);
    }
    return row;
  });
  byId("apps").replaceChildren(...rows);
  if (focused) {
    for (const button of byId("apps").querySelectorAll("button")) {
      if (button.dataset.appKey === focused) button.focus();
    }
  }
}

async function refresh() {
  if (stopped) return;
  try {
    const response = await fetch("/api/status");
    if (!response.ok) throw new Error("Local backend unavailable");
    const state = await response.json();
    if (stopped) return;
    token = state.token;
    byId("quit").disabled = false;
    byId("status").textContent = state.error ? "Telemetry unavailable" :
      state.sampled_at ? `Sampled at ${new Date(state.sampled_at * 1000).toLocaleTimeString()}` : "Collecting telemetry…";
    byId("battery").textContent = state.battery_percent == null ? "—" : `${state.battery_percent}%`;
    byId("power").textContent = state.on_battery == null ? "Power source unknown" :
      state.on_battery ? "On battery" : "Plugged in";
    byId("load").textContent = state.load_per_core ?? "—";
    byId("alerts").textContent = state.sampled_at ? state.apps.filter(app => app.flagged).length : "—";
    renderApps(state.apps);
    const alertCount = state.apps.filter(app => app.flagged).length;
    byId("activity-summary").textContent = !state.sampled_at ? "Waiting for app activity…" :
      alertCount ? "Review apps with sustained high background CPU usage." :
        state.apps.length ? "No apps need attention right now." : "No visible apps found.";

    const learned = byId("policy").querySelector('[value="learned"]');
    learned.disabled = !state.learned_available;
    learned.textContent = state.learned_available ? "LinUCB" : "LinUCB (unavailable)";
    const summary = state.demo_summary;
    const phase = state.demo_status;
    byId("demo-results").hidden = Object.keys(summary).length === 0;
    byId("demo-profile").textContent = summary.profile
      ? summary.profile[0].toUpperCase() + summary.profile.slice(1) : "—";
    byId("demo-limit").textContent = summary.worker_limit ?? "—";
    byId("demo-count").textContent = summary.completed ?? "—";
    byId("demo-time").textContent = summary.elapsed_seconds == null ? "—" : `${summary.elapsed_seconds} s`;
    if (!demoStarting) {
      byId("demo-status").textContent = {
        idle: "", running: "Running sample jobs…", completed: "Sample jobs complete.",
        failed: "Some sample jobs failed. You can try again."
      }[phase];
    }
    byId("demo").querySelector("button").disabled = demoStarting || phase === "running";
  } catch {
    token = undefined;
    byId("quit").disabled = true;
    byId("status").textContent = "Local backend unavailable";
    byId("demo").querySelector("button").disabled = true;
  }
}

byId("demo").addEventListener("submit", async event => {
  event.preventDefault();
  if (!token || demoStarting) return;
  demoStarting = true;
  event.submitter.disabled = true;
  byId("demo-status").textContent = "Starting demo…";
  try {
    await post("/api/demo", {policy: byId("policy").value});
  } catch (error) {
    byId("demo-status").textContent = error.message;
    event.submitter.disabled = false;
  } finally {
    demoStarting = false;
  }
});
byId("quit").addEventListener("click", async () => {
  const button = byId("quit");
  button.disabled = true;
  try {
    await post("/api/shutdown", {});
    stopped = true;
    token = undefined;
    byId("status").textContent = "OptimizeMe has stopped. You can close this tab.";
    button.disabled = true;
    byId("demo").querySelector("button").disabled = true;
    renderApps([]);
  } catch (error) {
    byId("status").textContent = error.message;
    button.disabled = false;
  }
});
refresh();
setInterval(refresh, 3000);
