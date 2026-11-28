"""Aba YouTube: baixar e converter vários links do YouTube em fila.

Fluxo: colar um ou vários links (um por linha) -> revisar a prévia ->
escolher qualidade/formato/pasta -> mandar a fila rodar. Os downloads
rodam em sequência (um por vez), cada link com status próprio, e uma
falha não interrompe os seguintes. Playlists seguem suportadas, com
seleção de faixas por link.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QPixmap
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

_STATUS_ICON = {
    "pending": "⏳",
    "running": "⬇️",
    "done": "✅",
    "error": "✗",
    "cancelled": "⏹",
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
    """Aba 'YouTube' com fila de links."""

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
        self._faixas_selecionadas: list[int] | None = None
        self._faixas_por_url: dict[str, list[int]] = {}
        self._tracks_url: str | None = None
        self._preview_info: dict | None = None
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
        self.edit_url.textChanged.connect(
            lambda *_: self._preview_timer.start())
        self.chk_playlist.toggled.connect(self._on_playlist_toggled)
        self.chk_direto.toggled.connect(self._on_direto_toggled)
        self.list_queue.itemSelectionChanged.connect(self._refresh_state)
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
        layout.setSpacing(8)

        # ---- Links (fila) ----
        gb_url = QGroupBox("1. Links do YouTube (fila)")
        v = QVBoxLayout(gb_url)

        row_link = QHBoxLayout()
        self.edit_url = QLineEdit()
        self.edit_url.setPlaceholderText(
            "Cole aqui um ou vários links (um por linha) e adicione à fila...")
        self.edit_url.returnPressed.connect(self._on_add_clicked)
        row_link.addWidget(self.edit_url, 1)
        self.btn_add_url = QPushButton("➕ Adicionar à fila")
        self.btn_add_url.clicked.connect(self._on_add_clicked)
        row_link.addWidget(self.btn_add_url)
        v.addLayout(row_link)

        # Prévia automática (título, duração) do link digitado
        row_preview = QHBoxLayout()
        self.label_thumb = QLabel()
        self.label_thumb.setFixedSize(128, 72)
        self.label_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label_thumb.setStyleSheet(
            "border: 1px solid #888; border-radius: 4px; background: #2a2a2a;")
        self.label_thumb.setVisible(False)
        row_preview.addWidget(self.label_thumb, 0,
                              Qt.AlignmentFlag.AlignTop)
        self.label_preview = QLabel("")
        self.label_preview.setStyleSheet("color: #4a90d9; font-weight: bold;")
        self.label_preview.setWordWrap(True)
        row_preview.addWidget(self.label_preview, 1)
        v.addLayout(row_preview)

        self.list_queue = QueueListWidget()
        self.list_queue.setMinimumHeight(84)
        self.list_queue.setToolTip(
            "A fila é processada de cima para baixo, um download por vez.\n"
            "Arraste links do navegador para cá para adicionar.")
        self.list_queue.urls_dropped.connect(self._on_urls_dropped)
        v.addWidget(self.list_queue, 1)

        row_q = QHBoxLayout()
        self.btn_remove = QPushButton("🗑 Remover")
        self.btn_remove.clicked.connect(self._remove_selected)
        row_q.addWidget(self.btn_remove)
        self.btn_clear_queue = QPushButton("🧹 Limpar fila")
        self.btn_clear_queue.clicked.connect(self._clear_queue)
        row_q.addWidget(self.btn_clear_queue)
        row_q.addStretch(1)
        self.label_count = QLabel("0 na fila")
        row_q.addWidget(self.label_count)
        v.addLayout(row_q)

        row_playlist = QHBoxLayout()
        self.chk_playlist = QCheckBox(
            "É uma playlist (baixar todos os vídeos)")
        row_playlist.addWidget(self.chk_playlist)
        self.btn_tracks = QPushButton("🎵 Selecionar faixas...")
        self.btn_tracks.setEnabled(False)
        self.btn_tracks.clicked.connect(self._select_tracks)
        row_playlist.addWidget(self.btn_tracks)
        row_playlist.addStretch(1)
        v.addLayout(row_playlist)
        layout.addWidget(gb_url)

        # ---- Opções ----
        gb_opts = QGroupBox("2. Opções de download")
        grid = QHBoxLayout(gb_opts)

        col1 = QVBoxLayout()
        col1.addWidget(QLabel("Qualidade:"))
        self.combo_quality = QComboBox()
        for label in VIDEO_QUALITIES:
            self.combo_quality.addItem(label, VIDEO_QUALITIES[label])
        q_idx = self.combo_quality.findData(settings.get_yt_quality())
        if q_idx >= 0:
            self.combo_quality.setCurrentIndex(q_idx)
        col1.addWidget(self.combo_quality)

        col2 = QVBoxLayout()
        col2.addWidget(QLabel("Formato de saída:"))
        self.combo_format = QComboBox()
        for key in YT_FORMATS:
            self.combo_format.addItem(_format_label(key), key)
        f_idx = self.combo_format.findData(settings.get_yt_format())
        if f_idx < 0:
            f_idx = self.combo_format.findData("mp4")
        self.combo_format.setCurrentIndex(max(f_idx, 0))
        col2.addWidget(self.combo_format)

        col3 = QVBoxLayout()
        col3.addWidget(QLabel("Salvar em:"))
        row_dst = QHBoxLayout()
        self.edit_dst = QLineEdit(settings.get_yt_dst())
        row_dst.addWidget(self.edit_dst)
        btn_browse = QPushButton("...")
        btn_browse.setFixedWidth(36)
        btn_browse.clicked.connect(self._browse_dst)
        row_dst.addWidget(btn_browse)
        col3.addLayout(row_dst)

        grid.addLayout(col1, 2)
        grid.addLayout(col2, 3)
        grid.addLayout(col3, 3)
        layout.addWidget(gb_opts)

        # ---- Opções extras ----
        row_extra = QHBoxLayout()
        self.chk_subtitles = QCheckBox("💬 Baixar legendas (PT/EN, se houver)")
        row_extra.addWidget(self.chk_subtitles)
        self.chk_keep = QCheckBox("📦 Manter o arquivo original")
        row_extra.addWidget(self.chk_keep)
        self.chk_direto = QCheckBox("⚡ Baixar direto (sem converter)")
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
        layout.addWidget(self.progress)

        self.label_status = QLabel("Cole um link para começar.")
        self.label_status.setWordWrap(True)
        layout.addWidget(self.label_status)

        # ---- Ação ----
        self.btn_download = QPushButton("⬇️ Baixar fila")
        self.btn_download.clicked.connect(self._start)
        layout.addWidget(self.btn_download)

        # Dica
        hint = QLabel(
            "💡 O download precisa de internet. A conversão do arquivo "
            "baixado (ex.: para MP3) é feita localmente, sem nuvem. A fila "
            "baixa um link por vez, na ordem da lista.")
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

    # ------------------------------------------------------------- Fila (UI)
    def _on_add_clicked(self) -> None:
        texto = self.edit_url.text().strip()
        if not texto:
            return
        novos, duplicados = self._add_urls_from_text(
            texto, titulo=self._titulo_da_previa(texto))
        if not novos and not duplicados:
            QMessageBox.information(
                self, "Nenhum link do YouTube",
                "Não encontrei nenhum link do YouTube nesse texto.\n"
                "Exemplos:\n  https://youtube.com/watch?v=...\n  "
                "https://youtu.be/...\n  https://youtube.com/shorts/...")
            return
        self.edit_url.clear()
        self.label_preview.setText("")
        self.label_thumb.setVisible(False)
        self._refresh_state()
        if novos:
            self.label_status.setText(
                f"➕ {novos} link(s) adicionado(s) à fila.")
        if duplicados:
            self.label_status.setText(
                f"{duplicados} link(s) já estavam na fila.")

    def _on_urls_dropped(self, texto: str) -> None:
        if self._running:
            return
        novos, duplicados = self._add_urls_from_text(texto)
        self._refresh_state()
        if novos:
            self.label_status.setText(
                f"➕ {novos} link(s) adicionado(s) à fila.")
        elif duplicados:
            self.label_status.setText(
                f"{duplicados} link(s) já estavam na fila.")

    def _add_urls_from_text(self, texto: str, titulo: str = "") -> tuple[int, int]:
        """Adiciona todos os links do texto. Retorna (novos, duplicados)."""
        novos = duplicados = 0
        for url in extrair_urls(texto):
            if self._add_url(url, titulo=titulo):
                novos += 1
            else:
                duplicados += 1
        return novos, duplicados

    def _add_url(self, url: str, titulo: str = "") -> bool:
        """Cria o item da fila; False se o link já existe (ou é inválido)."""
        if self._running or not is_youtube_url(url):
            return False
        if any(j.url == url for j in self.jobs_queue):
            return False
        job = YouTubeJob(
            url=url,
            output_dir=self.edit_dst.text().strip() or ".",
            titulo_hint=titulo)
        self.jobs_queue.append(job)
        item = QListWidgetItem(self._texto_item(job))
        item.setData(Qt.ItemDataRole.UserRole, job)
        item.setToolTip(url)
        self.list_queue.addItem(item)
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
        self._refresh_state()

    def _clear_queue(self) -> None:
        if self._running:
            return
        self.list_queue.clear()
        self.jobs_queue.clear()
        self.progress.setValue(0)
        self.label_status.setText("Cole um link para começar.")
        self._refresh_state()

    def _refresh_state(self) -> None:
        n = len(self.jobs_queue)
        pendentes = sum(
            1 for j in self.jobs_queue
            if j.status in ("pending", "error", "cancelled"))
        self.label_count.setText(f"{n} link(s) na fila")
        if self._running:
            self.btn_download.setText("⏹ Cancelar fila")
            self.btn_download.setEnabled(True)
        else:
            self.btn_download.setText(
                f"⬇️ Baixar fila ({pendentes})" if pendentes
                else "⬇️ Baixar fila")
            self.btn_download.setEnabled(bool(pendentes))
        self.btn_add_url.setEnabled(not self._running)
        self.edit_url.setEnabled(not self._running)
        self.btn_remove.setEnabled(
            not self._running and self.list_queue.count() > 0)
        self.btn_clear_queue.setEnabled(not self._running and n > 0)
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
        icone = _STATUS_ICON.get(job.status, "⏳")
        texto = f"{icone}  {self._rotulo(job)}"
        if job.status == "done" and job.is_playlist:
            n = len(job.downloaded_files)
            if n:
                texto += f"  —  {n} arquivo(s)"
        return texto

    def _atualizar_item(self, job: YouTubeJob) -> None:
        item = self._item_de(job)
        if item is None:
            return
        item.setText(self._texto_item(job))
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
        from converter.youtube import preview_video
        url = self.edit_url.text().strip()
        if not self._running:
            # A seleção de faixas pertence à URL anterior — invalida.
            self._faixas_selecionadas = None
        if not is_youtube_url(url) or self._running:
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
            return
        self.label_preview.setText("🔍 Buscando informações...")
        self.label_thumb.setVisible(False)
        threading.Thread(
            target=self._preview_worker, args=(url,), daemon=True).start()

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
        if url != self.edit_url.text().strip():
            return  # resposta de uma URL antiga; ignora
        self._preview_info = info if isinstance(info, dict) else None
        if not info:
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)
            return
        # Atualiza o rótulo do item da fila com o título real
        if info.get("titulo"):
            for job in self.jobs_queue:
                if job.url == url:
                    job.titulo_hint = str(info["titulo"])
                    self._atualizar_item(job)
        if info.get("is_playlist"):
            texto = (f"📋 {info['titulo']} — {info['total_faixas']} faixas")
            self.btn_tracks.setEnabled(
                not self._running and self.chk_playlist.isChecked())
        else:
            dur = info.get("duracao")
            dur_s = _format_duration(dur) if dur else ""
            res = ", ".join(info.get("resolucoes", [])[:4])
            texto = f"🎬 {info['titulo']}"
            if dur_s:
                texto += f" — {dur_s}"
            if res:
                texto += f"  ({res})"
            self.btn_tracks.setEnabled(
                not self._running and self.chk_playlist.isChecked())
        self.label_preview.setText(texto)

    def _load_thumb(self, url: str) -> None:
        """Dispara o download da thumbnail (thread da GUI, assíncrono).

        Aborta a requisição anterior (evita mostrar thumb de URL antiga) e
        guarda o reply atual — só ele é exibido em _on_thumb_downloaded.
        """
        nova = self._net.get(QNetworkRequest(QUrl(url))) if url else None
        antiga = self._thumb_reply
        self._thumb_reply = nova
        if antiga is not None and antiga is not nova:
            try:
                antiga.abort()
            except Exception:
                pass
        if nova is None:
            self.label_thumb.setVisible(False)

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
                    self.label_thumb.setPixmap(
                        pix.scaled(self.label_thumb.size(),
                                   Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation))
                    self.label_thumb.setVisible(True)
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
        self.label_preview.setText("🔍 Carregando faixas da playlist...")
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
            nota.setStyleSheet("color: gray;")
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
                f"🎵 {n} faixa(s) selecionada(s) da playlist.")
        else:
            self._faixas_selecionadas = None

    # ------------------------------------------------------------- Execução
    def _start(self) -> None:
        if self._running:
            self._cancel()
            return

        # O link digitado entra na fila junto com os já adicionados
        texto = self.edit_url.text().strip()
        if texto:
            novos, _ = self._add_urls_from_text(
                texto, titulo=self._titulo_da_previa(texto))
            if not novos and not self.jobs_queue:
                QMessageBox.warning(
                    self, "Link inválido",
                    "Isso não parece um link do YouTube.\n"
                    "Exemplos:\n  https://youtube.com/watch?v=...\n  "
                    "https://youtu.be/...\n  https://youtube.com/shorts/...")
                return
            self.edit_url.clear()
            self.label_preview.setText("")
            self.label_thumb.setVisible(False)

        pendentes = [
            j for j in self.jobs_queue
            if j.status in ("pending", "error", "cancelled")]
        if not pendentes:
            QMessageBox.information(
                self, "Fila vazia",
                "Cole um ou mais links do YouTube e clique em "
                "'Adicionar à fila'.")
            return

        # Garante coerência qualidade <-> formato antes de montar os jobs
        self._sync_quality_format()
        quality = self.combo_quality.currentData()
        fmt = self.combo_format.currentData()
        dst = self.edit_dst.text().strip() or "."
        playlist = self.chk_playlist.isChecked()

        for job in pendentes:
            job.output_dir = dst
            job.quality = quality
            job.output_format = fmt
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
            self._atualizar_item(job)

        # Persiste as preferências do usuário
        settings.set_yt_dst(dst)
        settings.set_yt_format(fmt)
        settings.set_yt_quality(quality)

        self.job = pendentes[0]
        self._run_jobs = pendentes
        self._run_total = len(pendentes)
        self._run_index = 0
        self._ok = 0
        self._erros = []
        self._running = True
        self._refresh_state()
        self.progress.setValue(0)
        self.label_status.setText(
            f"⏳ Preparando {self._run_total} download(s)...")

        self._queue = DownloadQueue(pendentes, runner=self._run_job)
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
        self.label_status.setText("Cancelando a fila...")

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
        self.label_status.setText(
            f"⬇️ {self._run_index + 1}/{self._run_total} — "
            f"preparando {self._rotulo(job)}")

    def _on_item_progress(self, job: YouTubeJob, pct: float,
                          speed: str, eta: str, status: str) -> None:
        """Atualiza a barra (progresso geral da fila) na thread da GUI."""
        if not self._running:
            return
        total = max(self._run_total, 1)
        overall = ((self._run_index + min(max(pct, 0.0), 100.0) / 100.0)
                   / total) * 100.0
        self.progress.setValue(int(overall))
        extra = " ".join(x for x in (speed or "", eta or "") if x)
        self.label_status.setText(
            f"⬇️ {self._run_index + 1}/{total} — {status} "
            f"{pct:.0f}% {extra}".strip())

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
