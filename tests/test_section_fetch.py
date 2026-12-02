import struct
import unittest

from downloader import DownloadRequest, DownloaderService, LowQualityFormatError
from pathlib import Path
from section_fetch import (
    SectionUnavailable,
    is_supported_format,
    plan_section,
    read_index,
)


def box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, box_type) + payload


def sidx(timescale: int, durations: list[int], sizes: list[int]) -> bytes:
    payload = struct.pack(">IIIII", 0, 1, timescale, 0, 0)
    payload += struct.pack(">HH", 0, len(durations))
    for duration, size in zip(durations, sizes):
        payload += struct.pack(">III", size, duration, 0x90000000)
    return box(b"sidx", payload)


def sample_file() -> tuple[bytes, int]:
    """ftyp + moov + sidx + 4 parça (her biri 5 sn, 100 bayt)."""
    init = box(b"ftyp", b"dash" * 4) + box(b"moov", b"\x00" * 40)
    index = sidx(1000, [5000] * 4, [100] * 4)
    media = b"".join(bytes([n]) * 100 for n in range(4))
    return init + index + media, len(init)


class SectionFetchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data, self.init_length = sample_file()

    def fetch(self, first: int, last: int) -> bytes:
        return self.data[first : last + 1]

    def test_read_index_returns_init_without_sidx(self):
        init, segments = read_index(self.fetch)
        self.assertEqual(init, self.data[: self.init_length])
        self.assertEqual(len(segments), 4)
        self.assertEqual(segments[0].offset, len(self.data) - 400)
        self.assertEqual([s.start for s in segments], [0.0, 5.0, 10.0, 15.0])
        self.assertEqual(segments[3].offset + segments[3].size, len(self.data))

    def test_read_index_fetches_more_when_head_is_short(self):
        calls: list[tuple[int, int]] = []

        def tiny_fetch(first: int, last: int) -> bytes:
            calls.append((first, last))
            return self.data[first : min(last, first + 19) + 1]

        with self.assertRaises(SectionUnavailable):
            # Her istekte yalnızca 20 bayt gelirse dizin tamamlanamaz.
            read_index(tiny_fetch)
        self.assertGreaterEqual(len(calls), 2)

    def test_plan_selects_overlapping_segments_with_margin(self):
        init, segments = read_index(self.fetch)
        plan = plan_section(init, segments, 11, 12, margin_segments=0)
        self.assertEqual((plan.time_start, plan.time_end), (10.0, 15.0))
        self.assertEqual(plan.byte_end - plan.byte_start, 100)

        padded = plan_section(init, segments, 11, 12)
        self.assertEqual((padded.time_start, padded.time_end), (5.0, 20.0))
        self.assertEqual(padded.byte_end - padded.byte_start, 300)

    def test_plan_outside_range_fails(self):
        init, segments = read_index(self.fetch)
        with self.assertRaises(SectionUnavailable):
            plan_section(init, segments, 50, 60)

    def test_missing_sidx_is_unavailable(self):
        data = box(b"ftyp", b"isom") + box(b"moov", b"\x00" * 8) + box(b"mdat", b"x" * 64)
        with self.assertRaises(SectionUnavailable):
            read_index(lambda first, last: data[first : last + 1])

    def test_supported_formats(self):
        video = {"url": "u", "protocol": "https", "ext": "mp4", "vcodec": "av01", "acodec": "none"}
        self.assertTrue(is_supported_format(video))
        self.assertFalse(is_supported_format({**video, "protocol": "m3u8_native"}))
        self.assertFalse(is_supported_format({**video, "ext": "webm"}))
        self.assertFalse(is_supported_format({**video, "acodec": "mp4a"}))


class SectionDecisionTests(unittest.TestCase):
    def request(self, start: int, end: int, enabled: bool = True) -> DownloadRequest:
        return DownloadRequest(
            url="u", title="t", video_duration=600, quality="best",
            output_directory=Path("."), range_enabled=enabled,
            start_seconds=start, end_seconds=end,
        )

    def test_short_range_uses_section(self):
        self.assertTrue(DownloaderService._section_worthwhile(self.request(47, 57)))

    def test_nearly_full_range_downloads_whole_video(self):
        self.assertFalse(DownloaderService._section_worthwhile(self.request(0, 590)))

    def test_full_download_never_uses_section(self):
        self.assertFalse(DownloaderService._section_worthwhile(self.request(0, 10, False)))


class CompatModeTests(unittest.TestCase):
    AV1_4K = {"format_id": "401", "ext": "mp4", "vcodec": "av01.0.12M.08", "acodec": "none", "height": 2160, "url": "x"}
    H264_1080 = {"format_id": "137", "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none", "height": 1080, "url": "x"}
    H264_720 = {"format_id": "136", "ext": "mp4", "vcodec": "avc1.4d401f", "acodec": "none", "height": 720, "url": "x"}
    AUDIO = {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2", "url": "x"}

    def test_selector_requires_h264(self):
        selector = DownloaderService._combined_format_selector("compat")
        for alternative in selector.split("/"):
            self.assertIn("vcodec^=avc1", alternative)

    def test_h264_1080_accepted_even_if_4k_av1_exists(self):
        info = {
            "formats": [self.AV1_4K, self.H264_1080, self.H264_720, self.AUDIO],
            "requested_formats": [self.H264_1080, self.AUDIO],
        }
        DownloaderService._check_selected_quality(info, "compat", False)

    def test_lower_h264_rejected_when_better_h264_exists(self):
        info = {
            "formats": [self.AV1_4K, self.H264_1080, self.H264_720, self.AUDIO],
            "requested_formats": [self.H264_720, self.AUDIO],
        }
        with self.assertRaises(LowQualityFormatError):
            DownloaderService._check_selected_quality(info, "compat", False)


if __name__ == "__main__":
    unittest.main()
