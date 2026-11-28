"""Temas claro/escuro: paleta Qt + folha de estilo do app.

Aplicar um tema redefine a QPalette (widgets nativos e menus) e a QSS
(cartões, botões, campos e barras). Tudo em um lugar só, para a interface
ficar consistente nas duas abas.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from string import Template

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Cores:
    fundo: str
    superficie: str
    borda: str
    borda_suave: str
    texto: str
    fraco: str
    destaque: str
    destaque_hover: str
    destaque_suave: str
    campo: str
    hover: str
    trilho: str


CLARO = Cores(
    fundo="#F3F5F7",
    superficie="#FFFFFF",
    borda="#DCE1E6",
    borda_suave="#E8ECF0",
    texto="#1B1F24",
    fraco="#6B7280",
    destaque="#2563EB",
    destaque_hover="#1D4ED8",
    destaque_suave="#E8F0FE",
    campo="#FFFFFF",
    hover="#F1F3F6",
    trilho="#E6E9EE",
)

ESCURO = Cores(
    fundo="#17191E",
    superficie="#1B1E24",
    borda="#2B3038",
    borda_suave="#23272E",
    texto="#E6E9EF",
    fraco="#98A1AE",
    destaque="#3B82F6",
    destaque_hover="#2F6FE0",
    destaque_suave="#1E2C44",
    campo="#1B1E24",
    hover="#23272E",
    trilho="#262B33",
)


_QSS = Template(
    """
QWidget {
    color: $texto;
    font-size: 9.5pt;
}
QMainWindow, QDialog {
    background: $fundo;
}

QTabWidget::pane {
    border: 0;
    background: $fundo;
}
QTabBar::tab {
    background: transparent;
    color: $fraco;
    padding: 9px 18px 8px 18px;
    margin-right: 2px;
    border: 0;
    border-bottom: 2px solid transparent;
    font-weight: 600;
}
QTabBar::tab:selected {
    color: $texto;
    border-bottom: 2px solid $destaque;
}
QTabBar::tab:hover:!selected {
    color: $texto;
}

QGroupBox {
    background: $superficie;
    border: 1px solid $borda;
    border-radius: 8px;
    margin-top: 14px;
    padding: 14px 14px 12px 14px;
    font-weight: 400;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 6px;
    color: $fraco;
    font-weight: 600;
    background: $superficie;
}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: $campo;
    border: 1px solid $borda;
    border-radius: 6px;
    padding: 6px 9px;
    min-height: 20px;
    selection-background-color: $destaque;
    selection-color: #FFFFFF;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: $destaque;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled {
    color: $fraco;
    background: $hover;
}
QComboBox QAbstractItemView {
    background: $superficie;
    border: 1px solid $borda;
    border-radius: 6px;
    padding: 4px;
    outline: 0;
    selection-background-color: $destaque_suave;
    selection-color: $texto;
}
QComboBox {
    padding-right: 26px;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 22px;
    border: 0;
}
QComboBox::down-arrow {
    image: url($chevron);
    width: 16px;
    height: 12px;
}

QSpinBox, QDoubleSpinBox {
    padding-right: 22px;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 20px;
    border: 0;
    border-left: 1px solid $borda_suave;
    border-top-right-radius: 5px;
    background: transparent;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: padding;
    subcontrol-position: bottom right;
    width: 20px;
    border: 0;
    border-left: 1px solid $borda_suave;
    border-bottom-right-radius: 5px;
    background: transparent;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: $hover;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image: url($chevron_up);
    width: 10px;
    height: 8px;
}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: url($chevron);
    width: 10px;
    height: 8px;
}

QPushButton {
    background: transparent;
    border: 1px solid $borda;
    border-radius: 6px;
    padding: 6px 12px;
    color: $texto;
}
QPushButton:hover {
    background: $hover;
}
QPushButton:pressed {
    background: $borda;
}
QPushButton:disabled {
    color: $fraco;
    border-color: $borda_suave;
}
QPushButton#primary {
    background: $destaque;
    border-color: $destaque;
    color: #FFFFFF;
    font-weight: 600;
    padding: 9px 14px;
}
QPushButton#primary:hover {
    background: $destaque_hover;
    border-color: $destaque_hover;
}
QPushButton#primary:disabled {
    background: $trilho;
    border-color: $trilho;
    color: $fraco;
}
QPushButton#ghost {
    border: 0;
    color: $destaque;
    font-weight: 600;
    padding: 6px 8px;
}
QPushButton#ghost:hover {
    background: $destaque_suave;
}
QPushButton#ghost:disabled {
    color: $fraco;
    background: transparent;
}

QCheckBox {
    spacing: 8px;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid $borda;
    border-radius: 4px;
    background: $campo;
}
QCheckBox::indicator:hover {
    border-color: $fraco;
}
QCheckBox::indicator:checked {
    background: $destaque;
    border-color: $destaque;
    image: url($check);
}

QProgressBar {
    background: $trilho;
    border: 0;
    border-radius: 4px;
    min-height: 8px;
    max-height: 8px;
}
QProgressBar::chunk {
    background: $destaque;
    border-radius: 4px;
}

QListWidget, QListView {
    background: $campo;
    border: 1px solid $borda;
    border-radius: 6px;
    padding: 4px;
    outline: 0;
}
QListWidget::item {
    padding: 6px 8px;
    border-radius: 4px;
}
QListWidget::item:hover {
    background: $hover;
}
QListWidget::item:selected {
    background: $destaque_suave;
    color: $texto;
}

QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: $borda;
    border-radius: 3px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: $fraco;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: $borda;
    border-radius: 3px;
    min-width: 24px;
}
QScrollBar::handle:horizontal:hover {
    background: $fraco;
}
QScrollBar::add-line, QScrollBar::sub-line {
    width: 0;
    height: 0;
}
QScrollBar::add-page, QScrollBar::sub-page {
    background: transparent;
}

QLabel#muted {
    color: $fraco;
}
QLabel#hint {
    color: $fraco;
    font-size: 9pt;
}
QLabel#preview {
    color: $texto;
    font-weight: 600;
}
QLabel#status {
    color: $texto;
}
QLabel#thumb {
    border: 1px solid $borda;
    border-radius: 6px;
    background: $campo;
}

QStatusBar {
    background: $fundo;
    color: $fraco;
    border-top: 1px solid $borda_suave;
}
QStatusBar::item {
    border: 0;
}
QMenuBar {
    background: $fundo;
    color: $texto;
}
QMenuBar::item {
    background: transparent;
    padding: 5px 10px;
}
QMenuBar::item:selected {
    background: $hover;
    border-radius: 4px;
}
QMenu {
    background: $superficie;
    border: 1px solid $borda;
    padding: 6px;
}
QMenu::item {
    padding: 6px 24px 6px 14px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: $destaque_suave;
    color: $texto;
}
QMenu::separator {
    height: 1px;
    background: $borda;
    margin: 5px 8px;
}
QToolTip {
    background: $superficie;
    color: $texto;
    border: 1px solid $borda;
    padding: 5px 7px;
}
"""
)


def _aplicar(app: QApplication, c: Cores) -> None:
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c.fundo))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c.texto))
    pal.setColor(QPalette.ColorRole.Base, QColor(c.campo))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(c.hover))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(c.superficie))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(c.texto))
    pal.setColor(QPalette.ColorRole.Text, QColor(c.texto))
    pal.setColor(QPalette.ColorRole.Button, QColor(c.superficie))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c.texto))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#E5484D"))
    pal.setColor(QPalette.ColorRole.Link, QColor(c.destaque))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(c.destaque))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c.fraco))
    app.setPalette(pal)
    assets = Path(__file__).resolve().parent.parent / "assets"
    app.setStyleSheet(_QSS.substitute(
        {**c.__dict__,
         "check": (assets / "check.png").as_posix(),
         "chevron": (assets / "chevron.png").as_posix(),
         "chevron_up": (assets / "chevron_up.png").as_posix()}))


def tema_escuro(app: QApplication) -> None:
    """Paleta escura, com contraste suave (sem preto puro)."""
    _aplicar(app, ESCURO)


def tema_claro(app: QApplication) -> None:
    """Paleta clara neutra, com um único azul de destaque."""
    _aplicar(app, CLARO)


def aplicar_tema(app: QApplication, tema: str) -> None:
    """Aplica o tema salvo ('escuro', 'claro' ou 'auto')."""
    if tema == "escuro":
        tema_escuro(app)
    elif tema == "claro":
        tema_claro(app)
    else:  # auto: segue o sistema
        from PySide6.QtGui import QGuiApplication
        escuro = QGuiApplication.styleHints().colorScheme() == 2  # Qt::Dark
        if escuro:
            tema_escuro(app)
        else:
            tema_claro(app)
