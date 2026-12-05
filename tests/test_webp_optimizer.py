"""WebP 압축과 재생성 메타데이터 보존 검증."""

import io
import unittest

from PIL import Image

from core.naify_image_optimizer import WEBP_METHOD, optimize_image
from core.naify_regeneration import make_regeneration_metadata, read_regeneration_metadata
from core.naify_config import NaifyConfig


class WebPOptimizationTests(unittest.TestCase):
    def test_quality_90_preserves_metadata_and_dimensions(self) -> None:
        image = Image.new("RGB", (48, 32), (30, 120, 190))
        source = io.BytesIO()
        exif = Image.Exif()
        exif[270] = "Naify regeneration prompt"
        xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/">Naify metadata</x:xmpmeta>'
        icc_profile = b"ICC data from original image"
        image.save(
            source, format="WEBP", quality=100,
            exif=exif.tobytes(), xmp=xmp, icc_profile=icc_profile
        )
        result = optimize_image(source.getvalue())
        with Image.open(io.BytesIO(result)) as optimized:
            self.assertEqual(optimized.size, image.size)
            self.assertEqual(optimized.format, "WEBP")
            self.assertEqual(optimized.getexif()[270], "Naify regeneration prompt")
            self.assertEqual(optimized.info["xmp"], xmp)
            self.assertEqual(optimized.info["icc_profile"], icc_profile)
        self.assertEqual(NaifyConfig().cache.webp_quality, 90)
        self.assertEqual(WEBP_METHOD, 4)

    def test_embedded_regeneration_settings_roundtrip(self) -> None:
        original = Image.new("RGB", (50, 36), "blue")
        exif = Image.Exif()
        exif[37510] = b"NovelAI's original prompt metadata"
        output = io.BytesIO()
        original.save(output, format="WEBP", quality=100, exif=exif.tobytes())
        config = NaifyConfig()
        config.prompt.base_prompt = "best quality"
        config.generation.steps = 35
        metadata = make_regeneration_metadata("forest", "blue hair", "", "pink eyes", config)
        compressed = optimize_image(output.getvalue(), quality=80, metadata=metadata)
        restored = read_regeneration_metadata(compressed)
        self.assertIsNotNone(restored)
        self.assertEqual(restored["prompt"], "forest")
        self.assertEqual(restored["char1"], "blue hair")
        self.assertEqual(restored["char2"], "")
        self.assertEqual(restored["char3"], "pink eyes")
        self.assertEqual(restored["config"].generation.steps, 35)
        self.assertEqual(restored["config"].prompt.base_prompt, "best quality")
        with Image.open(io.BytesIO(compressed)) as image:
            self.assertEqual(image.getexif()[37510], b"NovelAI's original prompt metadata")
            self.assertEqual(image.size, original.size)

    def test_legacy_image_without_naify_metadata_is_not_regenerable(self) -> None:
        output = io.BytesIO()
        Image.new("RGB", (24, 24), "green").save(output, "WEBP")
        self.assertIsNone(read_regeneration_metadata(output.getvalue()))

    def test_preserves_alpha(self) -> None:
        source = io.BytesIO()
        Image.new("RGBA", (32, 32), (230, 45, 70, 0)).save(source, format="WEBP")
        with Image.open(io.BytesIO(optimize_image(source.getvalue()))) as result:
            self.assertEqual(result.mode, "RGBA")
            self.assertEqual(result.getpixel((0, 0))[3], 0)


if __name__ == "__main__":
    unittest.main()
