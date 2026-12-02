from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from downloader import (
    DownloadRequest,
    DownloadTaskError,
    DownloaderService,
    VideoInfo,
    fetch_video_info,
)
from ffmpeg_tools import find_ffmpeg, verify_ffmpeg
from ytdlp_config import (
    BROWSER_CHOICES,
    YtdlpAuthConfig,
    load_auth_config,
    save_auth_config,
)
from utils import (
    APP_NAME,
    DOWNLOADS_DIR,
    OperationCancelled,
    ValidationError,
    configure_logging,
    ensure_directories,
    format_duration,
    friendly_error,
    is_supported_youtube_url,
    parse_time,
)


LOGGER = logging.getLogger(__name__)
QUALITY_VALUES = {
    "En iyi kalite": "best",
    "Uyumlu — H.264, HDR'sız (kurgu için)": "compat",
    "1080p": "1080",
    "720p": "720",
    "480p": "480",
    "Sadece ses — MP3": "mp3",
}


class YouTubeDownloaderApp:
    """Tkinter arayüzünü ve arka plan görevlerinin olay kuyruğunu yönetir."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("760x760")
        self.root.minsize(700, 720)

        self.events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self.ffmpeg_path = find_ffmpeg()
        self.ffmpeg_available = verify_ffmpeg(self.ffmpeg_path)
        self.service = (
            DownloaderService(self.ffmpeg_path, self._enqueue_service_event)
            if self.ffmpeg_available and self.ffmpeg_path
            else None
        )
        self.video_info: VideoInfo | None = None
        self.info_url = ""
        self.last_output_directory = DOWNLOADS_DIR
        self.busy = False
        self.download_thread: threading.Thread | None = None
        self.update_process: subprocess.Popen[str] | None = None
        self.update_process_lock = threading.Lock()
        self.closing = False

        self.url_var = tk.StringVar()
        self.title_var = tk.StringVar(value="—")
        self.duration_var = tk.StringVar(value="—")
        self.quality_var = tk.StringVar(value="En iyi kalite")
        self.download_type_var = tk.StringVar(value="full")
        self.start_var = tk.StringVar()
        self.end_var = tk.StringVar()
        self.cut_mode_var = tk.StringVar(value="fast")
        self.output_var = tk.StringVar(value=str(DOWNLOADS_DIR))
        self.percent_var = tk.StringVar(value="%0.0")
        self.status_var = tk.StringVar(value="Hazır.")
        self.detail_var = tk.StringVar(value="İndirme hakkınız olan içerikleri kullanın.")

        auth = load_auth_config()
        self.browser_var = tk.StringVar(value=self._browser_label_for_id(auth.browser))
        self.cookie_file_var = tk.StringVar(value=auth.cookie_file)

        self._build_interface()
        self._set_range_widgets()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._process_events)
        if not self.ffmpeg_available:
            self.root.after(300, self._show_ffmpeg_warning)

    def _build_interface(self) -> None:
        container = ttk.Frame(self.root, padding=16)
        container.pack(fill="both", expand=True)
        container.columnconfigure(1, weight=1)

        ttk.Label(container, text="YouTube video bağlantısı:").grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        self.url_entry = ttk.Entry(container, textvariable=self.url_var)
        self.url_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 8))
        self.info_button = ttk.Button(
            container, text="Video Bilgilerini Getir", command=self._fetch_info
        )
        self.info_button.grid(row=1, column=2, padx=(8, 0), pady=(4, 8))

        auth_frame = ttk.LabelFrame(
            container, text="YouTube oturumu (bot doğrulaması)", padding=10
        )
        auth_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=6)
        auth_frame.columnconfigure(1, weight=1)
        ttk.Label(auth_frame, text="Tarayıcı oturumu:").grid(row=0, column=0, sticky="w")
        self.browser_combo = ttk.Combobox(
            auth_frame,
            textvariable=self.browser_var,
            values=list(BROWSER_CHOICES),
            state="readonly",
            width=22,
        )
        self.browser_combo.grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.browser_combo.bind("<<ComboboxSelected>>", self._on_auth_changed)
        ttk.Button(
            auth_frame, text="cookies.txt seç", command=self._select_cookie_file
        ).grid(row=0, column=2, padx=(8, 0))
        ttk.Label(
            auth_frame,
            textvariable=self.cookie_file_var,
            foreground="#555555",
            wraplength=520,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(
            auth_frame,
            text=(
                "Herkese açık videolar çerez kullanmadan indirilir. cookies.txt yalnızca "
                "gerekirse yedek olarak kullanılır; böylece aynı dosya her videoda "
                "yenilenmek zorunda kalmaz."
            ),
            foreground="#555555",
            wraplength=650,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))

        info_frame = ttk.LabelFrame(container, text="Video bilgileri", padding=10)
        info_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=6)
        info_frame.columnconfigure(1, weight=1)
        ttk.Label(info_frame, text="Başlık:").grid(row=0, column=0, sticky="nw")
        ttk.Label(
            info_frame, textvariable=self.title_var, wraplength=580, justify="left"
        ).grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Label(info_frame, text="Süre:").grid(row=1, column=0, sticky="w", pady=(5, 0))
        ttk.Label(info_frame, textvariable=self.duration_var).grid(
            row=1, column=1, sticky="w", padx=(8, 0), pady=(5, 0)
        )

        options = ttk.Frame(container)
        options.grid(row=4, column=0, columnspan=3, sticky="ew", pady=6)
        options.columnconfigure(1, weight=1)
        ttk.Label(options, text="Kalite:").grid(row=0, column=0, sticky="w")
        self.quality_combo = ttk.Combobox(
            options,
            textvariable=self.quality_var,
            values=list(QUALITY_VALUES),
            state="readonly",
            width=38,
        )
        self.quality_combo.grid(row=0, column=1, sticky="w", padx=(10, 0))

        type_frame = ttk.LabelFrame(container, text="İndirme türü", padding=10)
        type_frame.grid(row=5, column=0, columnspan=3, sticky="ew", pady=6)
        ttk.Radiobutton(
            type_frame,
            text="Videonun tamamını indir",
            variable=self.download_type_var,
            value="full",
            command=self._set_range_widgets,
        ).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(
            type_frame,
            text="Belirli zaman aralığını indir",
            variable=self.download_type_var,
            value="range",
            command=self._set_range_widgets,
        ).grid(row=0, column=1, sticky="w", padx=(24, 0))

        ttk.Label(type_frame, text="Başlangıç:").grid(row=1, column=0, sticky="w", pady=(12, 3))
        ttk.Label(type_frame, text="Bitiş:").grid(row=1, column=1, sticky="w", pady=(12, 3))
        self.start_entry = ttk.Entry(type_frame, textvariable=self.start_var, width=20)
        self.start_entry.grid(row=2, column=0, sticky="w")
        self.end_entry = ttk.Entry(type_frame, textvariable=self.end_var, width=20)
        self.end_entry.grid(row=2, column=1, sticky="w", padx=(24, 0))

        ttk.Label(type_frame, text="Kesim modu:").grid(
            row=3, column=0, sticky="w", pady=(12, 3)
        )
        self.fast_radio = ttk.Radiobutton(
            type_frame,
            text="Hızlı kesim",
            variable=self.cut_mode_var,
            value="fast",
            command=self._update_cut_note,
        )
        self.fast_radio.grid(row=4, column=0, sticky="w")
        self.precise_radio = ttk.Radiobutton(
            type_frame,
            text="Hassas kesim",
            variable=self.cut_mode_var,
            value="precise",
            command=self._update_cut_note,
        )
        self.precise_radio.grid(row=4, column=1, sticky="w", padx=(24, 0))
        self.cut_note = ttk.Label(
            type_frame,
            text="Hızlı kesim yeniden kodlamaz; başlangıç keyframe nedeniyle birkaç saniye sapabilir.",
            foreground="#555555",
            wraplength=650,
        )
        self.cut_note.grid(row=5, column=0, columnspan=2, sticky="w", pady=(7, 0))

        output_frame = ttk.Frame(container)
        output_frame.grid(row=6, column=0, columnspan=3, sticky="ew", pady=8)
        output_frame.columnconfigure(0, weight=1)
        self.output_entry = ttk.Entry(
            output_frame, textvariable=self.output_var, state="readonly"
        )
        self.output_entry.grid(row=0, column=0, sticky="ew")
        self.folder_button = ttk.Button(
            output_frame, text="Çıktı Klasörü Seç", command=self._select_output_directory
        )
        self.folder_button.grid(row=0, column=1, padx=(8, 0))

        action_frame = ttk.Frame(container)
        action_frame.grid(row=7, column=0, columnspan=3, pady=8)
        self.download_button = ttk.Button(
            action_frame, text="İndir", command=self._start_download
        )
        self.download_button.pack(side="left", padx=4)
        self.cancel_button = ttk.Button(
            action_frame, text="İptal", command=self._cancel_download, state="disabled"
        )
        self.cancel_button.pack(side="left", padx=4)
        self.open_button = ttk.Button(
            action_frame,
            text="Çıktı Klasörünü Aç",
            command=self._open_output_directory,
            state="disabled",
        )
        self.open_button.pack(side="left", padx=4)
        self.update_button = ttk.Button(
            action_frame, text="yt-dlp Güncelle", command=self._update_ytdlp
        )
        self.update_button.pack(side="left", padx=4)

        progress_frame = ttk.LabelFrame(container, text="İşlem durumu", padding=10)
        progress_frame.grid(row=8, column=0, columnspan=3, sticky="ew", pady=6)
        progress_frame.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(progress_frame, maximum=100, mode="determinate")
        self.progress.grid(row=0, column=0, sticky="ew")
        ttk.Label(progress_frame, textvariable=self.percent_var, width=8).grid(
            row=0, column=1, padx=(8, 0)
        )
        ttk.Label(progress_frame, textvariable=self.status_var, wraplength=650).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(8, 2)
        )
        ttk.Label(
            progress_frame, textvariable=self.detail_var, foreground="#555555", wraplength=650
        ).grid(row=2, column=0, columnspan=2, sticky="w")

    def _fetch_info(self) -> None:
        url = self.url_var.get().strip()
        if not is_supported_youtube_url(url):
            messagebox.showerror(APP_NAME, "Geçerli bir YouTube video bağlantısı girin.")
            return
        self._set_busy(True, cancellable=self.service is not None)
        self.status_var.set("Video bilgileri alınıyor...")
        self.detail_var.set("YouTube adresine bağlanılıyor...")
        if self.service:
            self.service.prepare_operation()
        threading.Thread(
            target=self._fetch_info_worker, args=(url,), daemon=True
        ).start()

    def _fetch_info_worker(self, url: str) -> None:
        try:
            cancel_event = self.service.cancel_event if self.service else None
            info = fetch_video_info(
                url,
                cancel_event=cancel_event,
                status_callback=lambda text: self.events.put(("status", {"text": text})),
            )
            self.events.put(("video_info", {"info": info, "url": url}))
        except BaseException as error:
            LOGGER.exception("Video bilgisi alınamadı.")
            self.events.put(("error", {"message": friendly_error(error)}))

    def _start_download(self) -> None:
        try:
            request = self._build_request()
        except ValidationError as error:
            messagebox.showerror(APP_NAME, str(error))
            return
        if not self.service:
            self._show_ffmpeg_warning()
            return

        self.progress["value"] = 0
        self.percent_var.set("%0.0")
        self.detail_var.set("İşlem hazırlanıyor...")
        self.open_button.configure(state="disabled")
        self.service.prepare_operation()
        self._set_busy(True, cancellable=True)
        self.download_thread = threading.Thread(
            target=self._download_worker, args=(request,), daemon=True
        )
        self.download_thread.start()

    def _build_request(self) -> DownloadRequest:
        url = self.url_var.get().strip()
        if not is_supported_youtube_url(url):
            raise ValidationError("Geçerli bir YouTube video bağlantısı girin.")
        if not self.video_info or url != self.info_url:
            raise ValidationError("Önce bu bağlantı için video bilgilerini getirin.")

        output_directory = Path(self.output_var.get())
        try:
            output_directory.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise ValidationError("Çıktı klasörü oluşturulamıyor veya yazılamıyor.") from error

        range_enabled = self.download_type_var.get() == "range"
        start_seconds = 0
        end_seconds = self.video_info.duration
        if range_enabled:
            start_seconds = parse_time(self.start_var.get())
            end_seconds = parse_time(self.end_var.get())
            if start_seconds < 0:
                raise ValidationError("Başlangıç zamanı negatif olamaz.")
            if end_seconds <= start_seconds:
                raise ValidationError("Bitiş zamanı başlangıç zamanından büyük olmalıdır.")
            if end_seconds > self.video_info.duration:
                raise ValidationError(
                    f"Bitiş zamanı video süresini ({format_duration(self.video_info.duration)}) aşamaz."
                )

        return DownloadRequest(
            url=url,
            title=self.video_info.title,
            video_duration=self.video_info.duration,
            quality=QUALITY_VALUES[self.quality_var.get()],
            output_directory=output_directory,
            range_enabled=range_enabled,
            start_seconds=start_seconds,
            end_seconds=end_seconds,
            cut_mode=self.cut_mode_var.get(),
        )

    def _download_worker(self, request: DownloadRequest) -> None:
        try:
            assert self.service is not None
            self.service.download(request)
        except OperationCancelled:
            self.events.put(("cancelled", {}))
        except DownloadTaskError as error:
            message = friendly_error(error.original)
            message += f"\n\nGeçici dosyalar inceleme için korundu:\n{error.temp_directory}"
            self.events.put(("error", {"message": message}))
        except BaseException as error:
            LOGGER.exception("Beklenmeyen indirme hatası.")
            self.events.put(("error", {"message": friendly_error(error)}))

    def _cancel_download(self) -> None:
        if self.service and self.busy:
            self.status_var.set("İşlem iptal ediliyor...")
            self.cancel_button.configure(state="disabled")
            self.service.cancel()

    def _enqueue_service_event(self, name: str, payload: dict[str, Any]) -> None:
        self.events.put((name, payload))

    def _process_events(self) -> None:
        try:
            while True:
                event_name, payload = self.events.get_nowait()
                self._handle_event(event_name, payload)
        except queue.Empty:
            pass
        finally:
            self.root.after(100, self._process_events)

    def _handle_event(self, event_name: str, payload: dict[str, Any]) -> None:
        if event_name == "video_info":
            info: VideoInfo = payload["info"]
            self.video_info = info
            self.info_url = payload["url"]
            self.title_var.set(info.title)
            self.duration_var.set(format_duration(info.duration))
            self.end_var.set(format_duration(info.duration))
            self.status_var.set("Video bilgileri hazır.")
            self.detail_var.set("Kalite ve indirme türünü seçebilirsiniz.")
            self._set_busy(False)
        elif event_name == "status":
            self.status_var.set(str(payload.get("text", "")))
        elif event_name == "progress":
            percent = max(0.0, min(100.0, float(payload.get("percent", 0))))
            self.progress["value"] = percent
            self.percent_var.set(f"%{percent:.1f}")
            self.detail_var.set(str(payload.get("detail", "")))
        elif event_name == "complete":
            completed_path = Path(str(payload["path"]))
            self.last_output_directory = completed_path.parent
            self.status_var.set("İndirme başarıyla tamamlandı.")
            self.detail_var.set(str(completed_path))
            self.open_button.configure(state="normal")
            self._set_busy(False)
            messagebox.showinfo(APP_NAME, f"Dosya kaydedildi:\n{completed_path}")
        elif event_name == "cancelled":
            self.status_var.set("İşlem iptal edildi.")
            self.detail_var.set("Yarım kalan geçici dosyalar temizlendi.")
            self._set_busy(False)
            messagebox.showinfo(APP_NAME, "İşlem kullanıcı tarafından iptal edildi.")
        elif event_name == "error":
            self.status_var.set("İşlem başarısız oldu.")
            self.detail_var.set(str(payload.get("message", "")))
            self._set_busy(False)
            messagebox.showerror(APP_NAME, str(payload.get("message", "Bilinmeyen hata.")))
        elif event_name == "update_complete":
            self._set_busy(False)
            output = str(payload.get("output", ""))
            success = bool(payload.get("success"))
            self.status_var.set(
                "yt-dlp güncellendi." if success else "yt-dlp güncellemesi başarısız."
            )
            self._show_update_output(output, success)

    def _set_busy(self, busy: bool, cancellable: bool = False) -> None:
        self.busy = busy
        normal_state = "disabled" if busy else "normal"
        self.info_button.configure(state=normal_state)
        self.download_button.configure(state=normal_state)
        self.folder_button.configure(state=normal_state)
        self.update_button.configure(state=normal_state)
        self.cancel_button.configure(state="normal" if busy and cancellable else "disabled")
        self.url_entry.configure(state=normal_state)
        self.quality_combo.configure(state="disabled" if busy else "readonly")
        self.browser_combo.configure(state="disabled" if busy else "readonly")

    @staticmethod
    def _browser_label_for_id(browser_id: str) -> str:
        for label, value in BROWSER_CHOICES.items():
            if value == browser_id:
                return label
        return "Kullanma"

    def _persist_auth_settings(self) -> None:
        browser_id = BROWSER_CHOICES.get(self.browser_var.get(), "")
        save_auth_config(
            YtdlpAuthConfig(
                browser=browser_id,
                cookie_file=self.cookie_file_var.get().strip(),
            )
        )

    def _on_auth_changed(self, _event: object | None = None) -> None:
        self._persist_auth_settings()

    def _select_cookie_file(self) -> None:
        selected = filedialog.askopenfilename(
            title="cookies.txt dosyasını seçin",
            filetypes=[("Netscape cookies", "cookies.txt"), ("Tüm dosyalar", "*.*")],
        )
        if selected:
            self.cookie_file_var.set(selected)
            self._persist_auth_settings()

    def _set_range_widgets(self) -> None:
        state = "normal" if self.download_type_var.get() == "range" else "disabled"
        self.start_entry.configure(state=state)
        self.end_entry.configure(state=state)
        self.fast_radio.configure(state=state)
        self.precise_radio.configure(state=state)
        self._update_cut_note()

    def _update_cut_note(self) -> None:
        if self.cut_mode_var.get() == "fast":
            text = (
                "Hızlı kesim yeniden kodlamaz; başlangıç keyframe nedeniyle "
                "birkaç saniye sapabilir."
            )
        else:
            text = (
                "Hassas kesim H.264/AAC ile yeniden kodlar; daha uzun sürer "
                "ancak başlangıç ve bitiş noktaları daha doğrudur."
            )
        self.cut_note.configure(text=text)

    def _select_output_directory(self) -> None:
        selected = filedialog.askdirectory(
            title="Çıktı klasörünü seçin", initialdir=self.output_var.get()
        )
        if selected:
            self.output_var.set(selected)

    def _open_output_directory(self) -> None:
        directory = self.last_output_directory
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(directory))  # type: ignore[attr-defined]
        except OSError:
            LOGGER.exception("Çıktı klasörü açılamadı.")
            messagebox.showerror(APP_NAME, "Çıktı klasörü açılamadı.")

    def _update_ytdlp(self) -> None:
        if self.busy:
            return
        self._set_busy(True)
        self.status_var.set("yt-dlp güncelleniyor...")
        self.detail_var.set(f"{sys.executable} -m pip install --upgrade yt-dlp")
        threading.Thread(target=self._update_ytdlp_worker, daemon=True).start()

    def _update_ytdlp_worker(self) -> None:
        command = [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"]
        try:
            with self.update_process_lock:
                if self.closing:
                    return
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
                self.update_process = process
            output, _ = process.communicate()
            output = output or "(Çıktı yok)"
            LOGGER.info("yt-dlp güncelleme çıktısı:\n%s", output)
            self.events.put(
                (
                    "update_complete",
                    {"success": process.returncode == 0, "output": output},
                )
            )
        except BaseException as error:
            LOGGER.exception("yt-dlp güncellenemedi.")
            self.events.put(
                ("update_complete", {"success": False, "output": str(error)})
            )
        finally:
            with self.update_process_lock:
                self.update_process = None

    def _show_update_output(self, output: str, success: bool) -> None:
        window = tk.Toplevel(self.root)
        window.title("yt-dlp Güncelleme Çıktısı")
        window.geometry("700x420")
        text = tk.Text(window, wrap="word", padx=10, pady=10)
        scrollbar = ttk.Scrollbar(window, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        text.insert("1.0", output)
        text.configure(state="disabled")
        messagebox.showinfo(
            APP_NAME,
            "Güncelleme tamamlandı." if success else "Güncelleme başarısız oldu; çıktıyı inceleyin.",
            parent=window,
        )

    def _show_ffmpeg_warning(self) -> None:
        messagebox.showwarning(
            APP_NAME,
            "FFmpeg gereklidir ancak bulunamadı.\n\n"
            "ffmpeg.exe dosyasını proje içindeki bin klasörüne koyun "
            "veya FFmpeg'i Windows PATH değişkenine ekleyin. "
            "Ardından uygulamayı yeniden başlatın.",
        )
        self.status_var.set("FFmpeg bulunamadı.")

    def _on_close(self) -> None:
        if self.download_thread and self.download_thread.is_alive():
            should_close = messagebox.askyesno(
                APP_NAME, "Etkin işlem iptal edilip uygulama kapatılsın mı?"
            )
            if not should_close:
                return
            self.closing = True
            if self.service:
                self.service.cancel()
            self.status_var.set("İşlem durduruluyor; lütfen bekleyin...")
            self._wait_for_worker_then_close()
            return
        self.closing = True
        self._stop_update_process()
        self.root.destroy()

    def _wait_for_worker_then_close(self) -> None:
        if self.download_thread and self.download_thread.is_alive():
            self.root.after(100, self._wait_for_worker_then_close)
            return
        self._stop_update_process()
        self.root.destroy()

    def _stop_update_process(self) -> None:
        with self.update_process_lock:
            process = self.update_process
        if process is None or process.poll() is not None:
            return
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                check=False,
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            LOGGER.exception("yt-dlp güncelleme süreci kapatılamadı.")


def main() -> None:
    ensure_directories()
    configure_logging()
    try:
        root = tk.Tk()
        YouTubeDownloaderApp(root)
        root.mainloop()
    except BaseException:
        LOGGER.exception("Uygulama beklenmeyen bir hatayla kapandı.")
        try:
            messagebox.showerror(
                APP_NAME, "Uygulama başlatılamadı. Ayrıntılar logs/app.log dosyasında."
            )
        except tk.TclError:
            pass


if __name__ == "__main__":
    main()
