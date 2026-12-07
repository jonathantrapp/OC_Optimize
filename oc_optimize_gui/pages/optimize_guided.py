"""Guided optimization: the same supervised workflow as the Advanced view,
told as six plain-language steps for someone who has never tuned a GPU.

Nothing here runs a command of its own. Every action calls the Optimize
page's controller (``_run`` → ``confirm_and_run``), so the gate, watchdog,
journal and rollback apply exactly as in Advanced mode, and a step's button is
enabled only when the matching Advanced button is.
"""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from .. import theme
from ..widgets.common import Panel, button, label

DONE, CURRENT, BLOCKED, LATER = "done", "current", "blocked", "later"


class StepNumber(QWidget):
    """Square step marker: number while open, check when done, outline when
    blocked. Shape and glyph carry the state, not color alone."""

    def __init__(self, number, parent=None):
        super().__init__(parent)
        self.number, self.state = number, LATER
        self.setFixedSize(QSize(22, 22))

    def set_state(self, state):
        self.state = state
        self.update()

    def paintEvent(self, _event):
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        box = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        if self.state == CURRENT:
            painter.fillRect(box, p.q("accent"))
            painter.setPen(p.q("bg"))
        elif self.state == DONE:
            painter.fillRect(box, p.q("surface_raised"))
            painter.setPen(QPen(p.q("ok"), 1))
            painter.drawRect(box)
        else:
            painter.setPen(QPen(p.q("border") if self.state == LATER else p.q("warn"), 1,
                                Qt.PenStyle.DashLine if self.state == BLOCKED else Qt.PenStyle.SolidLine))
            painter.drawRect(box)
            painter.setPen(p.q("text_dim"))
        if self.state == DONE:
            pen = QPen(p.q("ok"), 2)
            painter.setPen(pen)
            painter.drawPolyline([box.center() + d for d in (QPointF(-5, 0), QPointF(-1, 4), QPointF(5, -4))])
            return
        painter.setFont(theme.font("caption_num"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, str(self.number))


class GuidedFlow(QWidget):
    """Six steps; only the current one carries the primary button."""

    STEPS = (
        ("check", "Check your graphics card",
         "OC Optimize reads your GPU and decides whether it may change anything. Unsupported cards stay read-only."),
        ("goal", "Choose what you want",
         "Pick a goal. You can change the details later in Advanced."),
        ("gate", "Run the safety check",
         "A short supervised test proves that changes can be applied and undone on this card, driver and app "
         "version. Nothing else unlocks until it passes."),
        ("vf", "Find your card's limits",
         "The app raises clocks one voltage step at a time under load, backs off at the first error and saves "
         "candidate profiles. Leave the PC alone while it runs."),
        ("validate", "Prove a candidate is stable",
         "The best candidate runs whole-curve stress, load changes and a heat soak. Only a profile that passes "
         "counts as validated."),
        ("use", "Use it",
         "Validated profiles appear on the Profiles page. Nothing is applied at startup; you choose when."),
    )

    def __init__(self, page):
        super().__init__()
        self.page = page
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, theme.XS, 0)
        col.setSpacing(theme.XS)
        panel = Panel("Guided optimization")
        grid = QGridLayout()
        grid.setHorizontalSpacing(theme.MD)
        grid.setVerticalSpacing(theme.MD)
        grid.setColumnStretch(1, 1)
        self.numbers, self.titles, self.texts, self.notes, self.actions = {}, {}, {}, {}, {}
        for r, (key, title, text) in enumerate(self.STEPS):
            number = StepNumber(r + 1)
            heading = label(title, "section")
            desc = label(text, obj="Dim")
            desc.setWordWrap(True)
            desc.setMaximumWidth(640)
            note = label("", obj="Dim")
            note.setWordWrap(True)
            body = QVBoxLayout()
            body.setSpacing(2)
            body.addWidget(heading)
            body.addWidget(desc)
            extra = self._extra(key)
            if extra is not None:
                body.addLayout(extra)
            body.addWidget(note)
            action = self._action(key)
            grid.addWidget(number, r, 0, Qt.AlignmentFlag.AlignTop)
            grid.addLayout(body, r, 1)
            if action is not None:
                grid.addWidget(action, r, 2, Qt.AlignmentFlag.AlignTop)
            self.numbers[key], self.titles[key], self.texts[key], self.notes[key] = number, heading, desc, note
            self.actions[key] = action
        panel.body_layout.addLayout(grid)
        col.addWidget(panel)
        col.addStretch(1)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def _extra(self, key):
        if key == "goal":
            self.goal = QComboBox()
            self.goal.setAccessibleName("Optimization goal (guided)")
            src = self.page.goal
            for i in range(src.count()):
                self.goal.addItem(src.itemText(i), src.itemData(i))
            self.goal.setCurrentIndex(src.currentIndex())
            self.goal.currentIndexChanged.connect(src.setCurrentIndex)
            src.currentIndexChanged.connect(self._sync_goal)
            row = QHBoxLayout()
            row.addWidget(self.goal)
            row.addStretch(1)
            return row
        if key == "validate":
            self.candidate = QComboBox()
            self.candidate.setAccessibleName("Candidate profile to validate (guided)")
            self.candidate.currentIndexChanged.connect(self._pick_candidate)
            row = QHBoxLayout()
            row.addWidget(label("Candidate", obj="Dim"))
            row.addWidget(self.candidate, 1)
            return row
        return None

    def _action(self, key):
        if key == "check":
            return button("Diagnostics", lambda: self._open("Diagnostics"), tip="Open the Diagnostics page")
        if key == "goal":
            return None
        if key == "use":
            return button("Open Profiles", lambda: self._open("Profiles"), tip="Open the Profiles page")
        texts = {"gate": "Run safety check", "vf": "Start characterization", "validate": "Validate"}
        return button(texts[key], lambda _=False, k=key: self.page._run(k))

    def _open(self, title):
        window = self.page.window_ref
        if window is None:
            return
        from ..main_window import PAGES
        for index, (name, _cls) in enumerate(PAGES):
            if name == title:
                window.select_page(index)

    def _sync_goal(self, index):
        if self.goal.currentIndex() != index:
            self.goal.blockSignals(True)
            self.goal.setCurrentIndex(index)
            self.goal.blockSignals(False)

    def _pick_candidate(self, index):
        if 0 <= index < self.page.candidate.count():
            self.page.candidate.setCurrentIndex(index)
        self.refresh()

    # ---- state
    def refresh(self):
        """Re-derive every step from the page's controller state."""
        page, session = self.page, self.page.session
        src = page.candidate
        self.candidate.blockSignals(True)
        self.candidate.clear()
        for i in range(src.count()):
            self.candidate.addItem(src.itemText(i), src.itemData(i))
        self.candidate.setCurrentIndex(src.currentIndex())
        self.candidate.blockSignals(False)

        allowed = session.writes_allowed
        running = session.runner.running
        safety = session.safety()
        gate_ok = bool(safety.gate and safety.gate["passed"])
        vf_done = page.step_state["vf"].kind == "pass"
        validated = page.step_state["validate"].kind == "pass"
        has_candidate = src.currentData() is not None
        cap = session.capability

        # The goal always has a value, so it is never the step that waits.
        done = {"check": allowed, "goal": allowed, "gate": gate_ok,
                "vf": vf_done, "validate": validated, "use": False}
        current = None
        if allowed:
            for key in ("gate", "vf", "validate", "use"):
                if not done[key]:
                    current = key
                    break
        for key, _t, _d in self.STEPS:
            if key == "check":
                state = DONE if allowed else BLOCKED
            elif not allowed:
                state = LATER
            elif done[key]:
                state = DONE
            elif key == current:
                state = CURRENT
            else:
                state = LATER
            self.numbers[key].set_state(state)
            self.titles[key].setEnabled(state != LATER)
            action = self.actions.get(key)
            if action is not None:
                kind = "Primary" if state == CURRENT else ""
                if action.objectName() != kind:
                    action.setObjectName(kind)
                    action.style().unpolish(action)
                    action.style().polish(action)
                if key in page.step_buttons:
                    action.setEnabled(page.step_buttons[key].isEnabled())
        warn = theme.current().warn
        check = self.notes["check"]
        if allowed:
            check.setText(f"{cap.name}: supported for tuning." if cap else "Supported for tuning.")
            check.setStyleSheet("")
        else:
            check.setText(session.write_block_reason() + " You can still watch telemetry, browse history and "
                          "compare profiles.")
            check.setStyleSheet(f"color: {warn};")
        self.goal.setEnabled(allowed and not running)
        self.notes["goal"].setText(page.goal_text.text())
        gate_text = page.step_state["gate"].text
        self.notes["gate"].setText("" if not allowed else ("Passed " + gate_text.removeprefix("passed ") + "."
                                                           if gate_ok else "Not run yet." if gate_text == "not run"
                                                           else "Failed: open History for the details."))
        hours = getattr(page, "estimate_hours", None)
        self.notes["vf"].setText(("Not run yet. " if not vf_done else "Done: " + page.step_state["vf"].text + ". ")
                                 + (f"Expect about {hours:.1f} h with the chosen goal." if hours and allowed else "")
                                 if allowed else "")
        self.notes["validate"].setText(("" if has_candidate else "No candidates for this GPU yet. ")
                                       + (page.step_state["validate"].text if validated else "") if allowed else "")
        self.candidate.setEnabled(allowed and has_candidate and not running)
        self.notes["use"].setText("")
        for note in self.notes.values():
            note.setVisible(bool(note.text()))
        self.current = current
