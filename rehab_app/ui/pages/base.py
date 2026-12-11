"""Common page base class and small layout helpers."""
from __future__ import annotations

from typing import Callable

from PySide6.QtWidgets import QFrame, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from ..context import AppContext


class Page(QWidget):
    """A screen in the clinician window. Main window forwards worker signals to the
    currently visible page via the on_* hooks."""

    title = ""

    def __init__(self, ctx: AppContext, navigate: Callable[..., None]):
        super().__init__()
        self.setObjectName("page")
        self.ctx = ctx
        self.navigate = navigate

    # lifecycle
    def on_enter(self, **kwargs): ...
    def on_leave(self): ...
    def can_leave(self) -> bool:
        return True

    # worker hooks
    def on_frame(self, frame, phase: str, elapsed: float, duration: float): ...
    def on_countdown(self, n: int): ...
    def on_phase(self, phase: str): ...
    def on_take_started(self, take: int, total: int): ...
    def on_take_done(self, take: int, total: int, info: dict, video: str): ...
    def on_reference_done(self, ref, videos: list[str]): ...
    def on_rep_done(self, video: str, duration: float): ...
    def on_error(self, msg: str): ...


def delete_session_dialog(parent, ctx, session_id: int) -> bool:
    """Ask, then delete a session with its data and videos. True if it was deleted."""
    from ...config import MOVEMENTS_BY_ID
    from ...data.video import remove_video_files
    s = ctx.db.get_session(session_id)
    if s is None:
        return False
    when = s["started_at"][:16].replace("T", " ")
    box = QMessageBox(QMessageBox.Warning, "Delete session",
                      f"Delete the session of {when} ({MOVEMENTS_BY_ID[s['movement_id']].name})?",
                      QMessageBox.Cancel, parent)
    box.setInformativeText("Its results and repetition videos are removed for good. The "
                           "reference it used is kept. This cannot be undone.")
    delete = box.addButton("Delete session", QMessageBox.DestructiveRole)
    box.setDefaultButton(QMessageBox.Cancel)
    box.exec()
    if box.clickedButton() is not delete:
        return False
    remove_video_files(ctx.db.delete_session(session_id))
    return True


def card(*widgets, title: str | None = None, spacing: int = 10,
         info: str | None = None) -> QFrame:
    """info: key into info_text.INFO - adds the "i" icon next to the title."""
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(spacing)
    if title and info:
        from ..widgets import with_info
        lay.addWidget(with_info(heading(title, 2), info))
    elif title:
        lay.addWidget(heading(title, 2))
    for w in widgets:
        lay.addWidget(w)
    return f


def heading(text: str, level: int = 1) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName(f"h{level}")
    return lbl


def muted(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("muted")
    lbl.setWordWrap(True)
    return lbl


def button(text: str, kind: str | None = None, slot=None) -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setObjectName(kind)
    if slot:
        b.clicked.connect(slot)
    return b
