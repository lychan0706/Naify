"""배포용 그림체 예시의 해상도 및 메타데이터 최적화."""

from pathlib import Path
from io import BytesIO

from PIL import Image


def main() -> None:
    root = Path(__file__).resolve().parents[1] / "web" / "tutorial"
    for name in ("style-a.webp", "style-b.webp"):
        path = root / name
        original = path.read_bytes()
        with Image.open(BytesIO(original)) as image:
            image.thumbnail((960, 960), Image.Resampling.LANCZOS)
            with BytesIO() as output:
                # 새 픽셀 이미지에 원본 EXIF/XMP/ICC 미전달.
                clean = image.convert("RGBA" if "A" in image.getbands() else "RGB")
                clean.info.clear()
                clean.save(output, format="WEBP", quality=85, method=6)
                data = output.getvalue()
        if len(data) < len(original):
            path.write_bytes(data)
        print(f"{name}: {len(original)} -> {path.stat().st_size} bytes")


if __name__ == "__main__":
    main()
