"""Fila de downloads do YouTube: vários links, um download por vez.

O yt-dlp limita requisições simultâneas e o progresso de vários downloads
ao mesmo tempo fica confuso (uma barra só). Por isso a fila é sequencial:
os links rodam na ordem em que entraram, cada um com seu próprio status,
e uma falha num item não interrompe os próximos.
"""

from __future__ import annotations

import threading
from typing import Callable, Iterable, Optional

from .youtube import ProgressCallback, YouTubeJob, run_download

# runner(job, callback) -> executa o download de um único item
QueueRunner = Callable[[YouTubeJob, Optional[ProgressCallback]], object]


class DownloadQueue:
    """Roda uma lista de YouTubeJob em sequência, com cancelamento."""

    def __init__(self, jobs: Iterable[YouTubeJob], runner: QueueRunner | None = None):
        self.jobs: list[YouTubeJob] = list(jobs)
        self._runner: QueueRunner = runner or run_download
        self._cancel = threading.Event()

    # ------------------------------------------------------------- estado
    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        """Cancela o item atual e marca os que ainda não começaram."""
        self._cancel.set()
        for job in self.jobs:
            if job.status in ("pending", "running"):
                job.cancel()

    def resumo(self) -> tuple[int, int, int]:
        """(baixados, com erro, cancelados)."""
        ok = sum(1 for j in self.jobs if j.status == "done")
        erros = sum(1 for j in self.jobs if j.status == "error")
        cancelados = sum(1 for j in self.jobs if j.status == "cancelled")
        return ok, erros, cancelados

    # ------------------------------------------------------------- execução
    def run(
        self,
        on_item_start: Optional[Callable[[YouTubeJob], None]] = None,
        on_progress: Optional[Callable[[YouTubeJob, float, str, str, str], None]] = None,
        on_item_done: Optional[Callable[[YouTubeJob], None]] = None,
    ) -> list[YouTubeJob]:
        """Processa a fila (bloqueante; chamar de thread de background)."""
        for job in self.jobs:
            if self._cancel.is_set() or job._cancel.is_set():
                job.status = "cancelled"
                if on_item_done:
                    on_item_done(job)
                continue

            job.status = "running"
            job.progress = 0.0
            if on_item_start:
                on_item_start(job)

            def _cb(pct, speed, eta, status, _job=job):
                _job.progress = pct
                if on_progress and not self._cancel.is_set():
                    on_progress(_job, pct, speed, eta, status)

            try:
                self._runner(job, _cb)
            except Exception as e:  # noqa: BLE001 — um item ruim não para a fila
                job.status = "error"
                job.error = f"Erro inesperado: {str(e)[:200]}"

            if job.status == "running":
                # Runner anormal: nunca deixa o item preso em "running".
                job.status = "error"
                job.error = job.error or "O download terminou sem status."

            if on_item_done:
                on_item_done(job)

        return self.jobs
