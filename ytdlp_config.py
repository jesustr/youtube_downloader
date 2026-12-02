from __future__ import annotations

import json
import logging
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from utils import BASE_DIR, ValidationError


LOGGER = logging.getLogger(__name__)
CONFIG_PATH = BASE_DIR / "config.json"

BROWSER_CHOICES: dict[str, str] = {
    "Kullanma": "",
    "Chrome": "chrome",
    "Microsoft Edge": "edge",
    "Firefox": "firefox",
    "Brave": "brave",
}
BROWSER_LABEL_BY_ID = {value: label for label, value in BROWSER_CHOICES.items()}


@dataclass
class YtdlpAuthConfig:
    """yt-dlp için isteğe bağlı tarayıcı veya cookies.txt ayarları."""

    browser: str = ""
    cookie_file: str = ""


_config = YtdlpAuthConfig()


def get_auth_config() -> YtdlpAuthConfig:
    return _config


def set_auth_config(config: YtdlpAuthConfig) -> None:
    global _config
    _config = config


def load_auth_config() -> YtdlpAuthConfig:
    """Diskteki config.json dosyasından oturum ayarlarını yükler."""
    if not CONFIG_PATH.is_file():
        return YtdlpAuthConfig()
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        config = YtdlpAuthConfig(
            browser=str(raw.get("browser") or ""),
            cookie_file=str(raw.get("cookie_file") or ""),
        )
        set_auth_config(config)
        return config
    except (OSError, json.JSONDecodeError, TypeError):
        LOGGER.exception("config.json okunamadı.")
        return YtdlpAuthConfig()


def save_auth_config(config: YtdlpAuthConfig | None = None) -> None:
    """Oturum ayarlarını config.json dosyasına yazar."""
    config = config or get_auth_config()
    set_auth_config(config)
    try:
        CONFIG_PATH.write_text(
            json.dumps(asdict(config), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        LOGGER.exception("config.json yazılamadı.")


def has_auth_config(config: YtdlpAuthConfig | None = None) -> bool:
    """Kullanılabilecek bir çerez dosyası veya tarayıcı seçimi olup olmadığını döndürür."""
    config = config or get_auth_config()
    cookie_path = Path(config.cookie_file).expanduser() if config.cookie_file else None
    return bool((cookie_path and cookie_path.is_file()) or (config.browser or "").strip())


def session_cookie_path() -> Path:
    return BASE_DIR / "cookies" / "session.txt"


def prepare_session_cookie_file(source: Path) -> Path:
    """Kullanıcı çerezini uygulamanın güncelleyebileceği yerel kopyaya taşır."""
    destination = session_cookie_path()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if (
        not destination.is_file()
        or (
            source.resolve() != destination.resolve()
            and source.stat().st_mtime > destination.stat().st_mtime + 1
        )
    ):
        shutil.copy2(source, destination)
    return destination


# android_vr varsayılan istemcisi GVS 403 veriyor; web_embedded çerezsiz çalışır.
# Çerezliyken default/tv_downgraded "page needs to be reloaded" üretir.
PRIMARY_PLAYER_CLIENTS = ["web_embedded"]
ANONYMOUS_FALLBACK_CLIENTS = ["web_safari"]
AUTH_PLAYER_CLIENTS = ["web_embedded", "web_safari"]
# yt-dlp'nin kendi güncel istemci seti; SABR yüksek kalite akışları sakladığında
# genellikle tam format listesini döndürür. Çerezsiz kullanılır.
DEFAULT_CLIENTS = ["default"]


def youtube_client_extractor_args(clients: list[str] | None = None) -> dict[str, Any]:
    """403 üreten android_vr / web_creator istemcilerini kullanmaz."""
    return {
        "extractor_args": {
            "youtube": {
                "player_client": list(clients or PRIMARY_PLAYER_CLIENTS),
            }
        }
    }


def apply_auth_to_options(
    config: YtdlpAuthConfig | None = None,
    clients: list[str] | None = None,
) -> dict[str, Any]:
    """yt-dlp seçeneklerine çerez veya tarayıcı oturumu ekler."""
    config = config or get_auth_config()
    options: dict[str, Any] = youtube_client_extractor_args(clients)

    cookie_path = Path(config.cookie_file).expanduser() if config.cookie_file else None
    if cookie_path and cookie_path.is_file():
        validate_cookie_file(cookie_path)
        options["cookiefile"] = str(prepare_session_cookie_file(cookie_path))
        return options

    browser = (config.browser or "").strip().lower()
    if browser:
        options["cookiesfrombrowser"] = (browser,)
        return options

    return options


def validate_cookie_file(cookie_path: Path) -> None:
    """Netscape dosyasında gerçek YouTube giriş çerezlerinin bulunduğunu denetler."""
    try:
        lines = cookie_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        raise ValidationError("Seçilen cookies.txt dosyası okunamadı.") from error

    cookie_names: set[str] = set()
    valid_rows = 0
    for line in lines:
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        columns = line.split("\t")
        if len(columns) < 7:
            continue
        valid_rows += 1
        cookie_names.add(columns[5])

    if valid_rows == 0:
        raise ValidationError(
            "Seçilen dosya Netscape biçiminde geçerli bir cookies.txt değil."
        )

    # Yalnızca 3P çerezleri, normal YouTube giriş oturumunu her zaman doğrulamaz.
    primary_auth_names = {
        "SID",
        "HSID",
        "SSID",
        "APISID",
        "SAPISID",
        "__Secure-1PSID",
        "__Secure-1PAPISID",
    }
    if not cookie_names.intersection(primary_auth_names):
        raise ValidationError(
            "cookies.txt içinde normal YouTube giriş çerezleri eksik. "
            "Normal Chrome penceresinde YouTube'a giriş yapın. Get cookies.txt LOCALLY "
            "uzantısına youtube.com erişimi verip tüm YouTube çerezlerini yeniden "
            "dışa aktarın ve yeni dosyayı seçin."
        )


def find_javascript_runtime() -> tuple[str, str] | None:
    """Proje içindeki veya PATH üzerindeki desteklenen JS çalışma zamanını bulur."""
    bundled_deno = BASE_DIR / "bin" / "deno.exe"
    if bundled_deno.is_file():
        return "deno", str(bundled_deno)

    for name in ("deno", "node", "bun", "quickjs"):
        executable = shutil.which(name)
        if executable:
            return name, executable
    return None


def apply_javascript_options() -> dict[str, Any]:
    """YouTube EJS challenge çözücüsü için yt-dlp seçeneklerini üretir."""
    runtime = find_javascript_runtime()
    if runtime is None:
        return {}
    name, executable = runtime
    return {
        "js_runtimes": {name: {"path": executable}},
        "remote_components": ["ejs:github"],
    }


def require_javascript_runtime() -> None:
    """Yeni YouTube doğrulaması için çalışma zamanı yoksa anlaşılır hata verir."""
    if find_javascript_runtime() is None:
        raise ValidationError(
            "YouTube'un yeni JavaScript doğrulaması için Deno gerekiyor. "
            "install.bat dosyasını yeniden çalıştırın veya Komut İstemi'nde "
            "'winget install DenoLand.Deno' komutunu çalıştırıp uygulamayı yeniden başlatın."
        )
