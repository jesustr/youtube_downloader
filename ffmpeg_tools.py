from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable

from utils import BIN_DIR, OperationCancelled


LOGGER = logging.getLogger(__name__)
ProgressCallback = Callable[[float, str], None]


def find_ffmpeg() -> Path | None:
    """Proje içindeki veya PATH üzerindeki FFmpeg çalıştırılabilirini bulur."""
    bundled = BIN_DIR / "ffmpeg.exe"
    if bundled.is_file():
        return bundled
    discovered = shutil.which("ffmpeg")
    return Path(discovered) if discovered else None


def verify_ffmpeg(ffmpeg_path: Path | None) -> bool:
    """FFmpeg çalıştırılabilirinin gerçekten başlatılabildiğini denetler."""
    if not ffmpeg_path:
        return False
    try:
        completed = subprocess.run(
            [str(ffmpeg_path), "-version"],
            check=False,
            capture_output=True,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        LOGGER.exception("FFmpeg doğrulanamadı: %s", ffmpeg_path)
        return False


class FFmpegRunner:
    """FFmpeg kesme sürecini ilerleme ve iptal desteğiyle yönetir."""

    def __init__(self, ffmpeg_path: Path, cancel_event: threading.Event) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.cancel_event = cancel_event
        self._process: subprocess.Popen[str] | None = None
        self._process_lock = threading.Lock()

    def cut(
        self,
        source: Path,
        destination: Path,
        start_seconds: int,
        end_seconds: int,
        mode: str,
        audio_only: bool,
        progress_callback: ProgressCallback,
    ) -> None:
        """Kaynak dosyadan belirtilen aralığı hızlı veya hassas biçimde keser."""
        duration = end_seconds - start_seconds
        if duration <= 0:
            raise ValueError("Kesim süresi sıfırdan büyük olmalıdır.")

        command = [
            str(self.ffmpeg_path),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            str(start_seconds),
            "-i",
            str(source),
            "-t",
            str(duration),
        ]

        if audio_only:
            command.extend(["-vn"])
            if mode == "fast":
                command.extend(["-c:a", "copy"])
            else:
                command.extend(["-c:a", "libmp3lame", "-q:a", "2"])
        else:
            command.extend(["-map", "0:v:0?", "-map", "0:a:0?"])
            if mode == "fast":
                command.extend(
                    ["-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart"]
                )
            else:
                command.extend(
                    [
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "20",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-movflags",
                        "+faststart",
                    ]
                )

        command.append(str(destination))
        self._run(command, duration, "Kesiliyor", progress_callback)

    def cut_section(
        self,
        video_source: Path | None,
        audio_source: Path,
        destination: Path,
        start_seconds: int,
        end_seconds: int,
        mode: str,
        progress_callback: ProgressCallback,
    ) -> None:
        """Kısmi indirilmiş akışlardan (özgün zaman damgalarıyla) aralığı keser.

        Kısmi dosyalar videonun gerçek zaman damgalarını taşır; bu yüzden
        ``-seek_timestamp 1`` ile mutlak zamana gidilir ve ses/görüntü aynı
        noktadan başlatılır. ``video_source`` yoksa çıktı MP3 olur.
        """
        duration = end_seconds - start_seconds
        if duration <= 0:
            raise ValueError("Kesim süresi sıfırdan büyük olmalıdır.")

        command = [str(self.ffmpeg_path), "-hide_banner", "-loglevel", "error", "-y"]
        sources = [audio_source] if video_source is None else [video_source, audio_source]
        for source in sources:
            command.extend(
                ["-seek_timestamp", "1", "-ss", str(start_seconds), "-i", str(source)]
            )
        command.extend(["-t", str(duration)])

        if video_source is None:
            command.extend(["-vn", "-c:a", "libmp3lame", "-q:a", "2"])
        else:
            command.extend(["-map", "0:v:0", "-map", "1:a:0"])
            if mode == "fast":
                command.extend(
                    ["-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart"]
                )
            else:
                command.extend(
                    [
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "20",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-movflags",
                        "+faststart",
                    ]
                )

        command.append(str(destination))
        self._run(command, duration, "Kesiliyor", progress_callback)

    def merge(
        self,
        video_source: Path,
        audio_source: Path,
        destination: Path,
        duration: int,
        progress_callback: ProgressCallback,
    ) -> None:
        """Ayrı video ve ses akışlarını izlenen bir MP4 sürecinde birleştirir."""
        command = [
            str(self.ffmpeg_path),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video_source),
            "-i",
            str(audio_source),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0?",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(destination),
        ]
        try:
            self._run(command, duration, "Birleştiriliyor", progress_callback)
        except OperationCancelled:
            raise
        except RuntimeError:
            LOGGER.warning(
                "Video codec'i MP4'e kopyalanamadı; H.264 yeniden kodlama deneniyor."
            )
            destination.unlink(missing_ok=True)
            fallback = [
                str(self.ffmpeg_path),
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(video_source),
                "-i",
                str(audio_source),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(destination),
            ]
            self._run(fallback, duration, "Uyumlu MP4 oluşturuluyor", progress_callback)

    def convert_to_mp3(
        self,
        source: Path,
        destination: Path,
        duration: int,
        progress_callback: ProgressCallback,
    ) -> None:
        """Bir ses akışını izlenen FFmpeg süreciyle MP3'e dönüştürür."""
        command = [
            str(self.ffmpeg_path),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            str(destination),
        ]
        self._run(command, duration, "MP3'e dönüştürülüyor", progress_callback)

    def _run(
        self,
        command: list[str],
        duration: int,
        phase: str,
        progress_callback: ProgressCallback,
    ) -> None:
        """Ortak FFmpeg komutunu ilerleme kanalı ve iptal desteğiyle çalıştırır."""
        command = [
            *command[:-1],
            "-progress",
            "pipe:1",
            "-nostats",
            command[-1],
        ]
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        LOGGER.info("FFmpeg işlemi başlatılıyor: %s", command)

        with self._process_lock:
            if self.cancel_event.is_set():
                raise OperationCancelled("FFmpeg işlemi başlamadan iptal edildi.")
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creation_flags,
            )
            self._process = process
        if self.cancel_event.is_set():
            self.stop()
            raise OperationCancelled("FFmpeg işlemi iptal edildi.")

        error_lines: list[str] = []
        try:
            if process.stdout is None:
                raise RuntimeError("FFmpeg ilerleme kanalı açılamadı.")

            for raw_line in process.stdout:
                if self.cancel_event.is_set():
                    self.stop()
                    raise OperationCancelled("FFmpeg işlemi iptal edildi.")

                key, separator, value = raw_line.strip().partition("=")
                if not separator:
                    if raw_line.strip():
                        error_lines.append(raw_line.strip())
                    continue
                if key in {"out_time_us", "out_time_ms"}:
                    try:
                        elapsed_seconds = int(value) / 1_000_000
                    except ValueError:
                        continue
                    percent = min(100.0, elapsed_seconds / duration * 100)
                    progress_callback(percent, f"{phase}: %{percent:.1f}")

            return_code = process.wait()
            if self.cancel_event.is_set():
                raise OperationCancelled("FFmpeg işlemi iptal edildi.")
            if return_code != 0:
                details = "\n".join(error_lines[-20:])
                raise RuntimeError(f"FFmpeg işlem hatası: {details or return_code}")
            progress_callback(100.0, f"{phase} tamamlandı.")
        finally:
            with self._process_lock:
                self._process = None

    def stop(self) -> None:
        """Çalışan FFmpeg sürecini Windows'ta alt süreçleriyle birlikte durdurur."""
        with self._process_lock:
            process = self._process
        if process is None or process.poll() is not None:
            return

        LOGGER.info("FFmpeg süreci durduruluyor (PID=%s)", process.pid)
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                process.terminate()
                process.wait(timeout=3)
        except (OSError, subprocess.SubprocessError):
            LOGGER.exception("FFmpeg normal biçimde durdurulamadı.")
            try:
                process.kill()
            except OSError:
                pass
