"""캐시 요약 API의 목록 분리 검증."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import main


class CacheSummaryTests(unittest.TestCase):
    def test_summary_does_not_build_image_list(self) -> None:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        with patch.object(main.naify_cache, "get_cache_size", return_value=2048) as size, \
                patch.object(main.naify_cache, "get_cache_status") as listing:
            response = client.get("/cache/summary")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"cache_size": 2048})
        size.assert_called_once_with()
        listing.assert_not_called()


if __name__ == "__main__":
    unittest.main()
