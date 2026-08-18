from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yt_dlp

from ffmpeg_tools import FFmpegRunner
from utils import (
    OperationCancelled,
    TEMP_DIR,
    ValidationError,
    human_bytes,
    is_supported_youtube_url,
    sanitize_filename,
    unique_output_path,
)
from ytdlp_config import (
    apply_auth_to_options,
    apply_javascript_options,
    require_javascript_runtime,
)


LOGGER = logging.getLogger(__name__)
EventCallback = Callable[[str, dict[str, Any]], None]


@dataclass(frozen=True)
class VideoInfo:
    title: str
    duration: int
    webpage_url: str


@dataclass(frozen=True)
class DownloadRequest:
    url: str
    title: str
    video_duration: int
    quality: str
    output_directory: Path
    range_enabled: bool
    start_seconds: int = 0
    end_seconds: int = 0
    cut_mode: str = "fast"


class DownloadTaskError(RuntimeError):
    """Başarısız işleme ait korunmuş geçici klasörü taşır."""

    def __init__(self, original: BaseException, temp_directory: Path) -> None:
        super().__init__(str(original))
        self.original = original
        self.temp_directory = temp_directory


class _YtdlpLogger:
    def debug(self, message: str) -> None:
        if message.startswith("[debug]"):
            LOGGER.debug(message)

    def info(self, message: str) -> None:
        LOGGER.info("yt-dlp: %s", message)

    def warning(self, message: str) -> None:
        LOGGER.warning("yt-dlp: %s", message)

    def error(self, message: str) -> None:
        LOGGER.error("yt-dlp: %s", message)


def fetch_video_info(url: str) -> VideoInfo:
    """FFmpeg gerektirmeden videonun başlık ve süre bilgisini getirir."""
    if not is_supported_youtube_url(url):
        raise ValidationError("Geçerli bir YouTube video bağlantısı girin.")
    require_javascript_runtime()
    options: dict[str, Any] = {
        "quiet": True,
        "no_warnings": False,
        "noplaylist": True,
        "skip_download": True,
        "logger": _YtdlpLogger(),
        "socket_timeout": 20,
        "retries": 3,
    }
    options.update(apply_auth_to_options())
    options.update(apply_javascript_options())
    with yt_dlp.YoutubeDL(options) as ydl:
        data = ydl.extract_info(url.strip(), download=False)
    if not data:
        raise RuntimeError("Video bilgileri alınamadı.")
    if data.get("_type") == "playlist":
        raise ValidationError("Oynatma listesi değil, tek bir video bağlantısı girin.")
    duration = data.get("duration")
    if duration is None:
        raise RuntimeError("Videonun süresi belirlenemedi.")
    return VideoInfo(
        title=str(data.get("title") or "video"),
        duration=int(duration),
        webpage_url=str(data.get("webpage_url") or url),
    )


class DownloaderService:
    """yt-dlp indirmelerini ve sonraki FFmpeg kesimini yönetir."""

    def __init__(self, ffmpeg_path: Path, event_callback: EventCallback) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.event_callback = event_callback
        self.cancel_event = threading.Event()
        self.ffmpeg_runner = FFmpegRunner(ffmpeg_path, self.cancel_event)
        self._operation_lock = threading.Lock()
        self._progress_base = 0.0
        self._progress_span = 100.0

    @property
    def active(self) -> bool:
        return self._operation_lock.locked()

    def cancel(self) -> None:
        """Etkin yt-dlp hook'unu ve FFmpeg alt sürecini durdurur."""
        self.cancel_event.set()
        self.ffmpeg_runner.stop()

    def prepare_operation(self) -> None:
        """Worker başlatılmadan önce yeni işin iptal belirtecini hazırlar."""
        self.cancel_event.clear()

    def fetch_info(self, url: str) -> VideoInfo:
        """Videoyu indirmeden temel başlık ve süre bilgisini getirir."""
        return fetch_video_info(url)

    def download(self, request: DownloadRequest) -> Path:
        """İndirme işini çalıştırır ve tamamlanan çıktı yolunu döndürür."""
        require_javascript_runtime()
        if not self._operation_lock.acquire(blocking=False):
            raise RuntimeError("Aynı anda yalnızca bir indirme işlemi çalıştırılabilir.")

        temporary_directory: Path | None = None
        result: Path | None = None
        succeeded = False
        cancelled = False
        try:
            self._raise_if_cancelled()
            temporary_directory = Path(
                tempfile.mkdtemp(prefix="islem_", dir=str(TEMP_DIR))
            )
            self._emit("status", text="Video akışları indiriliyor...")
            source = self._prepare_media(request, temporary_directory)
            self._raise_if_cancelled()

            suffix = ".mp3" if request.quality == "mp3" else ".mp4"
            output_stem = request.title
            if request.range_enabled:
                output_stem += f" [{request.start_seconds}-{request.end_seconds}]"
            destination = unique_output_path(
                request.output_directory, output_stem, suffix
            )

            if request.range_enabled:
                mode_text = "hızlı" if request.cut_mode == "fast" else "hassas"
                self._emit("status", text=f"FFmpeg ile {mode_text} kesim yapılıyor...")
                cut_output = temporary_directory / f"cut{suffix}"
                self.ffmpeg_runner.cut(
                    source=source,
                    destination=cut_output,
                    start_seconds=request.start_seconds,
                    end_seconds=request.end_seconds,
                    mode=request.cut_mode,
                    audio_only=request.quality == "mp3",
                    progress_callback=self._stage_callback(75.0, 20.0),
                )
                ready_source = cut_output
            else:
                ready_source = source

            self._raise_if_cancelled()
            self._emit("status", text="Dosya çıktı klasörüne aktarılıyor...")
            destination = self._copy_to_destination(ready_source, destination)
            succeeded = True
            result = destination
            self._emit("progress", percent=100.0, detail="İşlem tamamlandı.")
        except BaseException as error:
            if self.cancel_event.is_set() or isinstance(error, OperationCancelled):
                cancelled = True
                raise OperationCancelled("İndirme kullanıcı tarafından iptal edildi.") from error
            LOGGER.exception("İndirme görevi başarısız oldu.")
            if temporary_directory is None:
                raise
            raise DownloadTaskError(error, temporary_directory) from error
        finally:
            if temporary_directory is not None and (succeeded or cancelled):
                shutil.rmtree(temporary_directory, ignore_errors=True)
            self._operation_lock.release()

        if result is None:
            raise RuntimeError("İndirme sonucu oluşturulamadı.")
        self._emit("complete", path=str(result))
        return result

    def _prepare_media(
        self, request: DownloadRequest, temporary_directory: Path
    ) -> Path:
        duration = max(1, request.video_duration)
        if request.quality == "mp3":
            audio = self._download_stream(
                request.url,
                "bestaudio/best",
                temporary_directory,
                "audio",
                0.0,
                60.0,
            )
            converted = temporary_directory / "source.mp3"
            self._emit("status", text="Ses MP3 biçimine dönüştürülüyor...")
            self.ffmpeg_runner.convert_to_mp3(
                audio,
                converted,
                duration,
                self._stage_callback(60.0, 15.0),
            )
            return converted

        video = self._download_stream(
            request.url,
            self._video_format_selector(request.quality),
            temporary_directory,
            "video",
            0.0,
            45.0,
        )
        audio = self._download_stream(
            request.url,
            "bestaudio/best",
            temporary_directory,
            "audio",
            45.0,
            25.0,
        )
        merged = temporary_directory / "source.mp4"
        self._emit("status", text="Video ve ses FFmpeg ile birleştiriliyor...")
        self.ffmpeg_runner.merge(
            video,
            audio,
            merged,
            duration,
            self._stage_callback(70.0, 5.0),
        )
        return merged

    def _download_stream(
        self,
        url: str,
        format_selector: str,
        temporary_directory: Path,
        prefix: str,
        progress_base: float,
        progress_span: float,
    ) -> Path:
        output_template = str(temporary_directory / f"{prefix}.%(ext)s")
        options = self._base_options()
        options.update(
            {
                "format": format_selector,
                "outtmpl": output_template,
                "progress_hooks": [self._progress_hook],
                "overwrites": False,
                "continuedl": True,
            }
        )
        self._progress_base = progress_base
        self._progress_span = progress_span

        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])
        except yt_dlp.utils.DownloadError:
            self._raise_if_cancelled()
            raise

        self._raise_if_cancelled()
        candidates = [
            path
            for path in temporary_directory.iterdir()
            if path.is_file()
            and path.stem == prefix
            and path.suffix.lower() not in {".part", ".ytdl", ".temp"}
        ]
        if not candidates:
            raise RuntimeError("İndirilen çıktı dosyası bulunamadı.")
        return max(candidates, key=lambda path: path.stat().st_size)

    def _base_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": False,
            "noplaylist": True,
            "logger": _YtdlpLogger(),
            "ffmpeg_location": str(self.ffmpeg_path),
            "windowsfilenames": True,
            "socket_timeout": 20,
            "retries": 3,
            "fragment_retries": 3,
        }
        options.update(apply_auth_to_options())
        options.update(apply_javascript_options())
        return options

    @staticmethod
    def _video_format_selector(quality: str) -> str:
        if quality == "best":
            return "bestvideo/best"
        if quality in {"1080", "720", "480"}:
            return (
                f"bestvideo[height<={quality}]/"
                f"best[height<={quality}]"
            )
        raise ValidationError("Bilinmeyen kalite seçimi.")

    def _progress_hook(self, data: dict[str, Any]) -> None:
        self._raise_if_cancelled()
        status = data.get("status")
        if status == "downloading":
            downloaded = int(data.get("downloaded_bytes") or 0)
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            stream_percent = downloaded / total * 100 if total else 0.0
            percent = self._progress_base + stream_percent / 100 * self._progress_span
            speed = data.get("speed")
            eta = data.get("eta")
            speed_text = f"{human_bytes(speed)}/sn" if speed else "?"
            eta_text = f"{int(eta)} sn" if eta is not None else "?"
            detail = (
                f"{human_bytes(downloaded)} / {human_bytes(total)}  |  "
                f"Hız: {speed_text}  |  Kalan: {eta_text}"
            )
            self._emit("progress", percent=percent, detail=detail)
        elif status == "finished":
            self._emit("status", text="İndirme tamamlandı; dosyalar işleniyor...")

    def _stage_callback(
        self, base: float, span: float
    ) -> Callable[[float, str], None]:
        def callback(percent: float, detail: str) -> None:
            overall = base + percent / 100 * span
            self._emit("progress", percent=overall, detail=detail)

        return callback

    def _copy_to_destination(self, source: Path, destination: Path) -> Path:
        """Dosyayı iptal denetimli kopyalar ve başarıda atomik olarak yayımlar."""
        original_stem = destination.stem
        while True:
            try:
                destination.touch(exist_ok=False)
                break
            except FileExistsError:
                destination = unique_output_path(
                    destination.parent, original_stem, destination.suffix
                )

        partial = destination.with_name(f".{destination.name}.part")
        copied = 0
        total = max(1, source.stat().st_size)
        published = False
        try:
            partial.unlink(missing_ok=True)
            with source.open("rb") as input_file, partial.open("xb") as output_file:
                while True:
                    self._raise_if_cancelled()
                    chunk = input_file.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    output_file.write(chunk)
                    copied += len(chunk)
                    percent = 95.0 + copied / total * 5.0
                    self._emit(
                        "progress",
                        percent=min(99.9, percent),
                        detail=f"Çıktıya aktarılıyor: {human_bytes(copied)} / {human_bytes(total)}",
                    )
            self._raise_if_cancelled()
            os.replace(partial, destination)
            published = True
            return destination
        finally:
            if partial.exists():
                partial.unlink(missing_ok=True)
            if not published and destination.exists():
                destination.unlink(missing_ok=True)

    def _raise_if_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise OperationCancelled("İşlem iptal edildi.")

    def _emit(self, event_name: str, **payload: Any) -> None:
        self.event_callback(event_name, payload)
