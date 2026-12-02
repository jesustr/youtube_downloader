from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from downloader import store_extract_cache, take_extract_cache
from utils import ValidationError, friendly_error, parse_time, sanitize_filename
from ytdlp_config import (
    AUTH_PLAYER_CLIENTS,
    PRIMARY_PLAYER_CLIENTS,
    validate_cookie_file,
    youtube_client_extractor_args,
)


class ParseTimeTests(unittest.TestCase):
    def test_supported_formats(self) -> None:
        cases = {
            "90": 90,
            "01:30": 90,
            "00:01:30": 90,
            "1:20:15": 4815,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(parse_time(value), expected)

    def test_invalid_values_raise_validation_error(self) -> None:
        for value in ("", "-1", "1,5", "abc", "01:60", "1:60:00", "1:2:3:4"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    parse_time(value)


class SanitizeFilenameTests(unittest.TestCase):
    def test_removes_windows_invalid_characters(self) -> None:
        self.assertEqual(
            sanitize_filename('Video: "örnek" <2026>?*'),
            "Video_ _örnek_ _2026___",
        )

    def test_handles_reserved_and_empty_names(self) -> None:
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename("..."), "video")


class FriendlyErrorTests(unittest.TestCase):
    def test_dpapi_cookie_error_has_actionable_message(self) -> None:
        message = friendly_error(RuntimeError("Failed to decrypt with DPAPI"))
        self.assertIn("DPAPI", message)
        self.assertIn("cookies.txt", message)

    def test_bot_check_mentions_cookie_file(self) -> None:
        message = friendly_error(
            RuntimeError("Sign in to confirm you're not a bot")
        )
        self.assertIn("cookies.txt", message)

    def test_reload_page_error_mentions_cookies(self) -> None:
        message = friendly_error(RuntimeError("The page needs to be reloaded."))
        self.assertIn("cookies.txt", message)

    def test_dns_timeout_has_actionable_message(self) -> None:
        message = friendly_error(TimeoutError("YouTube isteği zaman aşımına uğradı."))
        self.assertIn("YouTube", message)
        message = friendly_error(RuntimeError("[Errno 11001] getaddrinfo failed"))
        self.assertIn("DNS", message)


class CookieFileTests(unittest.TestCase):
    def test_rejects_third_party_only_cookie_export(self) -> None:
        with TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "cookies.txt"
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t0\t__Secure-3PSID\tvalue\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValidationError, "giriş çerezleri eksik"):
                validate_cookie_file(cookie_file)

    def test_accepts_primary_youtube_auth_cookie(self) -> None:
        with TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "cookies.txt"
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\tvalue\n",
                encoding="utf-8",
            )
            validate_cookie_file(cookie_file)


class ExtractCacheTests(unittest.TestCase):
    def test_store_and_take_once(self) -> None:
        url = "https://www.youtube.com/watch?v=cachetest"
        store_extract_cache(url, {"id": "cachetest", "_type": "video"}, True)
        data, used_auth = take_extract_cache(url)
        self.assertEqual(data["id"], "cachetest")
        self.assertTrue(used_auth)
        missing, missing_auth = take_extract_cache(url)
        self.assertIsNone(missing)
        self.assertFalse(missing_auth)


class YoutubeClientTests(unittest.TestCase):
    def test_primary_client_uses_web_embedded(self) -> None:
        clients = youtube_client_extractor_args()["extractor_args"]["youtube"][
            "player_client"
        ]
        self.assertEqual(clients, PRIMARY_PLAYER_CLIENTS)
        self.assertIn("web_embedded", clients)

    def test_auth_clients_use_embedded_not_tv_default(self) -> None:
        self.assertIn("web_embedded", AUTH_PLAYER_CLIENTS)
        self.assertNotIn("default", AUTH_PLAYER_CLIENTS)


if __name__ == "__main__":
    unittest.main()
