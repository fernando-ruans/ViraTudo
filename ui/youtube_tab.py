"""Aba YouTube: um link (download simples) ou vários (fila).

O fluxo padrão é o download de um link, como antes: cole a URL, veja a
prévia e clique em "Baixar e converter". A fila é opt-in: ela aparece
quando há mais de um link — ao colar vários de uma vez a lista entra
sozinha, e o botão "Adicionar à fila" permite montar a lista aos poucos.
Na fila os downloads rodam em sequência, cada um com status próprio.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from converter import (
    VIDEO_QUALITIES, YouTubeJob, extrair_urls, is_audio_only_quality,
    is_youtube_url, run_download,
)
from converter.download_queue import DownloadQueue
from converter.presets import OUTPUT_FORMATS
from ui import settings

# Formatos que fazem sentido no YouTube, separados por categoria.
# A qualidade e o formato são sincronizados: "Somente áudio" só permite
# formatos de áudio, e formatos de vídeo só com qualidade de vídeo.
YT_VIDEO_FORMATS = ["mp4", "mkv", "webm", "gif"]
YT_AUDIO_FORMATS = ["mp3", "m4a", "flac", "wav", "ogg", "opus"]
YT_FORMATS = YT_VIDEO_FORMATS + YT_AUDIO_FORMATS
# Rótulos traduzidos: m4a tem label próprio em OUTPUT_FORMATS
_AUDIO_LABELS = {
    "mp3": "MP3 (192 kbps)",
    "m4a": "M4A (AAC) — iTunes/iPhone",
    "flac": "FLAC (sem perdas)",
    "wav": "WAV (PCM 16-bit)",
    "ogg": "OGG (Vorbis)",
    "opus": "Opus (melhor p/ fala/música)",
}

# Marcador e cor de cada estado da fila (monocromático, sem emoji)
_STATUS = {
    "pending": ("•", "#8A94A0"),
    "running": ("↓", "#3B82F6"),
    "done": ("✓", "#2E9E5B"),
    "error": ("✕", "#D64545"),
    "cancelled": ("■", "#8A94A0"),
}


def _format_label(key: str) -> str:
    fmt = OUTPUT_FORMATS.get(key)
    if fmt:
        return fmt["label"]
    return _AUDIO_LABELS.get(key, key)


def _format_duration(segundos: float) -> str:
    """Formata duração em 'M:SS' ou 'H:MM:SS'."""
    s = int(segundos)
    h, resto = divmod(s, 3600)
    m, s = divmod(resto, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _pasta_padrao() -> str:
    return str(Path.home() / "Downloads" / "YouTube")


class QueueListWidget(QListWidget):
    """Lista da fila; aceita links arrastados do navegador."""

    urls_dropped = Signal(str)  # texto bruto arrastado

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setSelectionMode(
            QListWidget.SelectionMode.ExtendedSelection)

    @staticmethod
    def _texto(event) -> str:
        mime = event.mimeData()
        partes: list[str] = []
        if mime.hasText():
            partes.append(mime.text())
        if mime.hasUrls():
            partes.extend(u.toString() for u in mime.urls())
        return "\n".join(p for p in partes if p)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasText() or event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasText() or event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        texto = self._texto(event)
        if texto:
            self.urls_dropped.emit(texto)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class YouTubeTab(QWidget):
    """Aba 'YouTube': download único ou fila de links."""

    _thumb_ready = Signal(str)  # URL da thumbnail para carregar
    _preview_ready = Signal(object, str)  # info (ou None), url_consultada
    _tracks_ready = Signal(list)  # faixas da playlist carregadas
    _tracks_error = Signal(str)  # mensagem de erro ao listar faixas
    _item_started = Signal(object)  # YouTubeJob que começou
    _item_progress = Signal(object, float, str, str, str)  # pct/speed/eta/status
    _item_finished = Signal(object)  # YouTubeJob finalizado
    _queue_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs_queue: list[YouTubeJob] = []
        self.job: YouTubeJob | None = None
        self._running = False
        self._closing = False
        self._queue: DownloadQueue | None = None
        self._run_jobs: list[YouTubeJob] = []
        self._run_index = 0
        self._run_total = 0
        self._ok = 0
        self._erros: list[tuple[str, str]] = []
        self._modo = "unico"  # "unico" | "fila" (durante a execução)
        self._faixas_selecionadas: list[int] | None = None
        self._faixas_por_url: dict[str, list[int]] = {}
        self._tracks_url: str | None = None
        self._preview_info: dict | None = None
        self._preview_url: str | None = None
        self._preview_cache: dict[str, dict] = {}
        self._thumb_cache: dict[str, QPixmap] = {}
        self._thumb_url: str | None = None
        self._thumb_reply = None  # QNetworkReply pendente (só ele é exibido)

        self._build_ui()
        self._item_started.connect(self._on_item_started)
        self._item_progress.connect(self._on_item_progress)
        self._item_finished.connect(self._on_item_finished)
        self._queue_finished.connect(self._on_queue_finished)
        self._thumb_ready.connect(self._load_thumb)
        self._preview_ready.connect(self._on_preview_ready)
        self._tracks_ready.connect(self._on_tracks_ready)
        self._tracks_error.connect(self._on_tracks_error)

        # Rede para baixar a thumbnail (assíncrono, não bloqueia a UI)
        self._net = QNetworkAccessManager(self)
        self._net.finished.connect(self._on_thumb_downloaded)
        # Prévia automática com debounce (600ms após parar de digitar)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(600)
        self._preview_timer.timeout.connect(self._fetch_preview)
        self.edit_url.textChanged.connect(self._on_texto_alterado)
        self.chk_playlist.toggled.connect(self._on_playlist_toggled)
        self.chk_direto.toggled.connect(self._on_direto_toggled)
        self.list_queue.itemSelectionChanged.connect(self._refresh_state)
        self.list_queue.itemSelectionChanged.connect(
            self._on_queue_selection_changed)
        # Sincroniza qualidade <-> formato (evita combinações impossíveis)
        self.combo_quality.currentIndexChanged.connect(
            self._sync_quality_format)
        self.combo_format.currentIndexChanged.connect(
            self._sync_quality_format)
        # Corrige estado herdado do QSettings (ex.: "Somente áudio" salvo
        # com formato mp4) — o signal não dispara se o índice já é o mesmo.
        self._sync_quality_format()
        self._refresh_state()

    # ------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        # ---- Link ou fila ----
        self.gb_links = QGroupBox("1. Link do YouTube")
        v = QVBoxLayout(self.gb_links)
        v.setSpacing(10)

        row_link = QHBoxLayout()
        row_link.setSpacing(8)
        self.edit_url = QLineEdit()
        self.edit_url.setPlaceholderText(
            "Cole o link do vídeo, short ou playlist...")
        self.edit_url.setClearButtonEnabled(True)
        self.edit_url.returnPressed.connect(self._start)
        row_link.addWidget(self.edit_url, 1)
        self.btn_add_url = QPushButton("Adicionar à fila")
        self.btn_add_url.setToolTip(
            "Adiciona o link digitado à fila, para baixar vários de uma vez.")
        self.btn_add_url.clicked.connect(self._on_add_clicked)
        row_link.addWidget(self.btn_add_url)
        v.addLayout(row_link)

        # Prévia automática (título, duração) — só no modo de link único
        self.preview_box = QWidget()
        row_preview = QHBoxLayout(self.preview_box)
        row_preview.setContentsMargins(0, 0, 0, 0)
        row_preview.setSpacing(12)
        self.label_thumb = QLabel()
        self.label_thumb.setObjectName("thumb")
        self.label_thumb.setFixedSize(128, 72)
        self.label_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label_thumb.setVisible(False)
        row_preview.addWidget(self.label_thumb, 0,
                              Qt.AlignmentFlag.AlignTop)
        self.label_preview = QLabel("")
        self.label_preview.setObjectName("preview")
        self.label_preview.setWordWrap(True)
        row_preview.addWidget(self.label_preview, 1,
                              Qt.AlignmentFlag.AlignVCenter)
        v.addWidget(self.preview_box)

        self.list_queue = QueueListWidget()
        self.list_queue.setMinimumHeight(96)
        self.list_queue.setMaximumHeight(260)
        self.list_queue.setToolTip(
            "A fila é processada de cima para baixo, um download por vez.\n"
            "Arraste links do navegador para cá para adicionar.")
        self.list_queue.urls_dropped.connect(self._on_urls_dropped)
        v.addWidget(self.list_queue, 1)

        self.fila_ferramentas = QWidget()
        row_q = QHBoxLayout(self.fila_ferramentas)
        row_q.setContentsMargins(0, 0, 0, 0)
        row_q.setSpacing(4)
        self.btn_remove = QPushButton("Remover")
        self.btn_remove.setObjectName("ghost")
        self.btn_remove.clicked.connect(self._remove_selected)
        row_q.addWidget(self.btn_remove)
        self.btn_clear_queue = QPushButton("Limpar fila")
        self.btn_clear_queue.setObjectName("ghost")
        self.btn_clear_queue.clicked.connect(self._clear_queue)
        row_q.addWidget(self.btn_clear_queue)
        row_q.addStretch(1)
        v.addWidget(self.fila_ferramentas)

        row_playlist = QHBoxLayout()
        self.chk_playlist = QCheckBox(
            "É uma playlist (baixar todos os vídeos)")
        row_playlist.addWidget(self.chk_playlist)
        self.btn_tracks = QPushButton("Selecionar faixas...")
        self.btn_tracks.setEnabled(False)
        self.btn_tracks.clicked.connect(self._select_tracks)
        row_playlist.addWidget(self.btn_tracks)
        row_playlist.addStretch(1)
        v.addLayout(row_playlist)
        layout.addWidget(self.gb_links)

        # ---- Opções ----
        gb_opts = QGroupBox("2. Opções de download")
        grid = QHBoxLayout(gb_opts)
        grid.setSpacing(14)

        col1 = QVBoxLayout()
        col1.setSpacing(6)
        col1.addWidget(QLabel("Qualidade"))
        self.combo_quality = QComboBox()
        for label in VIDEO_QUALITIES:
            self.combo_quality.addItem(label, VIDEO_QUALITIES[label])
        q_idx = self.combo_quality.findData(settings.get_yt_quality())
        if q_idx >= 0:
            self.combo_quality.setCurrentIndex(q_idx)
        col1.addWidget(self.combo_quality)

        col2 = QVBoxLayout()
        col2.setSpacing(6)
        col2.addWidget(QLabel("Formato de saída"))
        self.combo_format = QComboBox()
        for key in YT_FORMATS:
            self.combo_format.addItem(_format_label(key), key)
        f_idx = self.combo_format.findData(settings.get_yt_format())
        if f_idx < 0:
            f_idx = self.combo_format.findData("mp4")
        self.combo_format.setCurrentIndex(max(f_idx, 0))
        col2.addWidget(self.combo_format)

        col3 = QVBoxLayout()
        col3.setSpacing(6)
        col3.addWidget(QLabel("Salvar em"))
        row_dst = QHBoxLayout()
        row_dst.setSpacing(6)
        salva = str(settings.get_yt_dst() or "").strip()
        if salva in ("", ".", "..") or not Path(salva).expanduser().is_absolute():
            salva = _pasta_padrao()
        self.edit_dst = QLineEdit(salva)
        row_dst.addWidget(self.edit_dst)
        btn_browse = QPushButton("...")
        btn_browse.setFixedWidth(38)
        btn_browse.clicked.connect(self._browse_dst)
        row_dst.addWidget(btn_browse)
        col3.addLayout(row_dst)

        grid.addLayout(col1, 2)
        grid.addLayout(col2, 3)
        grid.addLayout(col3, 3)
        layout.addWidget(gb_opts)

        # ---- Opções extras ----
        row_extra = QHBoxLayout()
        row_extra.setSpacing(16)
        self.chk_subtitles = QCheckBox("Baixar legendas (PT/EN)")
        row_extra.addWidget(self.chk_subtitles)
        self.chk_keep = QCheckBox("Manter o original")
        row_extra.addWidget(self.chk_keep)
        self.chk_direto = QCheckBox("Baixar direto (sem converter)")
        self.chk_direto.setToolTip(
            "Baixa o stream nativo do YouTube (MP4 ou WebM) sem recodificar.\n"
            "WebM costuma estar disponível em qualquer qualidade e é o mais "
            "rápido.\nSe o formato+qualidade não existir nativamente, o app "
            "avisa.")
        row_extra.addWidget(self.chk_direto)
        row_extra.addStretch(1)
        layout.addLayout(row_extra)

        # ---- Progresso ----
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)

        self.label_status = QLabel("Cole um link do YouTube para começar.")
        self.label_status.setObjectName("status")
        self.label_status.setWordWrap(True)
        layout.addWidget(self.label_status)

        # ---- Ação ----
        self.btn_download = QPushButton("Baixar e converter")
        self.btn_download.setObjectName("primary")
        self.btn_download.setMinimumHeight(36)
        self.btn_download.clicked.connect(self._start)
        layout.addWidget(self.btn_download)

        self.label_hint = QLabel(
            "Download do YouTube e conversão local (MP3, MKV, GIF...). "
            "Só o download usa internet.")
        self.label_hint.setObjectName("hint")
        self.label_hint.setWordWrap(True)
        layout.addWidget(self.label_hint)
        layout.addStretch(1)

    # ------------------------------------------------------------- Modo
    def _atualizar_modo(self) -> None:
        """Mostra o cartão de link único ou o de fila, conforme o conteúdo."""
        fila = bool(self.jobs_queue)
        self.gb_links.setTitle(
            f"1. Fila de links ({len(self.jobs_queue)})" if fila
            else "1. Link do YouTube")
        self.list_queue.setVisible(fila)
        self.fila_ferramentas.setVisible(fila)
        if fila:
            self.edit_url.setPlaceholderText(
                "Adicione mais links (um por linha, ou arraste para a lista)...")
            self.label_hint.setText(
                "Downloads em sequência, um por vez, na ordem da lista. "
                "A conversão é local; só o download usa internet.")
            self.btn_add_url.setText("Adicionar")
        else:
            self.edit_url.setPlaceholderText(
                "Cole o link do vídeo, short ou playlist...")
            self.label_hint.setText(
                "Download do YouTube e conversão local (MP3, MKV, GIF...). "
                "Só o download usa internet.")
            self.btn_add_url.setText("Adicionar à fila")
        self._atualizar_preview_visivel()

    def _atualizar_preview_visivel(self) -> None:
        self.preview_box.setVisible(bool(self.label_preview.text().strip()))

    def _mostrar_previa(self, url: str) -> None:
        """Mostra a prévia de uma URL (link digitado ou item da fila)."""
        if not url:
            return
        self._preview_url = url
        info = self._preview_cache.get(url)
        if info:
            self._render_preview(info)
            return
        if self._running:
            # Durante downloads evita outra consulta ao YouTube.
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
            self._atualizar_preview_visivel()
            return
        self.label_preview.setText("Buscando informações...")
        self.label_thumb.setVisible(False)
        self._atualizar_preview_visivel()
        threading.Thread(
            target=self._preview_worker, args=(url,), daemon=True).start()

    def _on_queue_selection_changed(self) -> None:
        """Selecionar um item da fila mostra a prévia daquele link."""
        job = self._job_selecionado()
        if job is not None:
            self._mostrar_previa(job.url)
            return
        texto = self.edit_url.text().strip()
        if is_youtube_url(texto):
            self._mostrar_previa(texto)
        else:
            self._preview_url = None
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
        self._atualizar_preview_visivel()

    # ------------------------------------------------------------- Fila (UI)
    def _on_texto_alterado(self) -> None:
        """Debounce da prévia + entrada automática na fila com 2+ links."""
        self._preview_timer.start()
        if self._running:
            return
        texto = self.edit_url.text()
        if len(extrair_urls(texto)) < 2:
            self._refresh_state()
            return
        novos, _ = self._add_urls_from_text(texto)
        self.edit_url.clear()
        if novos:
            self.label_status.setText(
                f"{novos} links adicionados à fila.")
        self._refresh_state()

    def _on_add_clicked(self) -> None:
        texto = self.edit_url.text().strip()
        if not texto:
            return
        if len(extrair_urls(texto)) >= 2:
            self._on_texto_alterado()
            return
        novos, duplicados = self._add_urls_from_text(
            texto, titulo=self._titulo_da_previa(texto))
        if not novos:
            if duplicados:
                self.label_status.setText("Esse link já está na fila.")
            else:
                QMessageBox.information(
                    self, "Nenhum link do YouTube",
                    "Não encontrei nenhum link do YouTube nesse texto.\n"
                    "Exemplos:\n  https://youtube.com/watch?v=...\n  "
                    "https://youtu.be/...\n  https://youtube.com/shorts/...")
            return
        self.edit_url.clear()
        if self._job_selecionado() is None:
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
        self.label_status.setText("Link adicionado à fila.")
        self._refresh_state()

    def _on_urls_dropped(self, texto: str) -> None:
        if self._running:
            return
        novos, duplicados = self._add_urls_from_text(texto)
        self._refresh_state()
        if novos:
            self.label_status.setText(
                f"{novos} links adicionados à fila.")
        elif duplicados:
            self.label_status.setText("Esses links já estão na fila.")

    def _add_urls_from_text(self, texto: str, titulo: str = "") -> tuple[int, int]:
        """Adiciona todos os links do texto. Retorna (novos, duplicados)."""
        tinha_fila = bool(self.jobs_queue)
        novos = duplicados = 0
        for url in extrair_urls(texto):
            if self._add_url(url, titulo=titulo):
                novos += 1
            else:
                duplicados += 1
        if not tinha_fila and self.jobs_queue:
            # Entrando na fila: já mostra a prévia do primeiro link
            self.list_queue.setCurrentRow(0)
        return novos, duplicados

    def _add_url(self, url: str, titulo: str = "") -> bool:
        """Cria o item da fila; False se o link já existe (ou é inválido)."""
        if self._running or not is_youtube_url(url):
            return False
        if any(j.url == url for j in self.jobs_queue):
            return False
        job = YouTubeJob(
            url=url,
            output_dir=self._pasta_destino(),
            titulo_hint=titulo)
        self.jobs_queue.append(job)
        item = QListWidgetItem(self._texto_item(job))
        item.setData(Qt.ItemDataRole.UserRole, job)
        item.setToolTip(url)
        self.list_queue.addItem(item)
        self._atualizar_item(job)
        self._refresh_state()
        return True

    def _remove_selected(self) -> None:
        if self._running:
            return
        itens = self.list_queue.selectedItems()
        if not itens:
            QMessageBox.information(
                self, "Nada selecionado",
                "Selecione na fila o(s) link(s) que deseja remover.")
            return
        for item in itens:
            job = item.data(Qt.ItemDataRole.UserRole)
            if job in self.jobs_queue:
                self.jobs_queue.remove(job)
            self.list_queue.takeItem(self.list_queue.row(item))
        if self._preview_url and not any(
                j.url == self._preview_url for j in self.jobs_queue):
            self._preview_url = None
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
        self._refresh_state()

    def _clear_queue(self) -> None:
        if self._running:
            return
        self.list_queue.clear()
        self.jobs_queue.clear()
        self.progress.setValue(0)
        self._preview_url = None
        self.label_preview.setText("")
        self.label_thumb.setVisible(False)
        self.label_status.setText("Cole um link do YouTube para começar.")
        self._refresh_state()

    def _refresh_state(self) -> None:
        self._atualizar_modo()
        texto = self.edit_url.text().strip()
        if self._running:
            self.btn_download.setText(
                "Cancelar download" if self._modo == "unico"
                else "Cancelar fila")
            self.btn_download.setEnabled(True)
        elif self.jobs_queue:
            pendentes = sum(
                1 for j in self.jobs_queue
                if j.status in ("pending", "error", "cancelled"))
            self.btn_download.setText(
                f"Baixar fila ({pendentes})" if pendentes
                else "Baixar fila")
            self.btn_download.setEnabled(bool(pendentes))
        else:
            self.btn_download.setText("Baixar e converter")
            self.btn_download.setEnabled(is_youtube_url(texto))
        self.btn_add_url.setEnabled(
            not self._running and is_youtube_url(texto))
        self.edit_url.setEnabled(not self._running)
        self.btn_remove.setEnabled(
            not self._running and self.list_queue.count() > 0)
        self.btn_clear_queue.setEnabled(
            not self._running and bool(self.jobs_queue))
        self.btn_tracks.setEnabled(
            not self._running and self.chk_playlist.isChecked()
            and bool(self._url_alvo()))

    def _url_alvo(self) -> str:
        """URL para a prévia/seleção de faixas: a selecionada ou a digitada."""
        job = self._job_selecionado()
        if job is not None:
            return job.url
        return self.edit_url.text().strip()

    def _job_selecionado(self) -> YouTubeJob | None:
        item = self.list_queue.currentItem()
        if item is None:
            return None
        job = item.data(Qt.ItemDataRole.UserRole)
        return job if isinstance(job, YouTubeJob) else None

    def _item_de(self, job: YouTubeJob) -> QListWidgetItem | None:
        for i in range(self.list_queue.count()):
            item = self.list_queue.item(i)
            if item.data(Qt.ItemDataRole.UserRole) is job:
                return item
        return None

    @staticmethod
    def _rotulo(job: YouTubeJob) -> str:
        texto = (job.titulo_hint or "").strip() or job.url
        return texto if len(texto) <= 80 else texto[:77] + "…"

    def _texto_item(self, job: YouTubeJob) -> str:
        marca = _STATUS.get(job.status, _STATUS["pending"])[0]
        texto = f"{marca}  {self._rotulo(job)}"
        if job.status == "done" and job.is_playlist:
            n = len(job.downloaded_files)
            if n:
                texto += f"  ({n} arquivos)"
        return texto

    def _atualizar_item(self, job: YouTubeJob) -> None:
        item = self._item_de(job)
        if item is None:
            return
        item.setText(self._texto_item(job))
        cor = _STATUS.get(job.status, _STATUS["pending"])[1]
        item.setForeground(QBrush(QColor(cor)))
        if job.status == "error" and job.error:
            item.setToolTip(f"{job.url}\n\n{job.error}")
        else:
            item.setToolTip(job.url)

    def _titulo_da_previa(self, texto: str) -> str:
        info = self._preview_info
        if not info:
            return ""
        if texto != self.edit_url.text().strip():
            return ""
        return str(info.get("titulo") or "")

    # ------------------------------------------------------------- Eventos
    def _browse_dst(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, "Pasta de destino", self.edit_dst.text())
        if d:
            self.edit_dst.setText(d)

    def _pasta_destino(self) -> str:
        """Pasta de destino válida — "." ou caminho relativo vira Downloads."""
        bruto = self.edit_dst.text().strip()
        if not bruto or bruto in (".", ".."):
            return _pasta_padrao()
        caminho = Path(bruto).expanduser()
        if not caminho.is_absolute():
            return _pasta_padrao()
        return str(caminho)

    def _sync_quality_format(self) -> None:
        """Garante que qualidade e formato de saída sempre 'casam'.

        A última mudança do usuário vence:
        - Mudou a qualidade p/ áudio (ou vídeo) -> ajusta o formato.
        - Mudou o formato p/ áudio (ou vídeo) -> ajusta a qualidade.
        - Chamada no __init__ (sem sender) -> o formato salvo manda.
        """
        sender = self.sender()
        quality = self.combo_quality.currentData() or ""
        fmt = self.combo_format.currentData() or ""
        q_audio = is_audio_only_quality(quality)
        f_audio = fmt in YT_AUDIO_FORMATS

        if sender is self.combo_quality:
            # Usuário mexeu na qualidade: o formato acompanha
            if q_audio and not f_audio:
                self.combo_format.setCurrentIndex(
                    self.combo_format.findData("mp3"))
            elif not q_audio and f_audio:
                self.combo_format.setCurrentIndex(
                    self.combo_format.findData("mp4"))
        else:
            # Formato mudou (ou estado inicial): a qualidade acompanha
            if f_audio and not q_audio:
                self.combo_quality.setCurrentIndex(
                    self.combo_quality.findData(
                        VIDEO_QUALITIES["Somente áudio"]))
            elif not f_audio and q_audio:
                self.combo_quality.setCurrentIndex(
                    self.combo_quality.findData("best"))

    def _fetch_preview(self) -> None:
        """Busca título/duração do vídeo ao parar de digitar (thread)."""
        url = self.edit_url.text().strip()
        if not self._running:
            # A seleção de faixas pertence à URL anterior — invalida.
            self._faixas_selecionadas = None
        if not is_youtube_url(url):
            self._preview_url = None
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
            self._atualizar_preview_visivel()
            return
        self._mostrar_previa(url)

    def _preview_worker(self, url: str) -> None:
        from converter.youtube import preview_video
        # Thread de background: NUNCA toca em widgets aqui. Emite o signal
        # com os dados e a UI atualiza na main thread.
        try:
            info = preview_video(url)
            if not self._closing:
                self._preview_ready.emit(info, url)
                self._thumb_ready.emit(info.get("thumbnail") or "")
        except Exception:
            # silencioso: apenas não mostra prévia
            if not self._closing:
                self._preview_ready.emit(None, url)
                self._thumb_ready.emit("")

    def _on_preview_ready(self, info, url: str) -> None:
        """Atualiza a prévia do vídeo/playlist (sempre na thread da GUI)."""
        digitado = self.edit_url.text().strip()
        if url != self._preview_url and url != digitado:
            return  # resposta de uma URL antiga; ignora
        if info:
            self._preview_cache[url] = info
            # Atualiza o rótulo do item da fila com o título real
            if info.get("titulo"):
                for job in self.jobs_queue:
                    if job.url == url:
                        job.titulo_hint = str(info["titulo"])
                        self._atualizar_item(job)
        self._render_preview(info)

    def _render_preview(self, info) -> None:
        """Desenha a prévia (título, duração, resoluções e thumbnail)."""
        self._preview_info = info if isinstance(info, dict) else None
        if not info:
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
            self._atualizar_preview_visivel()
            return
        if info.get("is_playlist"):
            texto = (f"{info['titulo']} — {info['total_faixas']} faixas")
        else:
            dur = info.get("duracao")
            dur_s = _format_duration(dur) if dur else ""
            res = ", ".join(info.get("resolucoes", [])[:4])
            texto = str(info["titulo"])
            if dur_s:
                texto += f"  ·  {dur_s}"
            if res:
                texto += f"\n{res}"
        self.label_preview.setText(texto)
        self._load_thumb(info.get("thumbnail") or "")
        self.btn_tracks.setEnabled(
            not self._running and self.chk_playlist.isChecked())
        self._atualizar_preview_visivel()

    def _load_thumb(self, url: str) -> None:
        """Dispara o download da thumbnail (thread da GUI, assíncrono).

        Aborta a requisição anterior (evita mostrar thumb de URL antiga) e
        guarda o reply atual — só ele é exibido em _on_thumb_downloaded.
        """
        if not url:
            self.label_thumb.setVisible(False)
            return
        cache = self._thumb_cache.get(url)
        if cache is not None:
            self._mostrar_thumb(cache)
            return
        nova = self._net.get(QNetworkRequest(QUrl(url)))
        antiga = self._thumb_reply
        self._thumb_reply = nova
        self._thumb_url = url
        if antiga is not None and antiga is not nova:
            try:
                antiga.abort()
            except Exception:
                pass

    def _mostrar_thumb(self, pix: QPixmap) -> None:
        self.label_thumb.setPixmap(
            pix.scaled(self.label_thumb.size(),
                       Qt.AspectRatioMode.KeepAspectRatio,
                       Qt.TransformationMode.SmoothTransformation))
        self.label_thumb.setVisible(True)
        self._atualizar_preview_visivel()

    def _on_thumb_downloaded(self, reply: QNetworkReply) -> None:
        """Exibe a thumbnail baixada (ou esconde se falhou)."""
        try:
            if reply is not self._thumb_reply:
                return  # resposta de uma consulta antiga; ignora
            self._thumb_reply = None
            if reply.error() == QNetworkReply.NetworkError.NoError:
                data = bytes(reply.readAll())
                pix = QPixmap()
                if pix.loadFromData(data):
                    if self._thumb_url:
                        self._thumb_cache[self._thumb_url] = pix
                    self._mostrar_thumb(pix)
                else:
                    self.label_thumb.setVisible(False)
            else:
                self.label_thumb.setVisible(False)
        finally:
            reply.deleteLater()

    def _on_playlist_toggled(self, checked: bool) -> None:
        self.btn_tracks.setEnabled(
            checked and not self._running and bool(self._url_alvo()))

    def _on_direto_toggled(self, checked: bool) -> None:
        """Baixar direto: restringe formatos de vídeo aos nativos (mp4/webm)."""
        if checked and self.combo_format.currentData() in ("mkv", "gif"):
            self.combo_format.setCurrentIndex(
                self.combo_format.findData("mp4"))
        for key in ("mkv", "gif"):
            idx = self.combo_format.findData(key)
            if idx >= 0:
                item = self.combo_format.model().item(idx)
                item.setEnabled(not checked)

    def _select_tracks(self) -> None:
        """Abre diálogo com checkboxes das faixas da playlist."""
        from converter.youtube import listar_playlist
        url = self._url_alvo()
        if not is_youtube_url(url):
            QMessageBox.information(
                self, "Sem link",
                "Cole um link de playlist do YouTube primeiro.")
            return
        if self._running:
            return
        self._tracks_url = url
        self.label_preview.setText("Carregando faixas da playlist...")
        self._atualizar_preview_visivel()
        self.btn_tracks.setEnabled(False)
        threading.Thread(
            target=self._tracks_worker, args=(url,), daemon=True).start()

    def _tracks_worker(self, url: str) -> None:
        from converter.youtube import listar_playlist
        # Thread de background: só busca as faixas e emite signals. O diálogo
        # modal (dlg.exec) só pode rodar na main thread — por isso é aberto
        # no slot _on_tracks_ready (conexão queued).
        try:
            faixas = listar_playlist(url)
            if not self._closing:
                self._tracks_ready.emit(faixas)
        except Exception as e:
            if not self._closing:
                self._tracks_error.emit(str(e))

    def _on_tracks_ready(self, faixas: list) -> None:
        """Abre o diálogo de seleção (sempre na thread da GUI)."""
        self._playlist_faixas = faixas
        self.btn_tracks.setEnabled(
            not self._running and self.chk_playlist.isChecked())
        self._open_tracks_dialog(faixas)
        if self._tracks_url and self._faixas_selecionadas:
            self._faixas_por_url[self._tracks_url] = list(
                self._faixas_selecionadas)

    def _on_tracks_error(self, msg: str) -> None:
        self.label_preview.setText("")
        self._atualizar_preview_visivel()
        self.btn_tracks.setEnabled(
            not self._running and self.chk_playlist.isChecked())
        QMessageBox.warning(
            self, "Erro ao listar playlist",
            f"Não foi possível carregar as faixas:\n{msg[:200]}")

    def _open_tracks_dialog(self, faixas: list[dict]) -> None:
        """Diálogo com checkboxes para selecionar faixas (limite 100)."""
        total = len(faixas)
        dlg = QDialog(self)
        dlg.setWindowTitle("Selecionar faixas da playlist")
        dlg.resize(520, 420)
        lay = QVBoxLayout(dlg)

        if total > 100:
            nota = QLabel(
                f"Mostrando as primeiras 100 de {total} faixas.")
            nota.setObjectName("muted")
            nota.setWordWrap(True)
            lay.addWidget(nota)

        lista = QListWidget(dlg)
        for f in faixas[:100]:
            dur = _format_duration(f["duracao"]) if f.get("duracao") else ""
            item = QListWidgetItem(
                f"{f['index']:>3}. {f['titulo']}" + (f"  ({dur})" if dur else ""))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, f["index"])
            lista.addItem(item)
        lay.addWidget(lista)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            sel = []
            for i in range(lista.count()):
                item = lista.item(i)
                if item.checkState() == Qt.CheckState.Checked:
                    sel.append(item.data(Qt.ItemDataRole.UserRole))
            self._faixas_selecionadas = sel or None
            n = len(self._faixas_selecionadas or [])
            self.label_preview.setText(
                f"{n} faixa(s) selecionada(s) da playlist.")
            self._atualizar_preview_visivel()
        else:
            self._faixas_selecionadas = None

    # ------------------------------------------------------------- Execução
    def _configurar_job(self, job: YouTubeJob) -> None:
        """Aplica as opções atuais da tela a um item (novo ou repetido)."""
        playlist = self.chk_playlist.isChecked()
        job.output_dir = self._pasta_destino()
        job.quality = self.combo_quality.currentData()
        job.output_format = self.combo_format.currentData()
        job.is_playlist = playlist
        job.faixas = self._faixas_por_url.get(job.url) if playlist else None
        job.manter_original = self.chk_keep.isChecked()
        job.legendas = self.chk_subtitles.isChecked()
        job.direto = self.chk_direto.isChecked()
        job.status = "pending"
        job.error = ""
        job.aviso = ""
        job.progress = 0.0
        job.downloaded_files = []
        job._cancel.clear()

    def _persistir_preferencias(self, dst: str) -> None:
        settings.set_yt_dst(dst)
        settings.set_yt_format(self.combo_format.currentData())
        settings.set_yt_quality(self.combo_quality.currentData())

    def _start(self) -> None:
        if self._running:
            self._cancel()
            return

        texto = self.edit_url.text().strip()
        urls = extrair_urls(texto)
        if len(urls) >= 2:
            # Colou uma lista sem passar por textChanged (ex.: Enter no campo)
            self._on_texto_alterado()
            texto = ""
        elif len(urls) == 1:
            # Ignora texto colado junto com o link (ex.: "... assista")
            texto = urls[0]
        dst = self._pasta_destino()
        self.edit_dst.setText(dst)

        if self.jobs_queue:
            # Fila: o link digitado (se houver) entra junto
            if texto:
                self._add_urls_from_text(texto)
                self.edit_url.clear()
            pendentes = [
                j for j in self.jobs_queue
                if j.status in ("pending", "error", "cancelled")]
            if not pendentes:
                QMessageBox.information(
                    self, "Fila concluída",
                    "Todos os links desta fila já foram baixados.\n"
                    "Adicione novos links ou clique em Limpar fila.")
                return
            self._sync_quality_format()
            for job in pendentes:
                self._configurar_job(job)
                self._atualizar_item(job)
            self._modo = "fila"
            self._persistir_preferencias(dst)
            self._iniciar(pendentes)
            return

        # Link único: fluxo direto, sem fila
        if not texto:
            QMessageBox.information(
                self, "Link vazio", "Cole um link do YouTube para começar.")
            return
        if not is_youtube_url(texto):
            QMessageBox.warning(
                self, "Link inválido",
                "Isso não parece um link do YouTube.\n"
                "Exemplos:\n  https://youtube.com/watch?v=...\n  "
                "https://youtu.be/...\n  https://youtube.com/shorts/...")
            return

        self._sync_quality_format()
        job = YouTubeJob(url=texto, output_dir=dst)
        self._configurar_job(job)
        self._modo = "unico"
        self._persistir_preferencias(dst)
        self._iniciar([job])

    def _iniciar(self, jobs: list[YouTubeJob]) -> None:
        self.job = jobs[0]
        self._run_jobs = jobs
        self._run_total = len(jobs)
        self._run_index = 0
        self._ok = 0
        self._erros = []
        self._running = True
        self._refresh_state()
        self.progress.setValue(0)
        self.label_status.setText(
            "Conectando ao YouTube..." if self._modo == "unico"
            else f"Preparando {self._run_total} downloads...")

        self._queue = DownloadQueue(jobs, runner=self._run_job)
        threading.Thread(
            target=self._queue_worker, args=(self._queue,),
            daemon=True).start()

    def _run_job(self, job: YouTubeJob, callback=None) -> None:
        """Executa um item da fila (thread de background)."""
        try:
            run_download(job, callback=callback)
        except Exception as e:
            job.status = "error"
            job.error = f"Erro inesperado: {str(e)[:200]}"

    def _queue_worker(self, queue: DownloadQueue) -> None:
        # Callbacks rodam na thread do worker; NUNCA tocam em widgets aqui.
        def ao_comecar(job):
            if not self._closing:
                self._item_started.emit(job)

        def ao_progredir(job, pct, speed, eta, status):
            if not self._closing:
                self._item_progress.emit(job, pct, speed, eta, status)

        def ao_terminar(job):
            if not self._closing:
                self._item_finished.emit(job)

        try:
            queue.run(ao_comecar, ao_progredir, ao_terminar)
        finally:
            if not self._closing:
                self._queue_finished.emit()

    def _cancel(self) -> None:
        if self._queue is not None:
            self._queue.cancel()
        self.label_status.setText("Cancelando...")

    def begin_close(self) -> None:
        """Prepara a aba para o fechamento da janela (cancela a fila).

        As threads de background checam o flag de fechamento antes de emitir
        signals, evitando acessar widgets Qt já destruídos no shutdown.
        """
        self._closing = True
        if self._queue is not None:
            self._queue.cancel()
        for job in self.jobs_queue:
            if job.status == "running":
                job.cancel()

    # ------------------------------------------------------------- Slots
    def _on_item_started(self, job: YouTubeJob) -> None:
        if job in self._run_jobs:
            self._run_index = self._run_jobs.index(job)
        self._atualizar_item(job)
        self.progress.setValue(0)
        if self._modo == "unico":
            self.label_status.setText("Conectando ao YouTube...")
        else:
            self.label_status.setText(
                f"Baixando {self._run_index + 1} de {self._run_total}  ·  "
                f"{self._rotulo(job)}")

    def _on_item_progress(self, job: YouTubeJob, pct: float,
                          speed: str, eta: str, status: str) -> None:
        """Atualiza a barra (progresso geral da fila) na thread da GUI."""
        if not self._running:
            return
        total = max(self._run_total, 1)
        overall = ((self._run_index + min(max(pct, 0.0), 100.0) / 100.0)
                   / total) * 100.0
        self.progress.setValue(int(overall))
        extra = "  ·  ".join(x for x in (speed or "", eta or "") if x)
        etapa = (status or "").rstrip(".")
        if self._modo == "unico":
            texto = f"{etapa} {pct:.0f}%"
        else:
            texto = (f"{self._run_index + 1} de {total}  ·  "
                     f"{etapa} {pct:.0f}%")
        if extra:
            texto += f"  ·  {extra}"
        self.label_status.setText(texto)

    def _on_item_finished(self, job: YouTubeJob) -> None:
        self._atualizar_item(job)
        if job.status == "done":
            self._ok += 1
        elif job.status == "error":
            self._erros.append(
                (self._rotulo(job), job.error or "erro desconhecido"))

    def _on_queue_finished(self) -> None:
        self._running = False
        self._queue = None
        cancelados = sum(
            1 for j in self._run_jobs if j.status == "cancelled")
        falhas = len(self._erros)

        if self._modo == "unico":
            job = self._run_jobs[0] if self._run_jobs else None
            if self._ok:
                self.progress.setValue(100)
                n = len(job.downloaded_files) if job else 0
                pasta = job.output_dir if job else ""
                texto = f"✓ Concluído! {n} arquivo salvo em {pasta}."
                if job is not None and job.aviso:
                    texto += f"  {job.aviso}"
                self.label_status.setText(texto)
            elif cancelados:
                self.progress.setValue(0)
                self.label_status.setText("Download cancelado.")
            else:
                self.progress.setValue(0)
                self.label_status.setText("✗ Erro no download.")
            self._refresh_state()
            if falhas:
                erro = self._erros[0][1] if self._erros else "erro desconhecido"
                self._erros = []
                QMessageBox.warning(self, "Erro no download", erro)
            if self._ok:
                self._show_open_folder()
            return

        self.progress.setValue(100 if self._ok else 0)
        partes = [f"{self._ok} baixado(s)"]
        if falhas:
            partes.append(f"{falhas} com erro")
        if cancelados:
            partes.append(f"{cancelados} cancelado(s)")
        prefixo = "✓ Fila concluída" if self._ok else "Fila finalizada"
        self.label_status.setText(f"{prefixo}: " + ", ".join(partes) + ".")
        self._refresh_state()

        if self._erros:
            detalhe = "\n".join(
                f"• {titulo}: {erro}" for titulo, erro in self._erros[:10])
            if len(self._erros) > 10:
                detalhe += f"\n… e mais {len(self._erros) - 10} erro(s)."
            QMessageBox.warning(
                self, "Erros na fila",
                f"{len(self._erros)} link(s) falharam:\n\n{detalhe}")
            self._erros = []

        if self._ok:
            self._show_open_folder()

    def _show_open_folder(self) -> None:
        folder = self._run_jobs[0].output_dir if self._run_jobs else ""
        if not folder or not os.path.isdir(folder):
            return
        ret = QMessageBox.question(
            self, "Download concluído",
            "Arquivos salvos em:\n" + folder +
            "\n\nQuer abrir a pasta agora?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ret == QMessageBox.StandardButton.Yes:
            if sys.platform == "win32":
                os.startfile(folder)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
