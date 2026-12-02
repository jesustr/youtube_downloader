from __future__ import annotations

import logging
import re
import shutil
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse


BASE_DIR = Path(__file__).resolve().parent
BIN_DIR = BASE_DIR / "bin"
DOWNLOADS_DIR = BASE_DIR / "downloads"
TEMP_DIR = BASE_DIR / "temp"
LOGS_DIR = BASE_DIR / "logs"

APP_NAME = "YouTube Video İndirici"
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class ValidationError(ValueError):
    """Kullanıcı girdisinin geçersiz olduğunu belirtir."""


class OperationCancelled(RuntimeError):
    """Kullanıcının etkin işlemi iptal ettiğini belirtir."""


def ensure_directories() -> None:
    """Uygulamanın kullandığı yerel klasörleri oluşturur."""
    for directory in (BIN_DIR, DOWNLOADS_DIR, TEMP_DIR, LOGS_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def configure_logging() -> None:
    """UTF-8 kullanan dönen uygulama günlüğünü yapılandırır."""
    ensure_directories()
    root_logger = logging.getLogger()
    if any(getattr(handler, "_youtube_downloader_handler", False) for handler in root_logger.handlers):
        return

    handler = RotatingFileHandler(
        LOGS_DIR / "app.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler._youtube_downloader_handler = True  # type: ignore[attr-defined]
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    )
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)


def parse_time(value: str) -> int:
    """SS, DD:SS veya SS:DD:SS biçimindeki zamanı saniyeye çevirir."""
    text = value.strip()
    if not text:
        raise ValidationError("Zaman alanı boş bırakılamaz.")
    if "," in text:
        raise ValidationError("Zaman değerinde virgül kullanmayın.")
    if not re.fullmatch(r"\d+(?::\d{1,2}){0,2}", text):
        raise ValidationError(
            "Zamanı 90, 01:30 veya 00:01:30 biçimlerinden biriyle girin."
        )

    parts = [int(part) for part in text.split(":")]
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        minutes, seconds = parts
        if seconds >= 60:
            raise ValidationError("Saniye değeri 0 ile 59 arasında olmalıdır.")
        return minutes * 60 + seconds

    hours, minutes, seconds = parts
    if minutes >= 60 or seconds >= 60:
        raise ValidationError("Dakika ve saniye değerleri 0 ile 59 arasında olmalıdır.")
    return hours * 3600 + minutes * 60 + seconds


def format_duration(seconds: int | float | None) -> str:
    """Saniye değerini okunabilir saat biçimine dönüştürür."""
    if seconds is None:
        return "Bilinmiyor"
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def sanitize_filename(filename: str, max_length: int = 180) -> str:
    """Bir dosya adını Windows kurallarına uygun ve güvenli hale getirir."""
    cleaned = INVALID_FILENAME_CHARS.sub("_", filename)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "video"

    stem_candidate = cleaned.split(".", 1)[0].upper()
    if stem_candidate in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned or "video"


def unique_output_path(directory: Path, stem: str, suffix: str) -> Path:
    """Var olan dosyanın üzerine yazmadan benzersiz bir çıktı yolu üretir."""
    directory.mkdir(parents=True, exist_ok=True)
    safe_stem = sanitize_filename(stem)
    normalized_suffix = suffix if suffix.startswith(".") else f".{suffix}"
    candidate = directory / f"{safe_stem}{normalized_suffix}"
    number = 1
    while candidate.exists():
        candidate = directory / f"{safe_stem} ({number}){normalized_suffix}"
        number += 1
    return candidate


def is_supported_youtube_url(value: str) -> bool:
    """Girilen adresin desteklenen bir YouTube alan adına ait olduğunu denetler."""
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
    }


def human_bytes(value: int | float | None) -> str:
    """Bayt miktarını kısa ve okunabilir biçimde gösterir."""
    if value is None:
        return "?"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def has_enough_disk_space(directory: Path, required_bytes: int | None) -> bool:
    """Bilinen tahmini boyut için yeterli boş alan olup olmadığını denetler."""
    if not required_bytes:
        return True
    free = shutil.disk_usage(directory).free
    return free >= int(required_bytes * 1.15)


def friendly_error(error: BaseException) -> str:
    """Teknik hatayı kullanıcıya uygun kısa bir Türkçe mesaja dönüştürür."""
    text = str(error)
    lowered = text.lower()

    if isinstance(error, OperationCancelled):
        return "İşlem kullanıcı tarafından iptal edildi."
    if isinstance(error, PermissionError) or "permission denied" in lowered:
        return "Seçilen klasöre dosya yazma izni yok."
    if "failed to decrypt with dpapi" in lowered or "failed to load cookies" in lowered:
        return (
            "Edge/Chrome çerezleri Windows tarafından çözülemedi (DPAPI). "
            "Tarayıcı oturumu yerine Get cookies.txt LOCALLY ile dışa aktarılmış "
            "geçerli bir cookies.txt dosyası seçin. Edge/Chrome seçimini kullanmayın."
        )
    if (
        getattr(error, "errno", None) == 28
        or getattr(error, "winerror", None) == 112
        or "no space left" in lowered
        or "not enough space" in lowered
    ):
        return "Diskte yeterli boş alan yok."
    if "private video" in lowered or "private" in lowered and "video" in lowered:
        return "Bu video özel; erişim izni olmadan indirilemez."
    if "sign in to confirm" in lowered and "bot" in lowered:
        return (
            "YouTube bot doğrulaması istedi. cookies.txt seçiliyse uygulama "
            "aynı gömülü istemciyle oturumu kullanır. Hâlâ olmazsa normal "
            "Chrome penceresinden Get cookies.txt LOCALLY ile yeni dosya seçin."
        )
    if "the page needs to be reloaded" in lowered:
        return (
            "YouTube oturumu geçersiz veya bu istemciyle uyumsuz. "
            "Normal Chrome penceresinden cookies.txt dosyasını yeniden dışa aktarın."
        )
    if "cookies-from-browser" in lowered or "cookies for the authentication" in lowered:
        return (
            "YouTube oturum bilgisi gerekiyor. Tarayıcı oturumu veya "
            "cookies.txt ayarlayın; ardından yt-dlp'yi güncelleyin."
        )
    if "age-restricted" in lowered or "sign in to confirm your age" in lowered:
        return "Video yaş kısıtlamalı ve oturum bilgisi olmadan erişilemiyor."
    if "not available in your country" in lowered or "geo" in lowered:
        return "Video bulunduğunuz bölgede kullanılamıyor."
    if "unsupported url" in lowered or "invalid url" in lowered:
        return "Geçersiz veya desteklenmeyen bir YouTube bağlantısı."
    if "requested format is not available" in lowered or "format" in lowered and "not available" in lowered:
        return "Seçilen kaliteye uygun bir video formatı bulunamadı."
    if "http error 403" in lowered or "403: forbidden" in lowered:
        return (
            "YouTube medya erişimini reddetti (HTTP 403). Uygulama gömülü "
            "istemciyle çerez kullanmadan yeniden denenecek şekilde güncellendi; "
            "uygulamayı kapatıp run.bat ile tekrar açın."
        )
    if isinstance(error, TimeoutError) or "zaman aşımı" in lowered or "getaddrinfo" in lowered or "11001" in lowered:
        return (
            "YouTube adresine ulaşılamadı. İnternet bağlantısını, VPN'i ve DNS "
            "ayarlarını kontrol edin; ardından tekrar deneyin."
        )
    if "unable to download webpage" in lowered or "network" in lowered or "timed out" in lowered:
        return "İnternet bağlantısı kurulamadı. Bağlantınızı kontrol edin."
    if "video unavailable" in lowered or "not found" in lowered:
        return "Video bulunamadı veya artık kullanılamıyor."
    return "İşlem başarısız oldu. Teknik ayrıntılar logs/app.log dosyasına yazıldı."
