"""Session results: per-finger error vs progress, trend across sessions, CSV export."""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...config import FINGERS, MOVEMENTS_BY_ID, session_duration_s
from ...data import export
from ...data.database import session_threshold
from .. import theme
from ..hands import hand_phrase
from ..units import fmt_err, unit_label
from ..widgets import header_info
from ..video_player import play_video
from .base import Page, button, card, delete_session_dialog, heading, muted


LEGEND_SIZE = "14pt"


def glove_connected(servo_status: str | None) -> bool:
    return bool(servo_status) and "not connected" not in servo_status


MOVED_MIN = 3.0            # % of the movement: less than this is tracking jitter


def span_gain(rows, finger: str, x_of, a: float, b: float) -> float | None:
    """How far (in % of the movement) the finger got between x = a and x = b in one
    repetition, from the stored positions; None if they were not stored."""
    pos = [r[f"pos_{finger}"] for r in rows if a <= x_of(r) <= b and r[f"pos_{finger}"] is not None]
    return (max(pos) - pos[0]) if pos else None


def assist_spans(rows, finger: str, x_of) -> list[tuple[float, float]]:
    """(start, end) on the graph's x axis of every stretch in which the glove was moving
    the finger. rows: one repetition's frames, in time order."""
    spans, start, last = [], None, None
    for r in rows:
        if r[f"state_{finger}"] == "assisting":
            if start is None:
                start = x_of(r)
            last = x_of(r)
        elif start is not None:
            spans.append((start, x_of(r)))
            start = None
    if start is not None:
        spans.append((start, last))
    return spans


class ResultsPage(Page):
    title = "Results"

    def __init__(self, ctx, navigate):
        super().__init__(ctx, navigate)
        self.session_box = QComboBox()
        self.session_box.currentIndexChanged.connect(self._show_session)
        self.summary = muted("")
        self.kick_info = muted("")
        self.kick_info.setWordWrap(True)
        # legend under the graph: on the graph it always ended up covering some curve
        self.curve_legend = QLabel(" &nbsp;&nbsp; ".join(
            [f"<span style='color:{theme.FINGER_COLORS[f]}'>▬</span>&nbsp;{f.capitalize()}"
             for f in FINGERS]
            + ["▲&nbsp;glove&nbsp;takes&nbsp;over", "<b>▬</b>&nbsp;moved&nbsp;by&nbsp;the&nbsp;glove",
               "△&nbsp;glove&nbsp;signalled,&nbsp;finger&nbsp;not&nbsp;moved",
               "-&nbsp;-&nbsp;threshold"]))
        self.curve_legend.setStyleSheet("font-size: 17px;")
        self.curve_legend.setWordWrap(True)

        pg.setConfigOptions(antialias=True, background="w", foreground=theme.TEXT)
        self.curve_plot = pg.PlotWidget()
        self.curve_plot.setLabel("bottom", "Movement time (% of the planned duration)")
        self.curve_plot.setLabel("left", "Error (% of hand size)")
        self.curve_plot.showGrid(y=True, alpha=0.2)

        self.trend_plot = pg.PlotWidget()
        self.trend_plot.setLabel("bottom", "Session # (this movement)")
        self.trend_plot.setLabel("left", "Mean error (% of hand size)")
        self.trend_plot.addLegend(offset=(-10, 10), labelTextSize=LEGEND_SIZE)
        self.trend_plot.showGrid(y=True, alpha=0.2)

        self.table = QTableWidget(len(FINGERS), 4)
        self.table.setHorizontalHeaderLabels(["Finger", "Mean error", "Above threshold",
                                              "Time glove assisting"])
        header_info(self.table, 1, "Mean error", "error")
        header_info(self.table, 2, "Above threshold", "time_above")
        header_info(self.table, 3, "Time glove assisting", "time_assist")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setMaximumHeight(200)
        self.table.verticalHeader().setDefaultSectionSize(28)

        top = QHBoxLayout()
        top.addWidget(heading("Results"))
        top.addStretch()
        top.addWidget(button("Delete session…", "danger", self._delete_session))
        top.addSpacing(12)
        top.addWidget(button("Export session CSV", slot=self._export_session))
        top.addWidget(button("Export reference CSV", slot=self._export_reference))
        top.addWidget(button("Export all patient data", slot=self._export_patient))

        sel = QHBoxLayout()
        sel.addWidget(self.session_box, 1)
        sel.addWidget(button("← Back to patient", slot=lambda: self.navigate("home")))

        plots = QHBoxLayout()
        plots.addWidget(card(self.curve_plot, self.curve_legend, muted(
            "Part of the movement still missing, mean across repetitions. Past “time up” the "
            "repetition runs on while the glove finishes the movement (6 s at most)."),
            self.kick_info,
                             title="Error through the movement", info="error"), 1)
        plots.addWidget(card(self.trend_plot, muted("Mean error per session of this movement "
                                                    "(lower = closer to the reference)."),
                             title="Progress across sessions", info="mean_error"), 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.addLayout(top)
        lay.addLayout(sel)
        lay.addWidget(self.summary)
        lay.addLayout(plots, 1)
        self.video_row = QHBoxLayout()
        vids = QWidget()
        vids.setLayout(self.video_row)
        bottom = QHBoxLayout()
        bottom.addWidget(card(self.table, title="Per-finger summary"), 3)
        bottom.addWidget(card(vids, title="Videos"), 2)
        lay.addLayout(bottom)

    def on_enter(self, session_id: int | None = None, **kwargs):
        sessions = self.ctx.db.list_sessions(self.ctx.patient_id)
        self.session_box.blockSignals(True)
        self.session_box.clear()
        for s in sessions:
            self.session_box.addItem(
                f"{s['started_at'][:16].replace('T', ' ')} · {MOVEMENTS_BY_ID[s['movement_id']].name}"
                f" · {s['speed_pct']:.0f}% · {s['reps_done']}/{s['reps']} reps", s["id"])
        self.session_box.blockSignals(False)
        if session_id is not None:
            idx = self.session_box.findData(session_id)
            self.session_box.setCurrentIndex(max(idx, 0))
        self._show_session()

    def _sid(self):
        return self.session_box.currentData()

    def _show_session(self):
        self.curve_plot.clear()
        self.trend_plot.clear()
        sid = self._sid()
        self._fill_videos(sid)
        if sid is None:
            self.summary.setText("No sessions recorded yet.")
            self.table.clearContents()
            return
        s = self.ctx.db.get_session(sid)
        frames = self.ctx.db.session_frames(sid)
        thr = session_threshold(s)
        units, hand = s["err_units"], s["hand_size_mm"]
        self.curve_plot.setLabel("left", "Still missing (% of movement)" if units == "move"
                                 else f"Error ({unit_label(units)})")
        self.trend_plot.setLabel("left", f"Mean error ({unit_label(units)})")

        # --- how much of the movement is still missing, against time. x = % of the planned
        # movement time; past 100 % the time is up and the glove finishes the movement.
        # Thin line = the patient, bold = the glove moving the finger, ▲ = it kicks in.
        duration = session_duration_s(s["speed_pct"])
        x_of = lambda r: 100.0 * r["t_s"] / duration
        reps = {}
        for r in frames:
            reps.setdefault(r["rep"], []).append(r)
        x_max = max([100.0] + [x_of(rows[-1]) for rows in reps.values()])
        grid = np.linspace(0, x_max, int(round(x_max)) + 1)
        kicks: dict[tuple, list[str]] = {}      # (rep, when, moved, reached) -> fingers
        for f in FINGERS:
            curves, spans = [], []
            for rep, rows in reps.items():
                # position incl. the glove's part where it was stored, else the error
                pts = [(x_of(r), 100.0 - r[f"pos_{f}"] if r[f"pos_{f}"] is not None
                        else r[f"err_{f}"]) for r in rows]
                pts = [(x, y) for x, y in pts if y is not None]
                if len(pts) > 1:
                    x, y = np.array(pts).T
                    curves.append(np.interp(grid, x, y))
                    spans += [(rep, a, b) for a, b in assist_spans(rows, f, x_of)]
            if not curves:
                continue
            color = theme.FINGER_COLORS[f]
            mean_curve = np.mean(curves, axis=0)
            self.curve_plot.plot(grid, mean_curve, pen=pg.mkPen(color, width=2),
                                 name=f.capitalize())
            for rep, a, b in spans:
                # bold only where the finger really moved while the glove was driving it
                # (a stretch in which it stayed put would be a bold flat line: no glove
                # connected, or the glove could not move the finger)
                gain = span_gain(reps[rep], f, x_of, a, b)
                moved = gain is not None and gain > MOVED_MIN
                if moved:
                    xs = np.concatenate([[a], grid[(grid > a) & (grid < b)], [max(b, a + 0.5)]])
                    self.curve_plot.plot(xs, np.interp(xs, grid, mean_curve),
                                         pen=pg.mkPen(color, width=7, cap=Qt.RoundCap))
                when = "at time up" if a >= 99.5 else f"at {a:.0f} %"
                reached = reps[rep][-1][f"state_{f}"] == "done"
                kicks.setdefault((rep, when, moved, reached), []).append(f)
                self.curve_plot.addItem(pg.ScatterPlotItem(
                    x=[a], y=[float(np.interp(a, grid, mean_curve))], symbol="t1", size=18,
                    brush=color if moved else "w", pen=pg.mkPen(color if not moved else theme.TEXT,
                                                                width=2)))
        self.curve_plot.addLine(y=thr, pen=pg.mkPen(theme.TEXT, width=1, style=Qt.DashLine))
        if x_max > 100:
            self.curve_plot.addLine(x=100, pen=pg.mkPen(theme.MUTED, width=1, style=Qt.DotLine),
                                    label="time up", labelOpts={"position": 0.95,
                                                                "color": theme.MUTED})
        self.curve_plot.setXRange(0, x_max, padding=0.02)
        # one line per repetition and outcome, e.g.
        # "△ Rep 1: glove signalled for pinky at 85 %; index, ring at time up - not moved"
        per_rep: dict[tuple, list[str]] = {}
        for (rep, when, moved, reached), fingers in sorted(kicks.items()):
            per_rep.setdefault((rep, moved), []).append(f"{', '.join(fingers)} {when}")
        lines = []
        for (rep, moved), parts in sorted(per_rep.items()):
            if moved:
                lines.append(f"▲ Rep {rep}: glove took over {'; '.join(parts)} and moved "
                             f"the finger{'s' if len(parts) > 1 or ',' in parts[0] else ''}")
            else:
                lines.append(f"△ Rep {rep}: glove signalled for {'; '.join(parts)} - not moved"
                             + ("" if glove_connected(s["servo"]) else " (no glove connected)"))
        self.kick_info.setText("<br>".join(lines) if lines else
                               "The glove did not take over in this session.")

        # --- trend across sessions of the same movement
        # (only sessions in the same units: older sessions were recorded in mm)
        same = [x for x in reversed(self.ctx.db.list_sessions(self.ctx.patient_id))
                if x["movement_id"] == s["movement_id"] and x["reps_done"]
                and x["err_units"] == units]
        summaries = [self.ctx.db.session_summary(x["id"]) for x in same]
        xs = np.arange(1, len(same) + 1)
        for f in FINGERS:
            ys = [sm["mean"][f] if sm["mean"][f] is not None else np.nan for sm in summaries]
            if ys:
                self.trend_plot.plot(xs, ys, pen=pg.mkPen(theme.FINGER_COLORS[f], width=2),
                                     symbol="o", symbolSize=7,
                                     symbolBrush=theme.FINGER_COLORS[f], name=f.capitalize())
        self.trend_plot.getAxis("bottom").setTickSpacing(major=max(1, len(same) // 10 or 1), minor=1)
        self.trend_plot.setXRange(0.5, max(len(same), 1) + 0.5, padding=0)
        if sid in [x["id"] for x in same]:
            i = [x["id"] for x in same].index(sid) + 1
            self.trend_plot.addLine(x=i, pen=pg.mkPen(theme.MUTED, width=1, style=Qt.DotLine))

        # --- table
        summ = self.ctx.db.session_summary(sid)
        for i, f in enumerate(FINGERS):
            m = summ["mean"][f]
            vals = [f.capitalize(), fmt_err(m, hand, units),
                    f"{summ['pct_over'][f]:.0f}%", f"{summ['pct_assist'][f]:.0f}%"]
            for j, v in enumerate(vals):
                self.table.setItem(i, j, QTableWidgetItem(v))
        overall = fmt_err(summ["overall"], hand, units)
        affected = self.ctx.affected_hand()
        hands = self.ctx.db.rep_hands(sid)
        recorded = ", ".join(f"rep {r}: {h}{' ✓' if h == affected else ' ⚠'}"
                             for r, h in sorted(hands.items()))
        self.summary.setText(
            f"{hand_phrase('affected', affected).capitalize()}"
            + (f" (recorded - {recorded})" if recorded else "")
            + f" · speed {s['speed_pct']:.0f}% · threshold {fmt_err(thr, hand, units)} · "
            f"landmarks {s['landmark_preset']}"
            + (f" · stall time {s['stall_window_s']:.1f} s" if s["stall_window_s"] else "")
            + f" · {summ['n_frames']} tracked frames · overall mean error {overall}"
            + (f" · notes: {s['notes']}" if s["notes"] else ""))

    def _fill_videos(self, sid):
        while self.video_row.count():
            w = self.video_row.takeAt(0).widget()
            if w:
                w.deleteLater()
        rows = self.ctx.db.videos_for_session(sid) if sid is not None else []
        s = self.ctx.db.get_session(sid) if sid is not None else None
        if s is not None and s["reference_id"]:
            rows = list(self.ctx.db.videos_for_reference(s["reference_id"])) + list(rows)
        if not rows:
            self.video_row.addWidget(muted("No videos for this session."))
        for v in rows:
            label = (f"▶ Ref take {v['take_or_rep']}" if v["kind"] == "reference"
                     else f"▶ Rep {v['take_or_rep']}")
            if v["hand"]:
                label += f" ({v['hand']})"
            self.video_row.addWidget(button(label, slot=lambda _=False, p=v["path"], t=label:
                                            play_video(p, t[2:], self)))
        self.video_row.addStretch()

    def _delete_session(self):
        sid = self._sid()
        if sid is not None and delete_session_dialog(self, self.ctx, sid):
            self.on_enter()                       # reload the list; shows the newest session

    # ---- export --------------------------------------------------------------
    def _export_session(self):
        sid = self._sid()
        if sid is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export session", f"session_{sid}.csv", "CSV (*.csv)")
        if path:
            export.export_session(self.ctx.db, sid, path)
            QMessageBox.information(self, "Exported", f"Saved {path}")

    def _export_reference(self):
        sid = self._sid()
        s = self.ctx.db.get_session(sid) if sid else None
        if not s or not s["reference_id"]:
            QMessageBox.information(self, "No reference", "This session has no stored reference.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export reference",
                                              f"reference_{s['reference_id']}.csv", "CSV (*.csv)")
        if path:
            export.export_reference(self.ctx.db, s["reference_id"], path)
            QMessageBox.information(self, "Exported", f"Saved {path}")

    def _export_patient(self):
        folder = QFileDialog.getExistingDirectory(self, "Export all data to folder")
        if folder:
            files = export.export_patient(self.ctx.db, self.ctx.patient_id, folder)
            QMessageBox.information(self, "Exported", f"Wrote {len(files)} files to {folder}")
