"""
widgets/styled.py
Reusable styled PySide6 widgets matching the Render Flow dark theme.
Font sizes are driven by _FONT_SIZE which is set once at startup via init_theme().
"""

import os

import config
from PySide6.QtWidgets import QPushButton, QLineEdit, QLabel, QFrame, QHBoxLayout, QFileDialog
from PySide6.QtCore import Qt
from constants import BG, BG3, FG, FG2, ACCENT, BORDER

# Font sizes — updated by init_theme() at app startup
_FS_SM  = 9
_FS_MD  = 10
_FS_LG  = 12
_FS_XL  = 20


def browse_start_directory(cfg: dict, current_path: str = "", is_dir: bool = False) -> str:
    """Choose a valid starting directory for a file dialog."""
    remembered = cfg.get("last_browse_folder", "")
    if os.path.isdir(remembered):
        return remembered

    if current_path:
        current_directory = current_path if is_dir else os.path.dirname(current_path)
        if os.path.isdir(current_directory):
            return current_directory

    output_folder = cfg.get("output_folder", "")
    if os.path.isdir(output_folder):
        return output_folder
    return os.path.expanduser("~")


def remember_browse_directory(cfg: dict, path: str, is_dir: bool = False) -> None:
    """Persist the folder containing the selected file, or the selected folder."""
    folder = path if is_dir else os.path.dirname(path)
    if folder:
        cfg["last_browse_folder"] = folder
        config.save(cfg)


def init_theme(font_size_offset: int = 0):
    """Call once at startup with the user's font_size_offset from config."""
    global _FS_SM, _FS_MD, _FS_LG, _FS_XL
    # Treat the setting as a UI scale rather than adding every point directly.
    # A saved +4 should not turn normal 10pt form text into oversized 14pt text.
    scaled = round(font_size_offset * 0.5)
    _FS_SM  = 9  + scaled
    _FS_MD  = 10 + scaled
    _FS_LG  = 12 + scaled
    _FS_XL  = 20 + scaled


def make_button(text: str, color: str = ACCENT, fg: str = "#000000") -> QPushButton:
    btn = QPushButton(text)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setStyleSheet(f"""
        QPushButton {{
            background: {color};
            color: {fg};
            border: none;
            border-radius: 7px;
            padding: 9px 15px;
            font-family: "Segoe UI";
            font-size: {_FS_MD}pt;
            font-weight: 600;
        }}
        QPushButton:hover {{ background: {color}cc; }}
        QPushButton:disabled {{ background: #2a2a2a; color: #555; }}
    """)
    return btn


def make_entry(placeholder: str = "", width: int = 0) -> QLineEdit:
    e = QLineEdit()
    e.setPlaceholderText(placeholder)
    e.setStyleSheet(f"""
        QLineEdit {{
            background: {BG3};
            color: {FG};
            border: 1px solid {BORDER};
            border-radius: 7px;
            padding: 7px 10px;
            font-family: "Segoe UI";
            font-size: {_FS_MD}pt;
        }}
        QLineEdit:focus {{ border: 1px solid {ACCENT}; }}
    """)
    if width:
        e.setFixedWidth(width)
    return e


def make_label(text: str, color: str = FG2, bold: bool = False, size: int = 0) -> QLabel:
    lbl = QLabel(text)
    fs = size if size else _FS_SM
    weight = "bold" if bold else "normal"
    lbl.setStyleSheet(f"""
        QLabel {{
            color: {color};
            font-family: "Segoe UI";
            font-size: {fs}pt;
            font-weight: {weight};
            background: transparent;
        }}
    """)
    return lbl


def make_browse_row(
    label_text: str,
    line_edit: QLineEdit,
    is_dir: bool = False,
    save: bool = False,
    cfg: dict | None = None,
) -> QHBoxLayout:
    """Returns a layout row: label + entry + browse button."""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    lbl = make_label(label_text)
    lbl.setFixedWidth(120)
    row.addWidget(lbl)
    row.addWidget(line_edit, 1)

    btn = QPushButton("…")
    btn.setCursor(Qt.PointingHandCursor)
    btn.setFixedWidth(28)
    btn.setStyleSheet(f"""
        QPushButton {{
            background: {BG};
            color: {ACCENT};
            border: 1px solid {BORDER};
            font-family: Consolas;
            font-size: {_FS_MD}pt;
        }}
        QPushButton:hover {{ background: #1e1e1e; }}
    """)

    def browse():
        settings = cfg if cfg is not None else {}
        start_directory = browse_start_directory(settings, line_edit.text().strip(), is_dir)
        if is_dir:
            path = QFileDialog.getExistingDirectory(
                line_edit.window(), "Select folder", start_directory
            )
        elif save:
            path, _ = QFileDialog.getSaveFileName(
                line_edit.window(),
                "Save file",
                start_directory,
                "Video (*.mp4 *.mov *.mkv);;Audio (*.aac *.mp3 *.wav);;All (*.*)",
            )
        else:
            path, _ = QFileDialog.getOpenFileName(
                line_edit.window(),
                "Open file",
                start_directory,
                "Media (*.mp4 *.mov *.mkv *.webm *.avi *.mp3 *.aac *.wav *.flac);;All (*.*)",
            )
        if path:
            line_edit.setText(path.replace("/", "\\"))
            if cfg is not None:
                remember_browse_directory(cfg, path, is_dir)

    btn.clicked.connect(browse)
    row.addWidget(btn)
    return row
