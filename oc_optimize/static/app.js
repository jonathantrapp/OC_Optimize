"use strict";

const $ = (id) => document.getElementById(id);
const labels = {reference: "Reference", core: "Core", memory: "Memory", joint: "Bayesian search", confirm: "Confirmation"};
const colors = {lime: "#c1ed75", gray: "#9aa7a4", orange: "#f9ac73"};
let currentData;
let chosenTrial;
let activeRequest;
let displayKey;

function unit(value, suffix, digits = 0) {
  return typeof value === "number" ? value.toFixed(digits) + suffix : "—";
}

function text(id, value) {
  $(id).textContent = value;
}

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function table(id, records, columns, empty) {
  const rows = records.map((record) => {
    const row = element("tr");
    for (const column of columns) {
      const value = column(record);
      const cell = element("td");
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
      if (value === record.state) cell.dataset.state = value;
      row.append(cell);
    }
    return row;
  });
  if (!rows.length) {
    const row = element("tr");
    const cell = element("td", empty);
    cell.colSpan = columns.length;
    row.append(cell);
    rows.push(row);
  }
  $(id).replaceChildren(...rows);
}

function graph(canvas, series, {x, y, xLabel, yLabel, limits = []}) {
  const box = canvas.getBoundingClientRect();
  const width = Math.max(180, box.width);
  const height = Math.max(100, box.height);
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.scale(ratio, ratio);
  const left = 47;
  const top = 21;
  const right = width - 17;
  const bottom = height - 37;
  const X = (v) => left + (right - left) * (v - x[0]) / (x[1] - x[0]);
  const Y = (v) => bottom - (bottom - top) * (v - y[0]) / (y[1] - y[0]);
  context.font = "10px ui-monospace, monospace";
  context.textAlign = "right";
  context.textBaseline = "middle";
  context.fillStyle = "#a1aea9";
  context.strokeStyle = "#303a3c";
  for (let i = 0; i <= 4; i++) {
    const value = y[0] + (y[1] - y[0]) * i / 4;
    context.beginPath();
    context.moveTo(left, Y(value));
    context.lineTo(right, Y(value));
    context.stroke();
    context.fillText(Math.round(value), left - 8, Y(value));
  }
  context.textAlign = "center";
  for (let i = 0; i <= 4; i++) {
    const value = x[0] + (x[1] - x[0]) * i / 4;
    context.fillText(Math.round(value), X(value), bottom + 12);
  }
  context.fillText(xLabel, (left + right) / 2, height - 8);
  context.fillText(yLabel, left - 17, 9);
  context.save();
  context.beginPath();
  context.rect(left, top, right - left, bottom - top);
  context.clip();
  for (const [value, color] of limits) {
    context.setLineDash([3, 4]);
    context.strokeStyle = color;
    context.beginPath();
    context.moveTo(left, Y(value));
    context.lineTo(right, Y(value));
    context.stroke();
  }
  context.setLineDash([]);
  for (const {points, color} of series) {
    context.strokeStyle = color;
    context.fillStyle = color;
    context.lineWidth = 2;
    context.beginPath();
    let previous = false;
    for (const [horizontal, vertical] of points) {
      if (vertical === null) {
        previous = false;
        continue;
      }
      if (previous) context.lineTo(X(horizontal), Y(vertical));
      else context.moveTo(X(horizontal), Y(vertical));
      previous = true;
    }
    context.stroke();
    if (points.length <= 20) {
      for (const [horizontal, vertical] of points) {
        if (vertical === null) continue;
        context.beginPath();
        context.arc(X(horizontal), Y(vertical), 2.7, 0, Math.PI * 2);
        context.fill();
      }
    }
  }
  context.restore();
}

function hardwareChart(hw) {
  const curve = hw?.vf?.curve ?? [];
  const canvas = $("hw-curve-chart");
  if (!curve.length) {
    canvas.hidden = true;
    return;
  }
  canvas.hidden = false;
  const stable = curve.map((r) => [r.voltage_mv, r.confirmed_offset_mhz === null ? null : r.stock_mhz + r.confirmed_offset_mhz]);
  const recommended = curve.map((r) => [r.voltage_mv, r.recommended_offset_mhz === null ? null : r.stock_mhz + r.recommended_offset_mhz]);
  const values = curve.map((r) => r.stock_mhz).concat(stable.map((p) => p[1]).filter(Number.isFinite));
  graph(canvas, [
    {points: curve.map((r) => [r.voltage_mv, r.stock_mhz]), color: colors.gray},
    {points: recommended, color: colors.orange},
    {points: stable.filter((p) => p[1] !== null), color: colors.lime},
  ], {x: [curve[0].voltage_mv, curve.at(-1).voltage_mv], y: [Math.min(...values) - 30, Math.max(...values) + 30],
    xLabel: "Voltage (mV) · gray stock · orange recommended · green confirmed", yLabel: "MHz"});
}

function charts(data) {
  hardwareChart(data?.hardware);
  const curve = data?.curve ?? [];
  const samples = data?.samples ?? [];
  const limits = data?.experiment?.config.limits ?? {core_c: 80, hotspot_c: 95};
  graph($("curve-chart"), [
    {points: curve.map((r) => [r.voltage_mv, r.stock_mhz]), color: colors.gray},
    {points: curve.map((r) => [r.voltage_mv, r.stable_core_mhz]), color: colors.lime},
  ], {x: [700, 1050], y: [1100, 2140], xLabel: "Voltage (mV)", yLabel: "MHz"});
  graph($("thermal-chart"), [
    {points: samples.map((r, i) => [i + 1, r.core_c]), color: colors.lime},
    {points: samples.map((r, i) => [i + 1, r.hotspot_c]), color: colors.orange},
  ], {
    x: [0, Math.max(4, samples.length)], y: [20, Math.max(100, ...samples.map((s) => s.hotspot_c ?? s.core_c))],
    xLabel: "Sample", yLabel: "°C", limits: [[limits.core_c, colors.lime], [limits.hotspot_c, colors.orange]],
  });
}

function knobs(r) {
  const parts = [];
  if (r.lock_point !== null && r.lock_point !== undefined) parts.push(`lock pt ${r.lock_point}`);
  const points = Object.entries(r.points ?? {});
  if (points.length === 1) parts.push(`pt ${points[0][0]} ${points[0][1] > 0 ? "+" : ""}${points[0][1]} MHz`);
  else if (points.length) parts.push(`${points.length}-point curve`);
  if (r.core_offset_mhz) parts.push(`core ${r.core_offset_mhz > 0 ? "+" : ""}${r.core_offset_mhz}`);
  if (r.memory_offset_mhz) parts.push(`mem +${r.memory_offset_mhz}`);
  return parts.join(" · ") || "stock";
}

function hardware(hw) {
  const mode = hw?.mode ?? "NO DATA";
  const banner = $("hw-mode");
  banner.dataset.mode = mode.startsWith("MIXED") ? "MIXED" : mode;
  banner.textContent = {
    "HARDWARE_MEASURED": "Evidence: HARDWARE_MEASURED · supervised trials on a physical GPU",
    "EMULATED": "Evidence: EMULATED · test-only GPU emulator, not hardware measurements",
    "NO DATA": "Evidence: no hardware records",
  }[mode] ?? `Evidence: ${mode} · only HARDWARE_MEASURED rows are measurements`;
  const gate = hw?.gate;
  const node = $("hw-gate");
  node.dataset.passed = gate ? String(gate.passed) : "";
  node.textContent = gate
    ? `Integration test ${gate.passed ? "PASSED" : "FAILED"} · ${gate.created} · stock loaded peak ${unit(gate.stock_peak_voltage_mv, " mV", 1)} · factory limit ${unit(gate.factory_limit_w, " W")}`
    : "No integration test recorded · experimental writes disabled";
  const curve = hw?.vf?.curve ?? [];
  const measured = curve.filter((r) => r.coverage);
  table("hw-vf-rows", measured, [(r) => r.index, (r) => unit(r.voltage_mv, " mV", 1), (r) => unit(r.stock_mhz, " MHz"),
    (r) => unit(r.screened_offset_mhz, " MHz"), (r) => unit(r.first_failed_offset_mhz, " MHz"),
    (r) => unit(r.confirmed_offset_mhz, " MHz"), (r) => r.coverage], "No V/F characterization yet");
  const vram = hw?.vram;
  text("hw-vram-caption", vram ? `VRAM probes · screened ${unit(vram.screened_stable_mhz, "")} · heat-soaked ${unit(vram.heat_soaked_mhz, "")} (NVAPI P0 delta MHz)` : "VRAM probes (NVAPI P0 delta)");
  table("hw-vram-rows", vram?.probes ?? [], [(r) => unit(r.offset_mhz, " MHz"), (r) => r.outcome,
    (r) => unit(r.work_rate_ratio, "×", 3)], "No VRAM characterization yet");
  table("hw-profile-rows", hw?.profiles ?? [], [(r) => r.name, (r) => `${r.tier}${r.revoked ? " (revoked)" : ""} · ${r.mode ?? "unlabelled"}`, (r) => (r.roles ?? []).join(", "),
    (r) => unit(r.cap_mv, " mV", 1), (r) => unit(r.cap_mhz, " MHz"), (r) => unit(r.margin_mhz, " MHz"),
    (r) => unit(r.memory_offset_mhz, " MHz"), (r) => (r.validation ?? []).map((v) => v.outcome).join(", ") || "not validated"],
    "No hardware profiles yet");
  table("hardware-rows", hw?.trials ?? [], [(r) => r.id.slice(0, 8), (r) => r.phase, (r) => r.tier, knobs,
    (r) => unit(r.peak_voltage_mv, " mV", 1), (r) => unit(r.median_clock_mhz, " MHz"),
    (r) => unit(r.peak_core_c, " °C", 1), (r) => unit(r.peak_hotspot_c, " °C", 1), (r) => unit(r.peak_board_w, " W", 1),
    (r) => r.fault ?? r.outcome ?? r.state, (r) => r.mode ?? "unlabelled"], "No supervised hardware trials in this database");
  table("hw-event-rows", hw?.events ?? [], [(r) => r.at, (r) => r.source, (r) => (r.trial_id ?? "").slice(0, 8),
    (r) => r.detail], "No watchdog or recovery events");
}

function render(data) {
  const run = data.experiment;
  const trials = data.trials ?? [];
  const profiles = data.profiles ?? [];
  const passed = trials.filter((row) => row.state === "passed");
  const selected = data.sample_trial;
  const lastPhase = trials.at(-1)?.phase;
  const maxCore = trials.map((r) => r.metrics?.peak_core_c).concat(data.samples?.map((r) => r.core_c) ?? []).filter(Number.isFinite);
  const maxHotspot = trials.map((r) => r.metrics?.peak_hotspot_c).concat(data.samples?.map((r) => r.hotspot_c) ?? []).filter(Number.isFinite);
  text("run-state", run ? (run.detail ? `${run.state.toUpperCase()} · ${run.detail}` : run.state.toUpperCase()) : "Waiting for a simulated run");
  text("run-id", run?.id ?? "No experiment selected");
  text("trial-count", trials.length);
  text("trial-pass", `${passed.length} passed · ${trials.filter((row) => row.state === "rejected").length} rejected`);
  text("max-core", unit(maxCore.length ? Math.max(...maxCore) : null, " °C", 1));
  text("max-hotspot", unit(maxHotspot.length ? Math.max(...maxHotspot) : null, " °C", 1));
  text("core-ceiling", `Core ceiling ${run?.config.limits.core_c ?? 80} °C`);
  text("hotspot-ceiling", `Hotspot ceiling ${run?.config.limits.hotspot_c ?? 95} °C`);
  text("best-efficiency", unit(profiles.find((p) => p.name === "Efficiency")?.metrics.efficiency, "×", 2));
  text("sample-label", selected ? `Trial #${selected.id} · ${labels[selected.phase]} · ${data.samples.length} samples` : "Select a trial to inspect its samples");

  const ordered = Object.keys(labels);
  $("phases").replaceChildren(...ordered.map((phase, index) => {
    const counts = data.phase_counts?.[phase] ?? {};
    const count = (counts.passed ?? 0) + (counts.rejected ?? 0);
    const style = run?.state === "completed" || index < ordered.indexOf(lastPhase) ? "finished" : phase === lastPhase ? "active" : "";
    const node = element("li", undefined, style);
    node.append(element("strong", labels[phase]), element("small", `${count} finished${counts.pending ? " · sampling" : ""}`));
    return node;
  }));
  $("profiles").replaceChildren(...profiles.map(({name, setting, metrics}) => {
    const node = element("article", undefined, "profile");
    node.append(element("strong", name), element("p", `${setting.voltage_mv} mV · +${setting.core_mhz} core · +${setting.memory_mhz} memory`),
      element("p", `${metrics.performance.toFixed(2)}× performance · ${metrics.efficiency.toFixed(2)}× efficiency`),
      element("p", `${metrics.minimum_headroom_c.toFixed(1)} °C thermal headroom`));
    return node;
  }));
  if (!profiles.length) $("profiles").append(element("p", "No confirmed profiles yet."));
  table("core-rows", data.curve ?? [], [
    (r) => unit(r.voltage_mv, " mV"), (r) => unit(r.stable_offset_mhz, " MHz"),
    (r) => unit(r.first_rejected_offset_mhz, " MHz"), (r) => r.coverage,
  ], "Awaiting core trials");
  table("memory-rows", data.memory ?? [], [(r) => unit(r.offset_mhz, " MHz"), (r) => r.state, (r) => r.reason], "Awaiting memory trials");
  if (displayKey !== JSON.stringify([run?.id, trials.map((r) => [r.id, r.state, r.reason])])) {
    displayKey = JSON.stringify([run?.id, trials.map((r) => [r.id, r.state, r.reason])]);
    table("trial-rows", [...trials].reverse(), [
      (r) => {
        const button = element("button", "#" + r.id);
        button.type = "button";
        button.addEventListener("click", () => { chosenTrial = r.id; refresh(); $("boundaries").scrollIntoView(); });
        return button;
      }, (r) => labels[r.phase], (r) => unit(r.voltage_mv, " mV"), (r) => unit(r.core_mhz, " MHz"),
      (r) => unit(r.memory_mhz, " MHz"), (r) => r.state, (r) => r.reason,
    ], "No trials yet");
  }
  table("history-rows", data.history ?? [], [(r) => r.date, (r) => r.benchmark, (r) => r.configuration,
    (r) => r.score, (r) => r.provenance], "No historical benchmarks imported");
  hardware(data.hardware);
  charts(data);
}

async function refresh() {
  activeRequest?.abort();
  const controller = new AbortController();
  activeRequest = controller;
  const query = new URLSearchParams(window.location.search);
  if (chosenTrial) query.set("trial", chosenTrial);
  try {
    const response = await fetch("/api/experiment?" + query, {signal: controller.signal});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    currentData = data;
    render(data);
  } catch (error) {
    if (!controller.signal.aborted) text("run-state", error.message || "Could not load experiment");
  }
}

window.addEventListener("resize", () => charts(currentData));
refresh();
setInterval(refresh, 2200);
