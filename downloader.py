from __future__ import annotations

import logging
import os
import shutil
import socket
import tempfile
import threading
import time
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yt_dlp

from ffmpeg_tools import FFmpegRunner
from section_fetch import SectionUnavailable, fetch_section, is_supported_format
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
    ANONYMOUS_FALLBACK_CLIENTS,
    DEFAULT_CLIENTS,
    apply_auth_to_options,
    apply_javascript_options,
    has_auth_config,
    PRIMARY_PLAYER_CLIENTS,
    require_javascript_runtime,
    youtube_client_extractor_args,
)


LOGGER = logging.getLogger(__name__)
EventCallback = Callable[[str, dict[str, Any]], None]
StatusCallback = Callable[[str], None]
_EXTRACT_CACHE: dict[str, tuple[dict[str, Any], bool]] = {}
DNS_TIMEOUT_SECONDS = 8.0
EXTRACT_TIMEOUT_SECONDS = 30.0
# Aralık, videonun bu oranından kısaysa yalnızca ilgili bölüm indirilir.
SECTION_MAX_FRACTION = 0.9
COMPAT_QUALITY = "compat"
_NETWORK_ERROR_MARKERS = (
    "getaddrinfo",
    "11001",
    "timed out",
    "timeout",
    "unable to download webpage",
    "unable to download api page",
    "transporterror",
    "failed to resolve",
    "name or service not known",
    "temporary failure in name resolution",
    "zaman aşımı",
    "dns",
)


def store_extract_cache(url: str, data: dict[str, Any], used_auth: bool) -> None:
    """Bilgi getirme sonucunu indirme için saklar; ikinci YouTube oturumunu önler."""
    _EXTRACT_CACHE[url.strip()] = (deepcopy(data), used_auth)


def take_extract_cache(url: str) -> tuple[dict[str, Any] | None, bool]:
    """Saklanan extract sonucunu bir kez alır ve önbellekten siler."""
    cached = _EXTRACT_CACHE.pop(url.strip(), None)
    if cached is None:
        return None, False
    data, used_auth = cached
    return deepcopy(data), used_auth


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


class LowQualityFormatError(RuntimeError):
    """YouTube yüksek kalite akışlarını vermediğinde sessiz düşüşü engeller."""


class SuspectQualityError(LowQualityFormatError):
    """SABR uyarısı var ve seçim istenenden düşük; kesin değil, yeniden denenir."""


class _YtdlpLogger:
    def __init__(self) -> None:
        self.sabr_warning = False

    def debug(self, message: str) -> None:
        if message.startswith("[debug]"):
            LOGGER.debug(message)

    def info(self, message: str) -> None:
        LOGGER.info("yt-dlp: %s", message)

    def warning(self, message: str) -> None:
        if "SABR" in message or "missing a URL" in message:
            self.sabr_warning = True
        LOGGER.warning("yt-dlp: %s", message)

    def error(self, message: str) -> None:
        LOGGER.error("yt-dlp: %s", message)


def _is_network_error(error: BaseException) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _NETWORK_ERROR_MARKERS)


def _call_with_timeout(
    func: Callable[[], Any],
    timeout_seconds: float,
    cancel_event: threading.Event | None = None,
) -> Any:
    """Ağ/DNS takılırsa arayüzün sonsuza kadar beklemesini önler."""
    box: dict[str, Any] = {}

    def worker() -> None:
        try:
            box["result"] = func()
        except BaseException as error:
            box["error"] = error

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout_seconds
    while thread.is_alive():
        if cancel_event is not None and cancel_event.is_set():
            raise OperationCancelled("İşlem iptal edildi.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                "YouTube isteği zaman aşımına uğradı. DNS veya internet bağlantısını kontrol edin."
            )
        thread.join(min(0.2, remaining))
    if "error" in box:
        raise box["error"]
    return box.get("result")


def ensure_youtube_reachable(
    cancel_event: threading.Event | None = None,
) -> None:
    """Windows'ta takılabilen DNS çözümlemesini kısa sürede keser."""

    def resolve() -> None:
        socket.getaddrinfo("www.youtube.com", 443, socket.AF_INET)

    try:
        _call_with_timeout(resolve, DNS_TIMEOUT_SECONDS, cancel_event)
    except TimeoutError as error:
        raise TimeoutError(
            "YouTube adresine ulaşılamadı (DNS zaman aşımı). "
            "İnternet, VPN veya DNS ayarlarını kontrol edin."
        ) from error


def _client_attempts() -> list[tuple[bool, list[str]]]:
    """Önce yt-dlp'nin varsayılan istemcisi, sonra gömülü istemci ve çerezler."""
    attempts: list[tuple[bool, list[str]]] = [
        # Gömülü istemci artık her oturumda SABR'a takılıyor ve gömme kapalı
        # videolarda hiç çalışmıyor; varsayılan set ilk denemede başarılı oluyor.
        (False, DEFAULT_CLIENTS),
        (False, PRIMARY_PLAYER_CLIENTS),
    ]
    if has_auth_config():
        attempts.append((True, PRIMARY_PLAYER_CLIENTS))
    attempts.append((False, ANONYMOUS_FALLBACK_CLIENTS))
    if has_auth_config():
        attempts.append((True, ANONYMOUS_FALLBACK_CLIENTS))
    return attempts


def fetch_video_info(
    url: str,
    cancel_event: threading.Event | None = None,
    status_callback: StatusCallback | None = None,
) -> VideoInfo:
    """FFmpeg gerektirmeden videonun başlık ve süre bilgisini getirir."""
    if not is_supported_youtube_url(url):
        raise ValidationError("Geçerli bir YouTube video bağlantısı girin.")
    require_javascript_runtime()
    LOGGER.info("Video bilgisi isteniyor.")
    if status_callback:
        status_callback("YouTube adresine bağlanılıyor...")
    ensure_youtube_reachable(cancel_event)
    last_error: BaseException | None = None
    data: dict[str, Any] | None = None
    for include_auth, clients in _client_attempts():
        if cancel_event is not None and cancel_event.is_set():
            raise OperationCancelled("İşlem iptal edildi.")
        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": False,
            "noplaylist": True,
            "skip_download": True,
            # Burada yalnızca başlık ve süre gerekir; format eksikliği (SABR)
            # bilgi adımını durdurmamalı, indirme adımı kendi istemcilerini dener.
            "ignore_no_formats_error": True,
            "logger": _YtdlpLogger(),
            "socket_timeout": 15,
            "retries": 1,
            "source_address": "0.0.0.0",
        }
        options.update(youtube_client_extractor_args(clients))
        if include_auth:
            LOGGER.info("Bilgi isteği oturum bilgisiyle yeniden deneniyor.")
            if status_callback:
                status_callback("Oturum bilgisiyle yeniden deneniyor...")
            options.update(apply_auth_to_options(clients=clients))
        elif status_callback:
            status_callback("Video bilgileri alınıyor...")
        options.update(apply_javascript_options())

        def extract(current_options: dict[str, Any] = options) -> dict[str, Any] | None:
            with yt_dlp.YoutubeDL(current_options) as ydl:
                return ydl.extract_info(url.strip(), download=False)

        try:
            data = _call_with_timeout(extract, EXTRACT_TIMEOUT_SECONDS, cancel_event)
            last_error = None
            break
        except TimeoutError:
            raise
        except yt_dlp.utils.DownloadError as error:
            if _is_network_error(error):
                raise
            last_error = error
    if last_error is not None:
        raise last_error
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
            source, already_cut = self._prepare_media(request, temporary_directory)
            self._raise_if_cancelled()

            suffix = ".mp3" if request.quality == "mp3" else ".mp4"
            output_stem = request.title
            if request.range_enabled:
                output_stem += f" [{request.start_seconds}-{request.end_seconds}]"
            destination = unique_output_path(
                request.output_directory, output_stem, suffix
            )

            if request.range_enabled and not already_cut:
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
    ) -> tuple[Path, bool]:
        """(hazır dosya, aralık zaten kesildi mi) döndürür."""
        duration = max(1, request.video_duration)
        if self._section_worthwhile(request):
            section = self._download_section(request, temporary_directory)
            if section is not None:
                return section, True
            self._emit("status", text="Bölüm indirilemedi; videonun tamamı indiriliyor...")

        if request.quality == "mp3":
            audio = self._download_stream(
                request.url,
                "bestaudio/best",
                temporary_directory,
                "source",
                0.0,
                70.0,
            )
            converted = temporary_directory / "source.mp3"
            self._emit("status", text="Ses MP3 biçimine dönüştürülüyor...")
            self.ffmpeg_runner.convert_to_mp3(
                audio,
                converted,
                duration,
                self._stage_callback(70.0, 20.0),
            )
            return converted, False

        self._emit("status", text="Video ve ses tek seferde indiriliyor...")
        source = self._download_stream(
            request.url,
            self._combined_format_selector(request.quality),
            temporary_directory,
            "source",
            0.0,
            90.0,
            merge_output_format="mp4",
            quality_target=request.quality,
        )
        if source.suffix.lower() == ".mp4":
            return source, False

        merged = temporary_directory / "merged.mp4"
        self._emit("status", text="Video MP4 biçimine dönüştürülüyor...")
        self.ffmpeg_runner.merge(
            source,
            source,
            merged,
            duration,
            self._stage_callback(90.0, 5.0),
        )
        return merged, False

    @staticmethod
    def _section_worthwhile(request: DownloadRequest) -> bool:
        """Aralık videonun belirgin biçimde kısa bir bölümüyse True döner."""
        if not request.range_enabled:
            return False
        length = request.end_seconds - request.start_seconds
        return 0 < length < request.video_duration * SECTION_MAX_FRACTION

    def _download_section(
        self, request: DownloadRequest, temporary_directory: Path
    ) -> Path | None:
        """Yalnızca istenen aralığı indirip keser; yapılamazsa None döndürür."""
        audio_only = request.quality == "mp3"
        selector = (
            "bestaudio[ext=m4a][protocol=https]/bestaudio/best"
            if audio_only
            else self._section_format_selector(request.quality)
        )
        start, end = request.start_seconds, request.end_seconds
        parts: list[Path] = []

        def cleanup() -> None:
            for path in temporary_directory.glob("section_*"):
                path.unlink(missing_ok=True)
            parts.clear()

        def work(
            include_auth: bool,
            clients: list[str],
            logger: _YtdlpLogger,
            allow_sabr: bool,
        ) -> bool:
            options = self._base_options(include_auth=include_auth, clients=clients)
            options["logger"] = logger
            options["format"] = selector
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(request.url, download=False)
                if info is None:
                    raise yt_dlp.utils.DownloadError("Video bilgileri alınamadı.")
                if not audio_only:
                    self._check_selected_quality(
                        info, request.quality, logger.sabr_warning, allow_sabr
                    )
                formats = list(info.get("requested_formats") or [info])
                expected = 1 if audio_only else 2
                if len(formats) != expected or not all(
                    is_supported_format(fmt) for fmt in formats
                ):
                    LOGGER.info("Seçilen formatlar bölüm indirmeye uygun değil.")
                    return False

                fraction = min(
                    1.0, (end - start + 15) / max(1, request.video_duration)
                )
                estimate = max(
                    1.0,
                    sum(float(fmt.get("filesize") or 0) for fmt in formats) * fraction,
                )
                done = 0

                def progress(count: int) -> None:
                    nonlocal done
                    done += count
                    percent = min(74.0, done / estimate * 75.0)
                    self._emit(
                        "progress",
                        percent=percent,
                        detail=f"Bölüm indiriliyor: {human_bytes(done)}",
                    )

                self._emit("status", text="Yalnızca seçilen bölüm indiriliyor...")
                for index, fmt in enumerate(formats):
                    part = temporary_directory / f"section_{index}.{fmt.get('ext')}"
                    parts.append(part)
                    fetch_section(
                        ydl, fmt, start, end, part, progress, self._raise_if_cancelled
                    )
            return True

        try:
            if not self._run_with_client_attempts(work, cleanup):
                cleanup()
                return None
            suffix = ".mp3" if audio_only else ".mp4"
            output = temporary_directory / f"cut{suffix}"
            mode_text = "hızlı" if request.cut_mode == "fast" else "hassas"
            self._emit("status", text=f"FFmpeg ile {mode_text} kesim yapılıyor...")
            self.ffmpeg_runner.cut_section(
                video_source=None if audio_only else parts[0],
                audio_source=parts[-1],
                destination=output,
                start_seconds=start,
                end_seconds=end,
                mode=request.cut_mode,
                progress_callback=self._stage_callback(75.0, 20.0),
            )
            for path in parts:
                path.unlink(missing_ok=True)
            return output
        except OperationCancelled:
            raise
        except (SectionUnavailable, RuntimeError, OSError) as error:
            if isinstance(error, LowQualityFormatError):
                raise
            self._raise_if_cancelled()
            LOGGER.warning("Bölüm indirme başarısız; tam indirmeye dönülüyor: %s", error)
            cleanup()
            (temporary_directory / "cut.mp4").unlink(missing_ok=True)
            (temporary_directory / "cut.mp3").unlink(missing_ok=True)
            return None

    def _download_stream(
        self,
        url: str,
        format_selector: str,
        temporary_directory: Path,
        prefix: str,
        progress_base: float,
        progress_span: float,
        merge_output_format: str | None = None,
        quality_target: str | None = None,
    ) -> Path:
        output_template = str(temporary_directory / f"{prefix}.%(ext)s")
        self._progress_base = progress_base
        self._progress_span = progress_span

        def build_options(
            include_auth: bool, clients: list[str], logger: _YtdlpLogger
        ) -> dict[str, Any]:
            options = self._base_options(include_auth=include_auth, clients=clients)
            options["logger"] = logger
            options.update(
                {
                    "format": format_selector,
                    "outtmpl": output_template,
                    "progress_hooks": [self._progress_hook],
                    "overwrites": False,
                    "continuedl": True,
                }
            )
            if merge_output_format:
                options["merge_output_format"] = merge_output_format
            return options

        def work(
            include_auth: bool,
            clients: list[str],
            logger: _YtdlpLogger,
            allow_sabr: bool,
        ) -> bool:
            self._run_ytdlp_download(
                url,
                build_options(include_auth, clients, logger),
                quality_target,
                logger,
                allow_sabr,
            )
            return True

        self._run_with_client_attempts(
            work, lambda: self._remove_stream_files(temporary_directory, prefix)
        )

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

    def _run_with_client_attempts(
        self,
        work: Callable[[bool, list[str], _YtdlpLogger, bool], bool],
        cleanup: Callable[[], None],
    ) -> bool:
        """İşi sırayla farklı istemcilerle dener; düşük kaliteyi kabul etmez."""
        # Gömülü istemci (web_embedded) Aralık 2026 itibarıyla her oturumda
        # SABR'a takılıp "Requested format is not available" veriyor; bu yüzden
        # her indirme boşuna ~4 sn kaybediyordu. Varsayılan set önce denenir.
        attempts: list[tuple[bool, list[str], str]] = [
            (False, DEFAULT_CLIENTS, "Video akışları indiriliyor..."),
            (False, PRIMARY_PLAYER_CLIENTS, "Gömülü istemciyle yeniden deneniyor..."),
            (False, DEFAULT_CLIENTS, "Varsayılan istemciyle yeniden deneniyor..."),
        ]
        if has_auth_config():
            attempts.append(
                (True, PRIMARY_PLAYER_CLIENTS, "Oturum bilgisiyle yeniden deneniyor...")
            )
        attempts.append(
            (False, ANONYMOUS_FALLBACK_CLIENTS, "Yedek istemciyle yeniden deneniyor...")
        )
        if has_auth_config():
            attempts.append(
                (
                    True,
                    ANONYMOUS_FALLBACK_CLIENTS,
                    "Yedek istemci oturum bilgisiyle deneniyor...",
                )
            )

        last_error: BaseException | None = None
        low_quality_seen = False
        only_suspect = True
        for include_auth, clients, status_text in attempts:
            self._raise_if_cancelled()
            if last_error is not None:
                LOGGER.info(status_text)
                self._emit("status", text=status_text)
                cleanup()
            try:
                return work(include_auth, clients, _YtdlpLogger(), False)
            except LowQualityFormatError as error:
                LOGGER.warning("%s (istemci: %s)", error, ",".join(clients))
                low_quality_seen = True
                only_suspect = only_suspect and isinstance(error, SuspectQualityError)
                last_error = error
            except yt_dlp.utils.DownloadError as error:
                last_error = error
        if low_quality_seen and only_suspect:
            # Her istemci aynı yüksekliği verdi; büyük olasılıkla videonun
            # gerçek en yüksek kalitesi bu. Kabul ederek indir.
            LOGGER.info("Tüm istemciler aynı kaliteyi verdi; kabul ediliyor.")
            cleanup()
            return work(False, DEFAULT_CLIENTS, _YtdlpLogger(), True)
        if low_quality_seen:
            raise LowQualityFormatError(
                "YouTube şu anda bu video için yüksek kaliteli akışları vermiyor "
                "(SABR kısıtlaması). Düşük kaliteye sessizce düşmek yerine indirme "
                "durduruldu. Birkaç dakika sonra tekrar deneyin."
            ) from last_error
        assert last_error is not None
        raise last_error

    def _run_ytdlp_download(
        self,
        url: str,
        options: dict[str, Any],
        quality_target: str | None = None,
        logger: _YtdlpLogger | None = None,
        allow_sabr: bool = False,
    ) -> None:
        with yt_dlp.YoutubeDL(options) as ydl:
            if quality_target is None:
                ydl.download([url])
                return
            # Önce formatları al, seçimi denetle; uygunsa indir.
            info = ydl.extract_info(url, download=False)
            if info is None:
                raise yt_dlp.utils.DownloadError("Video bilgileri alınamadı.")
            self._check_selected_quality(
                info,
                quality_target,
                bool(logger and logger.sabr_warning),
                allow_sabr,
            )
            ydl.process_ie_result(info, download=True)

    @staticmethod
    def _check_selected_quality(
        info: dict[str, Any],
        quality: str,
        sabr_warning: bool,
        allow_sabr: bool = False,
    ) -> None:
        """Seçilen format istenen kaliteden düşükse ve akışlar eksikse reddeder."""
        formats = [f for f in info.get("formats") or [] if f.get("url")]
        video_only = [
            f
            for f in formats
            if f.get("vcodec") not in (None, "none")
            and f.get("acodec") in (None, "none")
        ]
        selected = info.get("requested_formats") or [info]
        selected_height = max(int(f.get("height") or 0) for f in selected)
        is_progressive = not info.get("requested_formats")

        cap = 10_000 if quality in {"best", COMPAT_QUALITY} else int(quality)
        if quality == COMPAT_QUALITY:
            pool = [
                f for f in video_only if str(f.get("vcodec") or "").startswith("avc1")
            ]
        else:
            # Seçici mp4'ü tercih ettiği için aynı uzantılı akışlarla karşılaştır.
            selected_ext = selected[0].get("ext")
            pool = [f for f in video_only if f.get("ext") == selected_ext]
        pool = pool or video_only
        available = [int(f.get("height") or 0) for f in pool]
        best_available = max([h for h in available if h <= cap] or [0])

        LOGGER.info(
            "Seçilen format: %s (%sp), en iyi uygun: %sp, SABR uyarısı: %s",
            info.get("format_id"),
            selected_height,
            best_available,
            sabr_warning,
        )
        if not video_only or is_progressive:
            raise LowQualityFormatError(
                f"Yalnızca birleşik düşük kalite format geldi ({selected_height}p)."
            )
        if selected_height < best_available:
            raise LowQualityFormatError(
                f"Seçilen format {selected_height}p, mevcut en iyi {best_available}p."
            )
        # SABR bazı yüksek formatları gizlemiş olabilir; istenen sınıra
        # ulaşılmadıysa (en iyi için 1080p) başka istemciyle denemeye değer.
        if sabr_warning and not allow_sabr and selected_height < min(cap, 1080):
            raise SuspectQualityError(
                f"SABR nedeniyle format listesi eksik olabilir ({selected_height}p)."
            )

    def _base_options(
        self,
        include_auth: bool = False,
        clients: list[str] | None = None,
    ) -> dict[str, Any]:
        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": False,
            "noplaylist": True,
            "logger": _YtdlpLogger(),
            "ffmpeg_location": str(self.ffmpeg_path),
            "windowsfilenames": True,
            "socket_timeout": 15,
            "retries": 3,
            "fragment_retries": 3,
            "source_address": "0.0.0.0",
        }
        options.update(youtube_client_extractor_args(clients))
        if include_auth:
            options.update(apply_auth_to_options(clients=clients))
        options.update(apply_javascript_options())
        return options

    @staticmethod
    def _remove_stream_files(directory: Path, prefix: str) -> None:
        """Başarısız denemenin aynı adlı geçici dosyalarını temizler."""
        for path in directory.glob(f"{prefix}.*"):
            if path.is_file():
                path.unlink(missing_ok=True)

    @staticmethod
    def _combined_format_selector(quality: str) -> str:
        if quality == "best":
            return (
                "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo+bestaudio"
            )
        if quality == COMPAT_QUALITY:
            # Kurgu programları ve eski cihazlar için: H.264 (her zaman SDR,
            # YouTube'da en fazla 1080p) + AAC. Doğrudan https akışı tercih edilir.
            return (
                "bestvideo[vcodec^=avc1][protocol=https]+bestaudio[ext=m4a][protocol=https]/"
                "bestvideo[vcodec^=avc1]+bestaudio[ext=m4a]/"
                "bestvideo[vcodec^=avc1]+bestaudio"
            )
        if quality in {"1080", "720", "480"}:
            # Birleşik (progressive) "best" yedeği bilinçli olarak yok:
            # o yedek SABR durumunda sessizce 360p indiriyordu.
            return (
                f"bestvideo[height<={quality}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={quality}]+bestaudio"
            )
        raise ValidationError("Bilinmeyen kalite seçimi.")

    @classmethod
    def _section_format_selector(cls, quality: str) -> str:
        """Bölüm indirme yalnızca doğrudan https akışlarıyla çalışır.

        Varsayılan istemci bazı videolarda en üstte HLS (m3u8) akışı sunar;
        aynı yükseklikteki https akışı tercih edilmezse bölüm indirme
        gereksizce tam indirmeye düşer.
        """
        combined = cls._combined_format_selector(quality)
        https_first = "/".join(
            "+".join(
                part if "protocol=https" in part else f"{part}[protocol=https]"
                for part in alternative.split("+")
            )
            for alternative in combined.split("/")
        )
        return f"{https_first}/{combined}"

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
