"""Testes da fila de downloads do YouTube (core + GUI offscreen)."""

from __future__ import annotations

import threading
import time
from unittest import mock

from converter.download_queue import DownloadQueue
from converter.youtube import YouTubeJob, extrair_urls

URL_A = "https://youtu.be/aaaaaaaaaaa"
URL_B = "https://youtu.be/bbbbbbbbbbb"
URL_C = "https://www.youtube.com/watch?v=ccccccccccc"


def _job(url: str, status: str = "pending") -> YouTubeJob:
    job = YouTubeJob(url=url, output_dir=".")
    job.status = status
    return job


class TestExtrairUrls:
    def test_varias_linhas(self):
        texto = f"{URL_A}\n{URL_B}\n{URL_C}"
        assert extrair_urls(texto) == [URL_A, URL_B, URL_C]

    def test_separadores_e_repeticao(self):
        texto = f"{URL_A}, {URL_B};{URL_A} {URL_C}"
        assert extrair_urls(texto) == [URL_A, URL_B, URL_C]

    def test_ignora_texto_e_outros_sites(self):
        texto = f"olha isso: {URL_A} https://vimeo.com/1 nada"
        assert extrair_urls(texto) == [URL_A]

    def test_texto_vazio(self):
        assert extrair_urls("") == []
        assert extrair_urls("   ") == []


class TestDownloadQueue:
    def test_processa_na_ordem(self):
        jobs = [_job(URL_A), _job(URL_B)]
        ordem = []

        def runner(job, callback=None):
            ordem.append(job.url)
            job.status = "done"

        DownloadQueue(jobs, runner=runner).run()
        assert ordem == [URL_A, URL_B]
        assert [j.status for j in jobs] == ["done", "done"]

    def test_progresso_repassado_e_gravado(self):
        job = _job(URL_A)
        recebidos = []

        def runner(j, callback=None):
            callback(25.0, "1.0 MB/s", "10s", "Baixando...")
            callback(100.0, None, None, "Concluído")
            j.status = "done"

        DownloadQueue([job], runner=runner).run(
            on_progress=lambda j, p, s, e, st: recebidos.append((p, st)))
        assert recebidos == [(25.0, "Baixando..."), (100.0, "Concluído")]
        assert job.progress == 100.0
        assert job.status == "done"

    def test_falha_nao_interrompe_proxima(self):
        jobs = [_job(URL_A), _job(URL_B)]

        def runner(job, callback=None):
            if job.url == URL_A:
                job.status = "error"
                job.error = "boom"
            else:
                job.status = "done"

        fila = DownloadQueue(jobs, runner=runner)
        fila.run()
        assert [j.status for j in jobs] == ["error", "done"]
        assert fila.resumo() == (1, 1, 0)

    def test_excecao_do_runner_vira_erro(self):
        jobs = [_job(URL_A), _job(URL_B)]

        def runner(job, callback=None):
            if job.url == URL_A:
                raise RuntimeError("quebrou")
            job.status = "done"

        DownloadQueue(jobs, runner=runner).run()
        assert jobs[0].status == "error"
        assert "quebrou" in jobs[0].error
        assert jobs[1].status == "done"

    def test_runner_sem_status_vira_erro(self):
        job = _job(URL_A)
        DownloadQueue([job], runner=lambda j, callback=None: None).run()
        assert job.status == "error"

    def test_cancelar_antes_de_comecar_nao_baixa_nada(self):
        jobs = [_job(URL_A), _job(URL_B)]
        chamadas = []
        fila = DownloadQueue(
            jobs, runner=lambda j, callback=None: chamadas.append(j))
        fila.cancel()
        fila.run()
        assert chamadas == []
        assert [j.status for j in jobs] == ["cancelled", "cancelled"]
        assert fila.resumo() == (0, 0, 2)

    def test_cancelar_durante_o_item_atual(self):
        jobs = [_job(URL_A), _job(URL_B)]
        fila = DownloadQueue(jobs)

        def runner(job, callback=None):
            fila.cancel()  # simula o clique em Cancelar durante o download
            job.status = "cancelled" if job._cancel.is_set() else "done"

        fila._runner = runner
        fila.run()
        assert [j.status for j in jobs] == ["cancelled", "cancelled"]
        assert fila.resumo() == (0, 0, 2)


class TestFilaUI:
    """Testes offscreen da fila; nenhum download real é disparado."""

    def _tab(self):
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        from ui.youtube_tab import YouTubeTab
        tab = YouTubeTab()
        tab.edit_dst.setText(".")
        return tab

    @staticmethod
    def _esperar(tab, timeout: float = 8.0) -> bool:
        from PySide6.QtWidgets import QApplication
        fim = time.time() + timeout
        while time.time() < fim:
            QApplication.processEvents()
            if not tab._running:
                return True
            time.sleep(0.01)
        return False

    def test_cola_varios_links_de_uma_vez(self):
        tab = self._tab()
        tab.edit_url.setText(f"{URL_A}\n{URL_B}\n{URL_C}")
        with mock.patch("ui.youtube_tab.QMessageBox"):
            tab._on_add_clicked()
        assert tab.list_queue.count() == 3
        assert [j.url for j in tab.jobs_queue] == [URL_A, URL_B, URL_C]
        assert tab.edit_url.text() == ""
        assert "3 link" in tab.label_status.text()

    def test_link_invalido_nao_entra(self):
        tab = self._tab()
        tab.edit_url.setText("https://vimeo.com/123")
        with mock.patch("ui.youtube_tab.QMessageBox") as caixa:
            tab._on_add_clicked()
        assert tab.list_queue.count() == 0
        assert caixa.information.called

    def test_duplicados_nao_repetem(self):
        tab = self._tab()
        assert tab._add_url(URL_A) is True
        assert tab._add_url(URL_A) is False
        assert tab.list_queue.count() == 1

    def test_remover_e_limpar(self):
        tab = self._tab()
        for u in (URL_A, URL_B, URL_C):
            tab._add_url(u)
        tab.list_queue.item(1).setSelected(True)
        tab._remove_selected()
        assert [j.url for j in tab.jobs_queue] == [URL_A, URL_C]
        assert tab.list_queue.count() == 2
        tab._clear_queue()
        assert tab.jobs_queue == [] and tab.list_queue.count() == 0

    def test_nao_remove_durante_a_fila(self):
        tab = self._tab()
        tab._add_url(URL_A)
        tab._running = True
        tab._remove_selected()
        assert tab.list_queue.count() == 1

    def test_start_monta_um_job_por_link_com_as_mesmas_opcoes(self):
        tab = self._tab()
        tab.edit_dst.setText("destino")
        tab.combo_quality.setCurrentIndex(
            tab.combo_quality.findData("best"))
        tab.combo_format.setCurrentIndex(
            tab.combo_format.findData("mp4"))
        tab._sync_quality_format()
        tab.chk_subtitles.setChecked(True)
        tab.edit_url.setText(f"{URL_A}\n{URL_B}")
        with mock.patch.object(tab, "_queue_worker", lambda queue: None), \
                mock.patch("ui.youtube_tab.QMessageBox"):
            tab._start()
        assert len(tab._run_jobs) == 2
        assert [j.output_format for j in tab._run_jobs] == ["mp4", "mp4"]
        assert all(j.output_dir == "destino" for j in tab._run_jobs)
        assert all(j.legendas for j in tab._run_jobs)
        assert tab.job is tab._run_jobs[0]

    def test_fila_executa_tudo_e_atualiza_status(self):
        tab = self._tab()
        for u in (URL_A, URL_B):
            tab._add_url(u)

        def runner(job, callback=None):
            callback(50.0, "1 MB/s", "5s", "Baixando...")
            job.downloaded_files = ["arquivo.mp3"]
            job.status = "done"
            callback(100.0, None, None, "Concluído")

        tab._run_job = runner
        with mock.patch("ui.youtube_tab.QMessageBox"):
            tab._start()
            assert self._esperar(tab)
        assert tab.progress.value() == 100
        assert [j.status for j in tab.jobs_queue] == ["done", "done"]
        assert tab.list_queue.item(0).text().startswith("✅")
        assert "2 baixado" in tab.label_status.text()

    def test_erro_em_um_item_segue_para_o_proximo(self):
        tab = self._tab()
        for u in (URL_A, URL_B):
            tab._add_url(u)

        def runner(job, callback=None):
            if job.url == URL_A:
                job.status = "error"
                job.error = "vídeo privado"
            else:
                job.status = "done"

        tab._run_job = runner
        with mock.patch("ui.youtube_tab.QMessageBox") as caixa:
            tab._start()
            assert self._esperar(tab)
        assert [j.status for j in tab.jobs_queue] == ["error", "done"]
        assert tab.list_queue.item(0).text().startswith("✗")
        assert caixa.warning.called
        assert "1 com erro" in tab.label_status.text()

    def test_cancelar_marca_pendentes(self):
        from PySide6.QtWidgets import QApplication
        tab = self._tab()
        for u in (URL_A, URL_B):
            tab._add_url(u)
        liberar = threading.Event()

        def runner(job, callback=None):
            liberar.wait(5)
            job.status = "cancelled" if job._cancel.is_set() else "done"

        tab._run_job = runner
        with mock.patch("ui.youtube_tab.QMessageBox"):
            tab._start()
            for _ in range(200):
                QApplication.processEvents()
                if tab.jobs_queue[0].status == "running":
                    break
                time.sleep(0.01)
            tab._cancel()
            liberar.set()
            assert self._esperar(tab)
        assert [j.status for j in tab.jobs_queue] == ["cancelled", "cancelled"]
        assert "2 cancelado" in tab.label_status.text()

    def test_faixas_por_link_viajam_para_o_job(self):
        tab = self._tab()
        tab._add_url(URL_A)
        tab.chk_playlist.setChecked(True)
        tab._faixas_por_url[URL_A] = [1, 3]
        with mock.patch.object(tab, "_queue_worker", lambda queue: None), \
                mock.patch("ui.youtube_tab.QMessageBox"):
            tab._start()
        assert tab._run_jobs[0].faixas == [1, 3]
        assert tab._run_jobs[0].is_playlist is True
