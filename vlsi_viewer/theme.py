"""Visual theme: "cleanroom silicon" refined light palette + application."""
from PyQt5.QtGui import QColor, QPalette

# Palette tokens
BG = "#F4F6F8"          # window background (cool off-white)
SURFACE = "#FFFFFF"     # tree / table surface
SURFACE_ALT = "#EDF1F4"  # subtle alternate row
SURFACE_HOVER = "#F1F5F7"  # control hover fill
SURFACE_PRESSED = "#E3ECEF"  # control pressed fill
SELECTION = "#D9EBEE"   # selection tint (light teal)
ACCENT_SOFT = "#E4F3F4"  # checked / active control fill
HAIRLINE = "#D9E0E6"    # rules / borders
BORDER_STRONG = "#C4D0DA"  # hover border
TEXT = "#1B2431"        # primary text (blue-slate ink)
TEXT_MUTED = "#64748B"  # secondary text (cool slate)
DISABLED_TEXT = "#98A4B2"
ACCENT = "#0E7C86"      # deep silicon teal
ACCENT_DARK = "#0A626A"
DANGER = "#B42318"
DANGER_SOFT = "#FDECEA"
DANGER_BORDER = "#E8BDB8"
MACRO = "#A8732B"       # amber (macro columns only)
TOOL_GROUP_BG = "#F7F9FB"

# Shared control metrics
CONTROL_H = 30
CONTROL_RADIUS = 6
CONTROL_PAD_X = 10

BAR_ALPHA = 0x3C        # data-bar fill opacity


def _qc(hex_str, alpha=255):
    c = QColor(hex_str)
    c.setAlpha(alpha)
    return c


# Precomputed QColor objects.
BG_C = _qc(BG)
SURFACE_C = _qc(SURFACE)
SURFACE_ALT_C = _qc(SURFACE_ALT)
SELECTION_C = _qc(SELECTION)
TEXT_C = _qc(TEXT)
BAR_COLOR = _qc(ACCENT, BAR_ALPHA)
MACRO_BAR_COLOR = _qc(MACRO, BAR_ALPHA)

QUALITY_ALPHA = 0x90


def quality_color(goodness):
    """Red (bad) -> yellow -> green (good) color for a 'quality' bar.

    ``goodness`` is 0..1 (0 = worst/red, 1 = best/green).
    """
    g = max(0.0, min(1.0, float(goodness)))
    c = QColor.fromHsv(int(g * 120), 255, 235)
    c.setAlpha(QUALITY_ALPHA)
    return c


def set_variant(widget, variant):
    """Set a QSS ``variant`` property (primary / danger / quiet) and repolish."""
    widget.setProperty("variant", variant)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def set_role(widget, role):
    """Set a semantic QSS ``role`` property (section / status / error)."""
    widget.setProperty("role", role)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def _stylesheet():
    return f"""
    QMainWindow, QDialog {{ background: {BG}; }}
    QToolBar#main_toolbar, QToolBar#metal_range_toolbar {{
        background: {SURFACE};
        border: none;
        border-bottom: 1px solid {HAIRLINE};
        spacing: 6px;
        padding: 6px 8px;
    }}
    QToolBar::separator {{
        background: {HAIRLINE};
        width: 1px;
        margin: 5px 3px;
    }}
    QFrame#toolGroup {{
        background: {TOOL_GROUP_BG};
        border: 1px solid {HAIRLINE};
        border-radius: 8px;
    }}
    QFrame#mapHeader {{
        background: {SURFACE};
        border: none;
        border-bottom: 1px solid {HAIRLINE};
    }}
    QToolBar#main_toolbar QLabel, QToolBar#metal_range_toolbar QLabel,
    QFrame#mapHeader QLabel {{
        color: {TEXT_MUTED};
        padding: 0 1px;
    }}
    QToolButton {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: {CONTROL_RADIUS}px;
        padding: 4px 7px;
        min-height: 20px;
        color: {TEXT};
    }}
    QToolButton:hover {{
        background: {SURFACE_HOVER};
        border-color: {BORDER_STRONG};
    }}
    QToolButton:pressed {{ background: {SURFACE_PRESSED}; }}
    QToolButton:checked {{
        background: {ACCENT_SOFT};
        border-color: {ACCENT};
        color: {ACCENT_DARK};
    }}
    QToolButton:disabled {{
        color: {DISABLED_TEXT};
        background: transparent;
        border-color: transparent;
    }}
    QPushButton {{
        background: {SURFACE};
        border: 1px solid {HAIRLINE};
        border-radius: {CONTROL_RADIUS}px;
        padding: 4px 10px;
        min-height: 20px;
        color: {TEXT};
    }}
    QPushButton:hover {{
        background: {SURFACE_HOVER};
        border-color: {BORDER_STRONG};
    }}
    QPushButton:pressed {{ background: {SURFACE_PRESSED}; }}
    QPushButton:disabled {{
        color: {DISABLED_TEXT};
        background: {TOOL_GROUP_BG};
        border-color: {HAIRLINE};
    }}
    QPushButton[variant="primary"] {{
        background: {ACCENT};
        border-color: {ACCENT};
        color: #FFFFFF;
        font-weight: 600;
    }}
    QPushButton[variant="primary"]:hover {{
        background: {ACCENT_DARK};
        border-color: {ACCENT_DARK};
    }}
    QPushButton[variant="primary"]:pressed {{
        background: {ACCENT_DARK};
        border-color: {ACCENT_DARK};
    }}
    QPushButton[variant="danger"] {{
        color: {DANGER};
        border-color: {DANGER_BORDER};
        background: {SURFACE};
    }}
    QPushButton[variant="danger"]:hover {{
        background: {DANGER_SOFT};
        border-color: {DANGER};
    }}
    QPushButton[variant="quiet"] {{
        background: transparent;
        border-color: transparent;
    }}
    QPushButton[variant="quiet"]:hover {{
        background: {SURFACE_HOVER};
        border-color: {BORDER_STRONG};
    }}
    QTreeWidget, QTableWidget, QListWidget {{
        background: {SURFACE};
        alternate-background-color: {SURFACE_ALT};
        border: 1px solid {HAIRLINE};
        selection-background-color: {SELECTION};
        selection-color: {TEXT};
    }}
    QListWidget {{ border-radius: 6px; padding: 2px; }}
    QListWidget::item {{ padding: 5px 7px; border-radius: 4px; }}
    QListWidget::item:selected {{ background: {SELECTION}; color: {TEXT}; }}
    QHeaderView::section {{
        background: {BG};
        color: {TEXT_MUTED};
        padding: 6px 8px;
        border: none;
        border-bottom: 2px solid {HAIRLINE};
        border-right: 1px solid {HAIRLINE};
        font-weight: 600;
    }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background: {SURFACE};
        border: 1px solid {HAIRLINE};
        border-radius: {CONTROL_RADIUS}px;
        padding: 4px 8px;
        min-height: 20px;
        color: {TEXT};
        selection-background-color: {SELECTION};
        selection-color: {TEXT};
    }}
    QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
        border-color: {BORDER_STRONG};
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {ACCENT};
    }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
    QDoubleSpinBox:disabled {{
        color: {DISABLED_TEXT};
        background: {TOOL_GROUP_BG};
        border-color: {HAIRLINE};
    }}
    QGroupBox {{
        background: {SURFACE};
        border: 1px solid {HAIRLINE};
        border-radius: 8px;
        margin-top: 10px;
        padding: 8px 8px 6px 8px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
        color: {TEXT_MUTED};
        font-weight: 600;
    }}
    QLabel[role="section"] {{
        color: {TEXT_MUTED};
        font-weight: 600;
        padding-top: 2px;
    }}
    QLabel[role="status"] {{ color: {TEXT_MUTED}; }}
    QLabel[role="error"] {{ color: {DANGER}; }}
    QTabBar::tab {{
        background: transparent;
        color: {TEXT_MUTED};
        padding: 6px 14px;
        border-bottom: 2px solid transparent;
    }}
    QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
    QStatusBar {{
        background: {SURFACE};
        border-top: 1px solid {HAIRLINE};
        color: {TEXT_MUTED};
    }}
    QCheckBox {{ color: {TEXT}; spacing: 6px; }}
    QCheckBox:disabled {{ color: {DISABLED_TEXT}; }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollArea#panelBox {{
        background: {SURFACE};
        border: 1px solid {HAIRLINE};
        border-radius: 6px;
    }}
    QScrollArea#panelBox QWidget#panelHost {{ background: {SURFACE}; }}
    """


def apply_theme(app):
    """Apply the palette + stylesheet to the application."""
    palette = QPalette()
    palette.setColor(QPalette.Window, BG_C)
    palette.setColor(QPalette.Base, SURFACE_C)
    palette.setColor(QPalette.AlternateBase, SURFACE_ALT_C)
    palette.setColor(QPalette.Text, TEXT_C)
    palette.setColor(QPalette.WindowText, TEXT_C)
    palette.setColor(QPalette.Button, SURFACE_C)
    palette.setColor(QPalette.ButtonText, TEXT_C)
    palette.setColor(QPalette.Highlight, SELECTION_C)
    palette.setColor(QPalette.HighlightedText, TEXT_C)
    palette.setColor(QPalette.ToolTipBase, SURFACE_C)
    palette.setColor(QPalette.ToolTipText, TEXT_C)
    app.setPalette(palette)
    app.setStyleSheet(_stylesheet())
