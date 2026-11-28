"""Converter universal — conversor de mídia nativo e offline + YouTube."""

from . import presets
from .ffmpeg_core import (
    ConversionJob, find_ffmpeg, run_conversion, validar_conversao,
)
from .presets import classificar_entrada
from .download_queue import DownloadQueue
from .youtube import (
    YouTubeJob,
    _faixas_para_string,
    extrair_urls,
    is_audio_only_quality,
    is_youtube_url,
    listar_playlist,
    preview_video,
    run_download,
    VIDEO_QUALITIES,
)

__all__ = [
    "presets", "ConversionJob", "find_ffmpeg", "run_conversion",
    "validar_conversao", "classificar_entrada",
    "YouTubeJob", "is_youtube_url", "run_download", "VIDEO_QUALITIES",
    "preview_video", "listar_playlist", "_faixas_para_string",
    "is_audio_only_quality", "extrair_urls", "DownloadQueue",
]
__version__ = "1.4.3"
