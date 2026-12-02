"""YouTube DASH (parçalı MP4) akışlarından yalnızca istenen zaman aralığını indirir.

yt-dlp'nin kendi bölüm indirmesi FFmpeg üzerinden çalışır ve YouTube tarafından
ağır biçimde yavaşlatılır. Burada dosyanın ``sidx`` dizini okunur, istenen
zamanı kapsayan parçaların bayt aralığı hesaplanır ve yalnızca o baytlar
normal indirme hızıyla (10 MB'lık Range istekleriyle) alınır.
"""

from __future__ import annotations

import logging
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import RequestError


LOGGER = logging.getLogger(__name__)

HEAD_BYTES = 256 * 1024
MAX_HEAD_BYTES = 16 * 1024 * 1024
REQUEST_CHUNK = 10 * 1024 * 1024
READ_BLOCK = 256 * 1024
RETRIES = 5
MAX_AVAILABILITY_WAIT = 30.0

FetchRange = Callable[[int, int], bytes]
ProgressCallback = Callable[[int], None]
CancelCheck = Callable[[], None]


class SectionUnavailable(RuntimeError):
    """Bu akış için bölüm indirme yapılamıyor; tam indirmeye dönülmeli."""


@dataclass(frozen=True)
class Segment:
    offset: int
    size: int
    start: float
    duration: float

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass(frozen=True)
class SectionPlan:
    init: bytes
    byte_start: int
    byte_end: int  # dahil değil
    time_start: float
    time_end: float

    @property
    def total_bytes(self) -> int:
        return len(self.init) + self.byte_end - self.byte_start


def _box_header(data: bytes, position: int) -> tuple[int, str, int] | None:
    """(kutu boyutu, tür, başlık uzunluğu) döndürür; veri yetmiyorsa None."""
    if position + 8 > len(data):
        return None
    size, box_type = struct.unpack_from(">I4s", data, position)
    header = 8
    if size == 1:
        if position + 16 > len(data):
            return None
        (size,) = struct.unpack_from(">Q", data, position + 8)
        header = 16
    elif size == 0:
        raise SectionUnavailable("Dizin kutusu bulunamadı (sonsuz kutu).")
    if size < header:
        raise SectionUnavailable("Bozuk MP4 kutusu.")
    return size, box_type.decode("latin-1"), header


def parse_sidx(box: bytes, header: int, box_end_offset: int) -> list[Segment]:
    """Tek bir ``sidx`` kutusunu parça listesine çevirir."""
    position = header
    version = box[position]
    position += 4  # version + flags
    _reference_id, timescale = struct.unpack_from(">II", box, position)
    position += 8
    if version == 0:
        earliest, first_offset = struct.unpack_from(">II", box, position)
        position += 8
    else:
        earliest, first_offset = struct.unpack_from(">QQ", box, position)
        position += 16
    _reserved, count = struct.unpack_from(">HH", box, position)
    position += 4
    if timescale <= 0 or count == 0:
        raise SectionUnavailable("Geçersiz sidx dizini.")

    segments: list[Segment] = []
    offset = box_end_offset + first_offset
    ticks = earliest
    for _ in range(count):
        reference, duration, _sap = struct.unpack_from(">III", box, position)
        position += 12
        if reference & 0x80000000:
            raise SectionUnavailable("Hiyerarşik sidx desteklenmiyor.")
        size = reference & 0x7FFFFFFF
        segments.append(
            Segment(
                offset=offset,
                size=size,
                start=ticks / timescale,
                duration=duration / timescale,
            )
        )
        offset += size
        ticks += duration
    return segments


def read_index(fetch: FetchRange) -> tuple[bytes, list[Segment]]:
    """Dosya başını okuyup (init baytları, parça listesi) döndürür.

    Init baytları ``sidx`` öncesindeki kutulardır (ftyp + moov). ``sidx``
    bilerek dışarıda bırakılır; çünkü kısmi dosyada ofsetleri geçersiz olur.
    """
    data = fetch(0, HEAD_BYTES - 1)
    position = 0
    saw_moov = False
    while True:
        parsed = _box_header(data, position)
        if parsed is None:
            needed_end = position + 16
        elif parsed[1] == "sidx":
            needed_end = position + parsed[0]
        else:
            needed_end = 0
        if needed_end > len(data):
            if needed_end > MAX_HEAD_BYTES:
                raise SectionUnavailable("Dizin beklenen yerde bulunamadı.")
            more = fetch(len(data), max(needed_end, len(data) + HEAD_BYTES) - 1)
            data += more
            if needed_end > len(data):
                raise SectionUnavailable("Dizin okunamadı (dosya erken bitti).")
            continue
        assert parsed is not None
        size, box_type, header = parsed
        if box_type == "sidx":
            if not saw_moov:
                raise SectionUnavailable("moov kutusu sidx'ten önce değil.")
            box = data[position : position + size]
            return data[:position], parse_sidx(box, header, position + size)
        if box_type == "moov":
            saw_moov = True
        elif box_type in {"moof", "mdat"}:
            raise SectionUnavailable("Akışta sidx dizini yok.")
        position += size


def plan_section(
    init: bytes,
    segments: list[Segment],
    start_seconds: float,
    end_seconds: float,
    margin_segments: int = 1,
) -> SectionPlan:
    """İstenen aralığı (her iki uçta bir parça payla) kapsayan baytları seçer."""
    indexes = [
        index
        for index, segment in enumerate(segments)
        if segment.end > start_seconds and segment.start < end_seconds
    ]
    if not indexes:
        raise SectionUnavailable("İstenen aralık akışın dışında.")
    first = max(0, indexes[0] - margin_segments)
    last = min(len(segments) - 1, indexes[-1] + margin_segments)
    return SectionPlan(
        init=init,
        byte_start=segments[first].offset,
        byte_end=segments[last].offset + segments[last].size,
        time_start=segments[first].start,
        time_end=segments[last].end,
    )


def is_supported_format(fmt: dict[str, Any]) -> bool:
    """Yalnızca doğrudan https ile sunulan MP4/M4A DASH akışları desteklenir."""
    return (
        bool(fmt.get("url"))
        and fmt.get("protocol") == "https"
        and fmt.get("ext") in {"mp4", "m4a"}
        and (fmt.get("vcodec") in (None, "none") or fmt.get("acodec") in (None, "none"))
    )


def _open_range(ydl: Any, fmt: dict[str, Any], first: int, last: int) -> Any:
    headers = dict(fmt.get("http_headers") or {})
    headers["Range"] = f"bytes={first}-{last}"
    response = ydl.urlopen(Request(fmt["url"], headers=headers))
    if response.status != 206:
        response.close()
        raise SectionUnavailable(f"Sunucu Range isteğini desteklemedi ({response.status}).")
    return response


def _read_range(
    ydl: Any,
    fmt: dict[str, Any],
    first: int,
    last: int,
    sink: Callable[[bytes], None],
    cancel_check: CancelCheck,
) -> None:
    """[first, last] baytlarını yeniden deneme ve iptal desteğiyle okur."""
    position = first
    failures = 0
    while position <= last:
        cancel_check()
        chunk_last = min(last, position + REQUEST_CHUNK - 1)
        try:
            response = _open_range(ydl, fmt, position, chunk_last)
            try:
                while position <= chunk_last:
                    cancel_check()
                    block = response.read(min(READ_BLOCK, chunk_last - position + 1))
                    if not block:
                        break
                    sink(block)
                    position += len(block)
                    failures = 0
            finally:
                response.close()
            if position <= chunk_last:
                raise OSError("Bağlantı erken kapandı.")
        except (RequestError, OSError) as error:
            failures += 1
            if failures > RETRIES:
                raise SectionUnavailable(f"Bölüm indirilemedi: {error}") from error
            LOGGER.warning("Bölüm isteği yeniden deneniyor (%s, bayt %s-%s): %s", failures, position, chunk_last, error)
            time.sleep(min(2.0, 0.5 * failures))


def fetch_section(
    ydl: Any,
    fmt: dict[str, Any],
    start_seconds: float,
    end_seconds: float,
    destination: Path,
    progress_callback: ProgressCallback,
    cancel_check: CancelCheck,
) -> SectionPlan:
    """Akışın istenen aralığını ``destination`` dosyasına oynatılabilir biçimde yazar."""
    if not is_supported_format(fmt):
        raise SectionUnavailable("Bu format bölüm indirmeyi desteklemiyor.")

    filesize = int(fmt.get("filesize") or 0)
    if filesize <= 0:
        raise SectionUnavailable("Akış boyutu bilinmiyor.")

    # YouTube bağlantıları üretildikten birkaç saniye sonra geçerli olur;
    # erken istek 403 döndürür (yt-dlp de aynı süreyi bekler).
    wait_until = float(fmt.get("available_at") or 0)
    while 0 < wait_until - time.time() <= MAX_AVAILABILITY_WAIT:
        cancel_check()
        time.sleep(min(0.2, max(0.0, wait_until - time.time())))

    def fetch(first: int, last: int) -> bytes:
        last = min(last, filesize - 1)
        if first > last:
            return b""
        buffer = bytearray()
        _read_range(ydl, fmt, first, last, buffer.extend, cancel_check)
        return bytes(buffer)

    init, segments = read_index(fetch)
    plan = plan_section(init, segments, start_seconds, end_seconds)
    LOGGER.info(
        "Bölüm indirme: format %s, %.1f-%.1f sn, %.1f MB (tam dosya: %s)",
        fmt.get("format_id"),
        plan.time_start,
        plan.time_end,
        plan.total_bytes / 1_048_576,
        fmt.get("filesize") or "?",
    )

    with destination.open("wb") as output:
        output.write(plan.init)
        progress_callback(len(plan.init))

        def sink(block: bytes) -> None:
            output.write(block)
            progress_callback(len(block))

        _read_range(ydl, fmt, plan.byte_start, plan.byte_end - 1, sink, cancel_check)
    return plan
