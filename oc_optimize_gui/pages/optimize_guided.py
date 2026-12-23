"""Guided optimization: the same supervised workflow as the Advanced view,
told as six plain-language steps for someone who has never tuned a GPU.

Nothing here runs a command of its own. Every action calls the Optimize
page's controller (``_run`` → ``confirm_and_run``), so the gate, watchdog,
journal and rollback apply exactly as in Advanced mode, and a step's button is
enabled only when the matching Advanced button is.

Wording rule: a passed stress test is evidence of stability under the tested
conditions, never a guarantee. Copy says "tested", "passed", "held"; it does
not say "proven" or "guaranteed".
"""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QComboBox, QFrame, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from .. import theme
from ..gate_hint import gate_failure_note
from ..widgets.common import Panel, button, label

DONE, CURRENT, BLOCKED, LATER = "done", "current", "blocked", "later"
STATE_TEXT = {DONE: "Done", CURRENT: "Next step", BLOCKED: "Blocked", LATER: ""}


class StepNumber(QWidget):
    """Square step marker: filled with the number when current, a check when
    done, dashed when blocked, outlined when later. Shape and glyph carry the
    state, not colour alone."""

    def __init__(self, number, parent=None):
        super().__init__(parent)
        self.number, self.state = number, LATER
        self.setFixedSize(QSize(24, 24))

    def set_state(self, state):
        self.state = state
        self.setAccessibleName(f"Step {self.number}: {STATE_TEXT[state] or 'not yet'}")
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
            painter.setPen(QPen(p.q("ok"), 1))
            painter.drawRect(box)
            painter.setPen(QPen(p.q("ok"), 2))
            c = box.center()
            painter.drawPolyline([c + QPointF(-5, 0), c + QPointF(-1, 4), c + QPointF(5, -4)])
            return
        else:
            painter.setPen(QPen(p.q("warn") if self.state == BLOCKED else p.q("border"), 1,
                                Qt.PenStyle.DashLine if self.state == BLOCKED else Qt.PenStyle.SolidLine))
            painter.drawRect(box)
            painter.setPen(p.q("text_dim"))
        f = theme.font("caption_num")
        f.setBold(self.state == CURRENT)
        painter.setFont(f)
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, str(self.number))


class StepRow(QFrame):
    """One step. The current step's row is boxed (full 1 px accent border on a
    raised surface) and tagged "Next step" in text."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("StepRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("state", LATER)

    def set_state(self, state):
        if self.property("state") != state:
            self.setProperty("state", state)
            self.style().unpolish(self)
            self.style().polish(self)


class GuidedFlow(QWidget):
    """Six steps; only the current one carries the primary button."""

    STEPS = (
        ("check", "Check your graphics card",
         "OC Optimize reads your GPU and decides whether it may change anything. Cards it has not been tested "
         "on stay read-only."),
        ("goal", "Choose a goal",
         "Maximum performance, efficiency or a quick screen. Advanced shows every bound behind the goal."),
        ("gate", "Run the safety check",
         "A short supervised run checks that changes can be applied and rolled back on this card, driver and "
         "app version. The later steps stay locked until it passes."),
        ("vf", "Find your card's limits",
         "Raises clocks one voltage step at a time under load, backs off at the first error and saves candidate "
         "profiles. Leave the PC alone while it runs."),
        ("validate", "Test candidate stability",
         "Runs the candidate through whole-curve stress, load changes and a heat soak. A pass means it held "
         "under these tests. It can still hang in a game: curves that had hung a PC later passed a short "
         "version of these tests."),
        ("use", "Use a tested profile",
         "Profiles that passed are marked on the Profiles page. Nothing is applied at startup; you decide when. "
         "If one ever hangs or crashes a game, stop using it, whatever its result here."),
    )

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.current = None
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, theme.SM, 0)
        col.setSpacing(theme.XS)
        panel = Panel("Guided optimization")
        self.summary = label("", "caption", "Caption")
        panel.add_action(self.summary)
        body = QVBoxLayout()
        body.setSpacing(0)
        self.rows, self.numbers, self.titles, self.tags, self.texts, self.notes, self.actions = ({} for _ in range(7))
        for r, (key, title, text) in enumerate(self.STEPS):
            row = StepRow()
            grid = QGridLayout(row)
            grid.setContentsMargins(theme.SM, theme.SM + 2, theme.SM, theme.SM + 2)
            grid.setHorizontalSpacing(theme.MD)
            grid.setVerticalSpacing(theme.XXS)
            number = StepNumber(r + 1)
            head = QHBoxLayout()
            head.setSpacing(theme.SM)
            heading = label(title, "section")
            tag = label("", "caption", "StepTag")
            head.addWidget(heading)
            head.addWidget(tag)
            head.addStretch(1)
            desc = label(text, obj="Dim")
            desc.setWordWrap(True)
            note = label("", obj="StepNote")
            note.setWordWrap(True)
            grid.addWidget(number, 0, 0, 3, 1, Qt.AlignmentFlag.AlignTop)
            grid.addLayout(head, 0, 1)
            grid.addWidget(desc, 1, 1)
            extra = self._extra(key)
            line = 2
            if extra is not None:
                grid.addLayout(extra, line, 1)
                line += 1
            grid.addWidget(note, line, 1)
            action = self._action(key)
            if action is not None:
                action.setMinimumWidth(150)
                grid.addWidget(action, 0, 2, 2, 1, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
            grid.setColumnStretch(1, 1)
            body.addWidget(row)
            if r < len(self.STEPS) - 1:
                rule = QFrame()
                rule.setObjectName("Rule")
                rule.setFixedHeight(1)
                body.addWidget(rule)
            self.rows[key], self.numbers[key], self.titles[key], self.tags[key] = row, number, heading, tag
            self.texts[key], self.notes[key], self.actions[key] = desc, note, action
        panel.body_layout.addLayout(body)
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
            row.setContentsMargins(0, theme.XS, 0, 0)
            row.addWidget(self.goal)
            row.addStretch(1)
            return row
        if key == "vf":
            self.resume = button("Resume interrupted scan", lambda: self.page._run("vf-resume"),
                                 tip="Continue with the original settings; finished probes are not repeated")
            row = QHBoxLayout()
            row.setContentsMargins(0, theme.XS, 0, 0)
            row.addWidget(self.resume)
            row.addStretch(1)
            return row
        if key == "validate":
            self.candidate = QComboBox()
            self.candidate.setAccessibleName("Candidate profile to test (guided)")
            self.candidate.currentIndexChanged.connect(self._pick_candidate)
            row = QHBoxLayout()
            row.setContentsMargins(0, theme.XS, 0, 0)
            row.addWidget(label("Candidate", obj="Dim"))
            row.addWidget(self.candidate, 1)
            return row
        return None

    def _action(self, key):
        if key == "check":
            return button("Open Diagnostics", lambda: self._open("Diagnostics"), tip="Device, driver and backend checks")
        if key == "goal":
            return None
        if key == "use":
            return button("Open Profiles", lambda: self._open("Profiles"), tip="Open the Profiles page")
        texts = {"gate": "Run safety check", "vf": "Start characterization", "validate": "Test stability"}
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
        done = {"check": allowed, "goal": allowed, "gate": gate_ok, "vf": vf_done, "validate": validated,
                "use": False}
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
            self.rows[key].set_state(state)
            tag = self.tags[key]
            tag.setText(STATE_TEXT[state])
            if tag.property("state") != state:
                tag.setProperty("state", state)
                tag.style().unpolish(tag)
                tag.style().polish(tag)
            self.tags[key].setVisible(state != LATER)
            self.titles[key].setEnabled(state != LATER)
            self.texts[key].setEnabled(state != LATER)
            action = self.actions.get(key)
            if action is not None:
                kind = "Primary" if state == CURRENT else ""
                if action.objectName() != kind:
                    action.setObjectName(kind)
                    action.style().unpolish(action)
                    action.style().polish(action)
                if key in page.step_buttons:
                    action.setEnabled(page.step_buttons[key].isEnabled())
        p = theme.current()
        check = self.notes["check"]
        if allowed:
            check.setText(f"{cap.name}: supported for tuning." if cap else "Supported for tuning.")
            check.setStyleSheet("")
        else:
            check.setText(session.write_block_reason() + " You can still watch telemetry, browse history and "
                          "compare profiles.")
            check.setStyleSheet(f"color: {p.warn};")
        self.goal.setEnabled(allowed and not running)
        self.notes["goal"].setText(page.goal_text.text() if allowed else "")
        gate_text = page.step_state["gate"].text
        self.notes["gate"].setText("" if not allowed else (
            "Passed " + gate_text.removeprefix("passed ") + "." if gate_ok
            else "Not run yet." if gate_text == "not run" else "Running now." if gate_text == "running"
            else gate_failure_note(safety.gate, interrupted=gate_text == "interrupted")))
        hours = getattr(page, "estimate_hours", None)
        vf_note = ("Done: " + page.step_state["vf"].text + "." if vf_done else "Not run yet.")
        if hours and not vf_done:
            vf_note += f" About {hours:.1f} h with this goal (backend estimate)."
        self.resume.setVisible(page.resumable is not None)
        self.resume.setEnabled(page.resume_button.isEnabled())
        if page.resumable is not None and not running:
            vf_note = (f"A scan started {str(page.resumable.get('created'))[:16].replace('T', ' ')} was interrupted "
                       f"after {page.resumable_probes} finished probe{'' if page.resumable_probes == 1 else 's'}. Resume it, or start again from the beginning.")
        self.notes["vf"].setText(vf_note if allowed else "")
        self.notes["validate"].setText("" if not allowed else (
            page.step_state["validate"].text + "." if page.step_state["validate"].kind != "pending" else
            "No candidates for this GPU yet; step 4 creates them." if not has_candidate else "Not run yet."))
        self.candidate.setEnabled(allowed and has_candidate and not running)
        for note in self.notes.values():
            note.setVisible(bool(note.text()))
        steps_done = sum(1 for k in ("check", "goal", "gate", "vf", "validate") if done[k])
        self.summary.setText(f"{steps_done} of 6 done" if allowed else "Read-only GPU")
        self.current = current
        nxt = self.next_title()
        hint = getattr(page, "guided_next", None)
        if hint is not None:
            hint.setText("Nothing to run on a read-only GPU." if not allowed else
                         f"Next: {nxt}." if nxt and not running else "")
            hint.setVisible(bool(hint.text()))

    def next_title(self):
        for key, title, _d in self.STEPS:
            if key == self.current:
                return title
        return None
