"""단축 URL과 기존 이미지 API의 호환성 검증."""

import unittest
from unittest.mock import patch

from fastapi import Response
from fastapi.testclient import TestClient

import main


class CompactURLTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(main.app, base_url="http://127.0.0.1:8000")

    def test_compact_dispatch(self) -> None:
        with patch.object(main, "get_image", return_value=Response(b"image")) as generate:
            response = self.client.get("/?2girls;blonde_hair;black_hair")
            self.assertEqual(response.status_code, 200)
            generate.assert_awaited_once_with("2girls", "blonde_hair", "black_hair", "")

    def test_encoded_separator_and_empty_slot(self) -> None:
        with patch.object(main, "get_image", return_value=Response(b"image")) as generate:
            response = self.client.get("/?a%3Bb;;c")
            self.assertEqual(response.status_code, 200)
            generate.assert_awaited_once_with("a;b", "", "c", "")

    def test_invalid_prompts(self) -> None:
        for url in ("/?;a", "/?a;b;c;d;e"):
            self.assertEqual(self.client.get(url).status_code, 422)

    def test_manager_redirects_noncanonical_origin(self) -> None:
        client = TestClient(main.app, base_url="http://localhost:8000")
        response = client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "http://127.0.0.1:8000/")

    def test_manager_remains_at_root(self) -> None:
        self.assertEqual(self.client.get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main()
