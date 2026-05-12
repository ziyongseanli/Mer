#!/usr/bin/env python3
"""MP4 Merger with Fade Transitions — merges MP4 files with fade-to-black transitions."""

import sys
import os
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFileDialog, QProgressBar, QListWidget,
    QListWidgetItem, QMessageBox, QDoubleSpinBox, QGroupBox, QLineEdit,
    QAbstractItemView,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QSize
from PyQt6.QtGui import QFont, QColor


# ---------------------------------------------------------------------------
# FFmpeg helpers
# ---------------------------------------------------------------------------

def _run(cmd, timeout=3600):
    """Run a subprocess, suppressing the console window on Windows."""
    kwargs: dict = {"capture_output": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(cmd, **kwargs)


def find_ffmpeg():
    """Return (ffmpeg_path, ffprobe_path) or (None, None)."""
    # PyInstaller bundle: look for binaries next to the executable
    if getattr(sys, "frozen", False):
        base = Path(sys._MEIPASS)  # type: ignore[attr-defined]
        ff, fp = base / "ffmpeg.exe", base / "ffprobe.exe"
        if ff.exists() and fp.exists():
            return str(ff), str(fp)

    # System PATH
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    if ff and fp:
        return ff, fp

    # Common Windows install locations (fallback)
    for d in [
        r"C:\ffmpeg\bin",
        r"C:\Program Files\ffmpeg\bin",
        r"C:\Program Files (x86)\ffmpeg\bin",
        os.path.expanduser(r"~\ffmpeg\bin"),
    ]:
        ff_candidate = os.path.join(d, "ffmpeg.exe")
        fp_candidate = os.path.join(d, "ffprobe.exe")
        if os.path.isfile(ff_candidate) and os.path.isfile(fp_candidate):
            return ff_candidate, fp_candidate

    return None, None


def probe_video(ffprobe_bin: str, path: Path) -> dict | None:
    """Return metadata dict for an MP4 file, or None on error."""
    cmd = [
        ffprobe_bin, "-v", "quiet",
        "-print_format", "json",
        "-show_streams", "-show_format",
        str(path),
    ]
    try:
        r = _run(cmd, timeout=30)
        data = json.loads(r.stdout)
    except Exception:
        return None

    video = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "video"), None
    )
    audio = next(
        (s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None
    )
    if not video:
        return None

    duration = float(
        data.get("format", {}).get("duration", 0)
        or video.get("duration", 0)
        or 0
    )

    try:
        num, den = video.get("r_frame_rate", "30/1").split("/")
        fps = float(num) / float(den)
    except Exception:
        fps = 30.0
    fps = max(1.0, min(fps, 120.0))

    return {
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "duration": duration,
        "fps": fps,
        "has_audio": audio is not None,
    }


def fmt_dur(secs: float) -> str:
    if secs <= 0:
        return "--:--"
    m, s = divmod(int(secs), 60)
    return f"{m:02d}:{s:02d}"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

class VideoItem:
    def __init__(self, path: Path, info: dict | None = None):
        self.path = Path(path)
        self.info: dict = info or {}

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def dur_str(self) -> str:
        return fmt_dur(self.info.get("duration", 0))

    @property
    def res_str(self) -> str:
        w, h = self.info.get("width", 0), self.info.get("height", 0)
        return f"{w}×{h}" if w and h else "?"


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------

class MergeWorker(QThread):
    progress = pyqtSignal(int, str)   # (percent, message)
    finished = pyqtSignal(str)        # output path
    error    = pyqtSignal(str)        # error message

    def __init__(
        self,
        videos: list[VideoItem],
        output: str,
        fade_dur: float,
        ffmpeg_bin: str,
        ffprobe_bin: str,
    ):
        super().__init__()
        self.videos     = videos
        self.output     = output
        self.fade_dur   = fade_dur
        self.ffmpeg     = ffmpeg_bin
        self.ffprobe    = ffprobe_bin
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            self._do_merge()
        except Exception as exc:
            self.error.emit(str(exc))

    # --- internal helpers ---------------------------------------------------

    def _target_res(self) -> tuple[int, int, float]:
        """Return (width, height, fps) of the highest-resolution input."""
        tw, th, tfps = 1280, 720, 30.0
        best_area = 0
        for v in self.videos:
            w = v.info.get("width", 0)
            h = v.info.get("height", 0)
            fps = v.info.get("fps", 30.0)
            if w * h > best_area:
                best_area, tw, th = w * h, w, h
            if fps > tfps:
                tfps = fps
        # H.264 requires even dimensions
        tw = tw if tw % 2 == 0 else tw + 1
        th = th if th % 2 == 0 else th + 1
        return tw, th, tfps

    def _do_merge(self):
        tw, th, tfps = self._target_res()
        n = len(self.videos)
        tmp = tempfile.mkdtemp(prefix="mp4merge_")

        try:
            clips: list[str] = []

            for i, vid in enumerate(self.videos):
                if self._cancelled:
                    return
                pct = int(i / n * 85)
                self.progress.emit(pct, f"Processing clip {i + 1}/{n}: {vid.name}")

                out = os.path.join(tmp, f"clip_{i:04d}.mp4")
                ok = self._process_clip(
                    vid, tw, th, tfps,
                    fade_in=(i > 0),
                    fade_out=(i < n - 1),
                    output=out,
                )
                if not ok:
                    raise RuntimeError(
                        f"FFmpeg failed on clip {i + 1}: {vid.name}\n"
                        "Check that the file is a valid MP4 and FFmpeg is installed."
                    )
                clips.append(out)

            if self._cancelled:
                return

            self.progress.emit(88, "Concatenating clips…")

            # Write concat list (escape single-quotes in paths)
            list_file = os.path.join(tmp, "concat.txt")
            with open(list_file, "w", encoding="utf-8") as f:
                for c in clips:
                    escaped = c.replace("'", "'\\''")
                    f.write(f"file '{escaped}'\n")

            cmd = [
                self.ffmpeg, "-y",
                "-f", "concat", "-safe", "0", "-i", list_file,
                "-c", "copy",
                str(self.output),
            ]
            r = _run(cmd)
            if r.returncode != 0:
                stderr = r.stderr.decode(errors="replace")[-2000:]
                raise RuntimeError(f"Concat step failed:\n{stderr}")

            self.progress.emit(100, "Done!")
            self.finished.emit(str(self.output))

        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _process_clip(
        self,
        vid: VideoItem,
        tw: int, th: int, tfps: float,
        fade_in: bool, fade_out: bool,
        output: str,
    ) -> bool:
        dur       = vid.info.get("duration", 0)
        has_audio = vid.info.get("has_audio", False)

        # Shrink fade if clip is too short to fit both fades
        fd = self.fade_dur
        needed = (int(fade_in) + int(fade_out)) * fd
        if dur > 0 and needed >= dur - 0.05:
            slots = max(1, int(fade_in) + int(fade_out))
            fd = max(0.05, (dur - 0.05) / slots)

        # --- Video filter chain ---
        vf_parts = [
            f"scale={tw}:{th}:force_original_aspect_ratio=decrease",
            f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:color=black",
            "setsar=1",
            f"fps={tfps:.4f}",
        ]
        if fade_in:
            vf_parts.append(f"fade=t=in:st=0:d={fd:.4f}")
        if fade_out and dur > 0:
            out_start = max(0.0, dur - fd)
            vf_parts.append(f"fade=t=out:st={out_start:.4f}:d={fd:.4f}")
        vf_str = ",".join(vf_parts)

        # --- Audio filter chain (only for clips that have audio) ---
        if has_audio:
            af_parts: list[str] = []
            if fade_in:
                af_parts.append(f"afade=t=in:st=0:d={fd:.4f}")
            if fade_out and dur > 0:
                out_start = max(0.0, dur - fd)
                af_parts.append(f"afade=t=out:st={out_start:.4f}:d={fd:.4f}")
            af_str = ",".join(af_parts) if af_parts else "anull"

            cmd = [
                self.ffmpeg, "-y", "-i", str(vid.path),
                "-vf", vf_str,
                "-af", af_str,
                "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                "-movflags", "+faststart",
                output,
            ]
        else:
            # No audio track — add a silent AAC track so every clip is uniform
            cmd = [
                self.ffmpeg, "-y",
                "-i", str(vid.path),
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-vf", vf_str,
                "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                "-c:a", "aac", "-b:a", "32k", "-ar", "44100", "-ac", "2",
                "-map", "0:v:0", "-map", "1:a:0",
                "-shortest",
                "-movflags", "+faststart",
                output,
            ]

        r = _run(cmd)
        return r.returncode == 0


# ---------------------------------------------------------------------------
# UI widgets
# ---------------------------------------------------------------------------

class DropListWidget(QListWidget):
    """QListWidget that accepts external MP4 file drops."""
    files_dropped = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        # DropOnly: reordering is done with Up/Down buttons to keep item-widgets in sync
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSpacing(3)
        self.setStyleSheet("""
            QListWidget {
                border: 2px dashed #b0bec5;
                border-radius: 10px;
                background: #fafafa;
                outline: none;
            }
            QListWidget::item {
                border-radius: 6px;
            }
            QListWidget::item:selected {
                background: #e3f2fd;
                border: 1px solid #90caf9;
            }
        """)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(
            u.toLocalFile().lower().endswith(".mp4")
            for u in event.mimeData().urls()
        ):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        files = [
            u.toLocalFile()
            for u in event.mimeData().urls()
            if u.toLocalFile().lower().endswith(".mp4")
        ]
        if files:
            self.files_dropped.emit(files)
            event.acceptProposedAction()
        else:
            event.ignore()


class VideoItemWidget(QWidget):
    """Row widget displayed inside each list item."""
    remove_clicked = pyqtSignal()

    def __init__(self, video: VideoItem, idx: int):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(10)

        # Numbered badge
        badge = QLabel(str(idx))
        badge.setFixedSize(28, 28)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            "background:#1565c0;color:white;border-radius:14px;"
            "font-weight:bold;font-size:10px;"
        )
        layout.addWidget(badge)

        # File info column
        col = QVBoxLayout()
        col.setSpacing(1)

        name_lbl = QLabel(video.name)
        name_lbl.setFont(QFont("", 10))
        name_lbl.setToolTip(str(video.path))
        col.addWidget(name_lbl)

        audio_str = "Audio ✔" if video.info.get("has_audio") else "No audio"
        meta_lbl = QLabel(
            f"{video.dur_str}  •  {video.res_str}  •  {audio_str}"
        )
        meta_lbl.setStyleSheet("color:#888;font-size:8pt;")
        col.addWidget(meta_lbl)

        layout.addLayout(col, 1)

        # Remove button
        rm = QPushButton("✕")
        rm.setFixedSize(26, 26)
        rm.setToolTip("Remove from list")
        rm.setStyleSheet(
            "QPushButton{background:transparent;color:#bbb;"
            "border:1px solid #ddd;border-radius:13px;font-size:10px;}"
            "QPushButton:hover{background:#ef5350;color:white;border-color:#ef5350;}"
        )
        rm.clicked.connect(self.remove_clicked)
        layout.addWidget(rm)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self, ffmpeg: str, ffprobe: str):
        super().__init__()
        self.ffmpeg  = ffmpeg
        self.ffprobe = ffprobe
        self.videos: list[VideoItem]       = []
        self.worker: MergeWorker | None    = None
        self._build_ui()

    # --- UI construction ----------------------------------------------------

    def _build_ui(self):
        self.setWindowTitle("MP4 Merger with Fade Transitions")
        self.setMinimumSize(700, 600)
        self.resize(820, 700)

        root_w = QWidget()
        self.setCentralWidget(root_w)
        root = QVBoxLayout(root_w)
        root.setSpacing(10)
        root.setContentsMargins(18, 18, 18, 18)

        # Header
        title = QLabel("MP4 Merger")
        title.setFont(QFont("", 20, QFont.Weight.Bold))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(title)

        subtitle = QLabel(
            "Drag MP4 files into the list — they are merged in order "
            "with smooth fade-to-black transitions between each clip."
        )
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setStyleSheet("color:#777;font-size:9pt;")
        root.addWidget(subtitle)

        # Video list
        self.lst = DropListWidget()
        self.lst.setMinimumHeight(300)
        self.lst.files_dropped.connect(self.add_paths)
        root.addWidget(self.lst, 1)

        # List action buttons
        btn_row = QHBoxLayout()
        btn_row.addWidget(self._mk_btn("+ Add Files", "#1976d2", self.browse_add))
        btn_row.addStretch()
        btn_row.addWidget(self._mk_btn("↑ Move Up",   "#546e7a", self.move_up))
        btn_row.addWidget(self._mk_btn("↓ Move Down", "#546e7a", self.move_down))
        btn_row.addWidget(self._mk_btn("Clear All",   "#c62828", self.clear_all))
        root.addLayout(btn_row)

        # Settings panel
        sg = QGroupBox("Settings")
        sl = QHBoxLayout(sg)

        sl.addWidget(QLabel("Fade duration:"))
        self.fade_spin = QDoubleSpinBox()
        self.fade_spin.setRange(0.1, 0.74)   # max 0.74 s → total 1.48 s < 1.5 s limit
        self.fade_spin.setSingleStep(0.05)
        self.fade_spin.setValue(0.5)
        self.fade_spin.setSuffix(" s  per fade")
        self.fade_spin.setToolTip(
            "Duration of each individual fade (fade-out at clip end + "
            "fade-in at next clip start).\n"
            "Total visible transition = 2× this value.  Max allowed: 1.48 s."
        )
        sl.addWidget(self.fade_spin)

        sl.addStretch()

        sl.addWidget(QLabel("Output file:"))
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("Click Browse… or the Merge button to choose")
        self.out_edit.setMinimumWidth(250)
        sl.addWidget(self.out_edit, 1)

        browse_out = QPushButton("Browse…")
        browse_out.clicked.connect(self.browse_output)
        sl.addWidget(browse_out)

        root.addWidget(sg)

        # Progress bar
        self.prog = QProgressBar()
        self.prog.setVisible(False)
        root.addWidget(self.prog)

        self.status_lbl = QLabel("")
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_lbl.setStyleSheet("color:#555;font-size:9pt;")
        root.addWidget(self.status_lbl)

        # Merge button
        self.merge_btn = QPushButton("Merge Videos")
        self.merge_btn.setMinimumHeight(48)
        self.merge_btn.setFont(QFont("", 13, QFont.Weight.Bold))
        self.merge_btn.clicked.connect(self.start_merge)
        root.addWidget(self.merge_btn)

        self._set_merge_btn(cancel_mode=False)
        self._refresh()

    def _mk_btn(self, text: str, color: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setStyleSheet(
            f"QPushButton{{background:{color};color:white;border:none;"
            "border-radius:4px;padding:5px 14px;font-weight:bold;}}"
            f"QPushButton:hover{{background:{color}cc;}}"
        )
        btn.clicked.connect(slot)
        return btn

    def _set_merge_btn(self, cancel_mode: bool):
        color = "#c62828" if cancel_mode else "#2e7d32"
        self.merge_btn.setText("Cancel" if cancel_mode else "Merge Videos")
        self.merge_btn.setStyleSheet(
            f"QPushButton{{background:{color};color:white;border:none;"
            "border-radius:6px;font-weight:bold;}}"
            f"QPushButton:hover{{background:{color}cc;}}"
            "QPushButton:disabled{background:#ccc;color:#999;}"
        )

    def _refresh(self):
        """Rebuild the list widget from self.videos."""
        self.lst.clear()
        if not self.videos:
            placeholder = QListWidgetItem(
                "   Drop .mp4 files here  —  or  click  + Add Files"
            )
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            placeholder.setForeground(QColor("#b0bec5"))
            f = QFont("", 11)
            f.setItalic(True)
            placeholder.setFont(f)
            self.lst.addItem(placeholder)
            return

        for i, vid in enumerate(self.videos):
            item = QListWidgetItem()
            w = VideoItemWidget(vid, i + 1)
            w.remove_clicked.connect(lambda _v=vid: self.remove_video(_v))
            item.setSizeHint(QSize(0, 62))
            self.lst.addItem(item)
            self.lst.setItemWidget(item, w)

    # --- Slot handlers ------------------------------------------------------

    def add_paths(self, paths: list[str]):
        added = 0
        for p in paths:
            pp = Path(p)
            if pp.suffix.lower() != ".mp4" or not pp.exists():
                continue
            if any(v.path == pp for v in self.videos):
                continue
            info = probe_video(self.ffprobe, pp)
            self.videos.append(VideoItem(pp, info or {}))
            added += 1
        if added:
            self._refresh()

    def browse_add(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select MP4 Files", "", "MP4 Files (*.mp4);;All Files (*)"
        )
        if paths:
            self.add_paths(paths)

    def remove_video(self, vid: VideoItem):
        self.videos = [v for v in self.videos if v is not vid]
        self._refresh()

    def move_up(self):
        row = self.lst.currentRow()
        if 0 < row < len(self.videos):
            self.videos[row], self.videos[row - 1] = (
                self.videos[row - 1], self.videos[row]
            )
            self._refresh()
            self.lst.setCurrentRow(row - 1)

    def move_down(self):
        row = self.lst.currentRow()
        if 0 <= row < len(self.videos) - 1:
            self.videos[row], self.videos[row + 1] = (
                self.videos[row + 1], self.videos[row]
            )
            self._refresh()
            self.lst.setCurrentRow(row + 1)

    def clear_all(self):
        if not self.videos:
            return
        reply = QMessageBox.question(
            self, "Clear All", "Remove all videos from the list?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.videos.clear()
            self._refresh()

    def browse_output(self):
        default = str(
            self.videos[0].path.parent / "merged_output.mp4"
            if self.videos
            else Path.home() / "merged_output.mp4"
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Merged Video As…", default, "MP4 Files (*.mp4)"
        )
        if path:
            if not path.lower().endswith(".mp4"):
                path += ".mp4"
            self.out_edit.setText(path)

    def start_merge(self):
        # Cancel a running job
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self._set_merge_btn(cancel_mode=False)
            self.prog.setVisible(False)
            self.status_lbl.setText("Cancelled.")
            return

        if not self.videos:
            QMessageBox.warning(self, "No Videos", "Add at least one MP4 file first.")
            return

        # Resolve output path
        output = self.out_edit.text().strip()
        if not output:
            self.browse_output()
            output = self.out_edit.text().strip()
            if not output:
                return

        # Start worker
        self.prog.setValue(0)
        self.prog.setVisible(True)
        self.status_lbl.setText("Starting…")
        self._set_merge_btn(cancel_mode=True)

        self.worker = MergeWorker(
            list(self.videos),
            output,
            self.fade_spin.value(),
            self.ffmpeg,
            self.ffprobe,
        )
        self.worker.progress.connect(self.on_progress)
        self.worker.finished.connect(self.on_finished)
        self.worker.error.connect(self.on_error)
        self.worker.start()

    def on_progress(self, pct: int, msg: str):
        self.prog.setValue(pct)
        self.status_lbl.setText(msg)

    def on_finished(self, path: str):
        self.prog.setValue(100)
        self._set_merge_btn(cancel_mode=False)
        self.status_lbl.setText(f"Saved: {path}")
        QMessageBox.information(
            self,
            "Merge Complete!",
            f"All videos merged successfully!\n\nOutput file:\n{path}",
        )

    def on_error(self, msg: str):
        self.prog.setVisible(False)
        self._set_merge_btn(cancel_mode=False)
        self.status_lbl.setText("Error — merge failed.")
        QMessageBox.critical(self, "Merge Failed", f"An error occurred:\n\n{msg}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("MP4 Merger")

    ffmpeg, ffprobe = find_ffmpeg()
    if not ffmpeg:
        QMessageBox.critical(
            None,
            "FFmpeg Not Found",
            "FFmpeg is required but was not found on this system.\n\n"
            "Installation instructions:\n\n"
            "  Windows:\n"
            "    1. Download from https://www.gyan.dev/ffmpeg/builds/\n"
            "       (grab ffmpeg-release-essentials.zip)\n"
            "    2. Extract to C:\\ffmpeg\\\n"
            "    3. Add C:\\ffmpeg\\bin to your system PATH\n"
            "    4. Restart this application\n\n"
            "  macOS:  brew install ffmpeg\n"
            "  Linux:  sudo apt install ffmpeg",
        )
        sys.exit(1)

    win = MainWindow(ffmpeg, ffprobe)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
