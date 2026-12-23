"""Page scaffold: header strip (title, context actions) and a body."""

from pathlib import Path

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QVBoxLayout, QWidget

from .. import theme
from ..widgets.common import label


class Page(QWidget):
    title = ""

    def __init__(self, session, window=None):
        super().__init__()
        self.session, self.window_ref = session, window
        outer = QVBoxLayout(self)
        outer.setContentsMargins(theme.SM, theme.SM, theme.SM, theme.SM)
        outer.setSpacing(theme.SM)
        header = QHBoxLayout()
        header.setSpacing(theme.SM)
        self.heading = label(self.title, "page", "PageTitle")
        header.addWidget(self.heading)
        self.subtitle = label("", obj="Dim")
        header.addWidget(self.subtitle)
        header.addStretch(1)
        self.header = header
        outer.addLayout(header)
        self.body = QVBoxLayout()
        self.body.setSpacing(theme.XS)
        outer.addLayout(self.body, 1)
        self.active = False

    def toolbar(self):
        """A second header row for filters and source selectors."""
        row = QHBoxLayout()
        row.setSpacing(theme.SM)
        self.body.addLayout(row)
        return row

    def journal_box(self):
        """Journal selector; defaults to the first journal that exists."""
        box = QComboBox()
        box.setAccessibleName("Journal")
        first = None
        for name, path in self.session.journals.items():
            exists = Path(path).is_file()
            box.addItem(name if exists else f"{name} (empty)", name)
            if exists and first is None:
                first = box.count() - 1
        if first is not None:
            box.setCurrentIndex(first)
        return box

    def add_header_widget(self, widget):
        self.header.addWidget(widget)
        return widget

    def set_active(self, active):
        self.active = active
        if active:
            self.activated()

    def activated(self):
        pass
