import unittest

from downloader import (
    DownloaderService,
    LowQualityFormatError,
    SuspectQualityError,
)

V1080 = {"format_id": "137", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 1080, "url": "x"}
V720 = {"format_id": "136", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 720, "url": "x"}
A = {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "url": "x"}
P360 = {"format_id": "18", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "url": "x"}

check = DownloaderService._check_selected_quality


class QualityGuardTests(unittest.TestCase):
    def test_progressive_only_rejected(self):
        info = {"formats": [P360], "format_id": "18", "height": 360}
        with self.assertRaises(LowQualityFormatError):
            check(info, "best", False)

    def test_best_dash_accepted(self):
        info = {"formats": [V720, V1080, A, P360], "requested_formats": [V1080, A]}
        check(info, "best", False)

    def test_lower_than_available_rejected(self):
        info = {"formats": [V720, V1080, A], "requested_formats": [V720, A]}
        with self.assertRaises(LowQualityFormatError):
            check(info, "best", False)

    def test_cap_respected(self):
        info = {"formats": [V720, V1080, A], "requested_formats": [V720, A]}
        check(info, "720", False)

    def test_sabr_suspect_then_allowed(self):
        info = {"formats": [V720, A], "requested_formats": [V720, A]}
        with self.assertRaises(SuspectQualityError):
            check(info, "best", True)
        check(info, "best", True, allow_sabr=True)


class ClientOrderTests(unittest.TestCase):
    def test_info_step_tries_default_client_first(self):
        from downloader import _client_attempts
        from ytdlp_config import DEFAULT_CLIENTS

        self.assertEqual(_client_attempts()[0], (False, DEFAULT_CLIENTS))


if __name__ == "__main__":
    unittest.main()
