"""Live monitoring dashboard (Ctrl+1)."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QSplitter, QVBoxLayout, QWidget

from .. import theme
from ..services.device import PRESETS, SCENARIOS
from ..widgets.chart import Limit, Series, TraceChart
from ..widgets.common import Panel, Readout, Sheet, chart_actions, label
from .base import Page

WINDOWS = (("60 s", 60), ("5 min", 300), ("15 min", 900))


class MonitorPage(Page):
    title = "Monitor"

    def __init__(self, session, window=None):
        super().__init__(session, window)
        s = session
        self.subtitle.setText("Live telemetry at 2 Hz" + (" · simulated device" if s.simulated else ""))
        if s.simulated:
            self.scenario = QComboBox()
            for key, (text, _f) in SCENARIOS.items():
                self.scenario.addItem(text, key)
            self.scenario.setCurrentIndex(list(SCENARIOS).index(s.device.scenario))
            self.scenario.setToolTip("Load pattern of the simulated device")
            self.scenario.setAccessibleName("Simulated load scenario")
            self.scenario.currentIndexChanged.connect(lambda _i: s.device.set_scenario(self.scenario.currentData()))
            self.add_header_widget(label("Load", obj="Dim"))
            self.add_header_widget(self.scenario)
        self.window_box = QComboBox()
        for text, seconds in WINDOWS:
            self.window_box.addItem(text, seconds)
        self.window_box.setAccessibleName("Chart time window")
        self.window_box.currentIndexChanged.connect(self._window)
        self.add_header_widget(label("Window", obj="Dim"))
        self.add_header_widget(self.window_box)

        # Readouts strip.
        strip = QWidget()
        strip.setObjectName("Panel")
        strip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(strip)
        row.setContentsMargins(theme.XS, theme.XS, theme.XS, theme.XS)
        row.setSpacing(0)
        self.readouts = {
            "clock_mhz": Readout("Core clock (effective)", "MHz", "trace_clock"),
            "voltage_mv": Readout("Core voltage", "mV", "trace_voltage"),
            "power_w": Readout("Board power", "W", "trace_power"),
            "core_c": Readout("Core temperature", "°C", "trace_temp"),
            "hotspot_c": Readout("Hotspot", "°C", "trace_hotspot"),
            "memory_mhz": Readout("Memory clock", "MHz", "trace_memory"),
        }
        for r in self.readouts.values():
            row.addWidget(r, 1)
        self.body.addWidget(strip)

        split = QSplitter(Qt.Orientation.Horizontal)
        charts = QWidget()
        col = QVBoxLayout(charts)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(theme.XS)
        watermark = s.provenance.watermark
        sc = s.scales()
        self.chart_clock = TraceChart(s.buffer, [
            Series("clock_mhz", "Clock", "MHz", "trace_clock", "left", 0, sc["clock_mhz"]),
            Series("voltage_mv", "Voltage", "mV", "trace_voltage", "right", sc["min_mv"], sc["max_mv"], 1),
        ], title="Clock and voltage")
        self.chart_power = TraceChart(s.buffer, [
            Series("power_w", "Power", "W", "trace_power", "left", 0, sc["power_w"], 1),
            Series("core_c", "Core", "°C", "trace_temp", "right", 20, 100, 1),
            Series("hotspot_c", "Hotspot", "°C", "trace_hotspot", "right", 20, 100, 1, dashed=True),
        ], title="Power and temperature")
        for chart, name in ((self.chart_clock, "Clock (MHz) · voltage (mV)"),
                            (self.chart_power, "Board power (W) · core and hotspot (°C)")):
            chart.set_watermark(watermark)
            chart.empty_text = "Waiting for the first telemetry sample from the GPU."
            panel = Panel(name).set_flush()
            chart_actions(panel, chart, "monitor", lambda c=chart: f"{c.title} · {s.provenance.watermark or 'measured'}"
                          f" · {s.gpu_name()}", fit=chart.set_fit)
            panel.add(chart, 1)
            col.addWidget(panel, 1)
        split.addWidget(charts)

        side = QWidget()
        side_col = QVBoxLayout(side)
        side_col.setContentsMargins(0, 0, 0, 0)
        side_col.setSpacing(theme.XS)
        cap = s.capability
        ident = Panel("Device")
        self.ident = Sheet([("name", "Name"), ("chip", "Chip"), ("arch", "Architecture"), ("vram", "Memory"),
                            ("driver", "Driver"), ("pci", "PCI device / board"), ("uuid", "UUID"),
                            ("support", "Support level")], label_width=110)
        ident.add(self.ident)
        side_col.addWidget(ident)
        live = Panel("Operating state")
        self.live = Sheet([("target", "Driver target", "MHz"), ("pstate", "P-state"), ("limit", "Power limit", "W"),
                           ("headroom", "Power headroom", "W"), ("limits", "Limiting"), ("load", "Load", "%")],
                          label_width=110)
        live.add(self.live)
        side_col.addWidget(live)
        env = Panel("Safety envelope")
        self.env = Sheet([("board", "Board power stop", "W"), ("core", "Core stop", "°C"), ("hot", "Hotspot stop", "°C"),
                          ("volt", "Voltage ceiling", "mV")], label_width=110)
        env.add(self.env)
        side_col.addWidget(env)
        side_col.addStretch(1)
        side.setMinimumWidth(300)
        side.setMaximumWidth(380)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        self.body.addWidget(split, 1)

        if cap:
            self.ident.set("name", cap.name)
            self.ident.set("chip", cap.chip)
            self.ident.set("arch", f"{cap.architecture} (gen {cap.generation})" if cap.architecture else None)
            self.ident.set("vram", f"{cap.vram_mib} MiB {cap.ram or ''}".strip() if cap.vram_mib else cap.ram)
            self.ident.set("driver", cap.driver)
            self.ident.set("pci", f"{(cap.device_id or 0) >> 16:04X} / {(cap.subsystem_id or 0) >> 16:04X}:"
                                  f"{(cap.subsystem_id or 0) & 0xFFFF:04X}" if cap.device_id else None)
            p = theme.current()
            self.ident.set("support", cap.level, p.ok if cap.writes_allowed else p.warn)
            self.ident.values["support"].setToolTip(cap.summary())
        self.ident.set("uuid", s.device.uuid[:13] + "…")
        self.ident.values["uuid"].setToolTip(s.device.uuid)
        envelope = (cap.envelope if cap else {}) or {}
        self.env.set("board", theme.fmt(envelope.get("board_w"), "w"))
        self.env.set("core", envelope.get("core_c"))
        self.env.set("hot", envelope.get("hotspot_c"))
        self.env.set("volt", envelope.get("max_voltage_mv"))
        if cap and not all(envelope.get(k) for k in ("core_c", "hotspot_c", "max_voltage_mv")):
            note = label(f"Not characterized for {cap.chip or cap.name}: a dash means OC Optimize has no measured "
                         "stop for this GPU, which is one reason writes stay disabled.", obj="Dim")
            note.setWordWrap(True)
            env.add(note)
        limits = []
        if envelope.get("board_w"):
            limits.append(Limit("left", float(envelope["board_w"]), f"{envelope['board_w']:.0f} W stop"))
        if envelope.get("hotspot_c"):
            limits.append(Limit("right", float(envelope["hotspot_c"]), f"{envelope['hotspot_c']} °C hotspot stop"))
        self.chart_power.set_limits(limits)
        s.poller.sampled.connect(self._sample)

    def _window(self, _index):
        seconds = self.window_box.currentData()
        self.chart_clock.set_window(seconds)
        self.chart_power.set_window(seconds)

    def _sample(self, sample):
        if not self.isVisible():
            return
        window = self.window_box.currentData()
        envelope = (self.session.capability.envelope if self.session.capability else {}) or {}
        for key, readout in self.readouts.items():
            lo, avg, hi = self.session.buffer.stats(key, window)
            value = getattr(sample, key)
            state = None
            if key == "power_w" and value and envelope.get("board_w"):
                # Running at the power limit is normal (the driver holds it);
                # only a reading past the envelope stop is a fault.
                state = "fault" if value > envelope["board_w"] * 1.02 else None
            if key == "hotspot_c" and value and envelope.get("hotspot_c"):
                state = "fault" if value >= envelope["hotspot_c"] else ("warn" if value >= envelope["hotspot_c"] - 5 else None)
            if key == "core_c" and value and envelope.get("core_c"):
                state = "fault" if value >= envelope["core_c"] else ("warn" if value >= envelope["core_c"] - 5 else None)
            readout.set(value, lo, avg, hi, state)
        self.live.set("target", theme.fmt(sample.target_mhz, "mhz"))
        self.live.set("pstate", sample.pstate)
        self.live.set("limit", theme.fmt(sample.power_limit_w, "w"))
        headroom = (sample.power_limit_w - sample.power_w) if sample.power_limit_w and sample.power_w is not None else None
        self.live.set("headroom", theme.fmt(headroom, "w"))
        self.live.set("limits", ", ".join(sample.limits) or "none", theme.current().warn if sample.limits else None)
        self.live.set("load", theme.fmt(sample.load_pct, "pct"))
        self.chart_clock.update()
        self.chart_power.update()
