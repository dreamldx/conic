import base64
import re
import uuid
from pathlib import Path

GENERATED_PREFIX = "gen"
EXTERNAL_PREFIX = "ref"
STORED_NAME_RE = re.compile(rf"({GENERATED_PREFIX}|{EXTERNAL_PREFIX})-[0-9a-f]{{32}}\.(png|jpg|webp)")

Reference = str | bytes


class ImageGenError(Exception):
    pass


def sniff_extension(data: bytes) -> str:
    if data.startswith(b"\xff\xd8"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return "png"


def to_base64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class ImageStore:
    def __init__(self, directory: Path | str):
        self._directory = Path(directory)

    def save(self, data: bytes, trusted: bool) -> Path:
        self._directory.mkdir(parents=True, exist_ok=True)
        prefix = GENERATED_PREFIX if trusted else EXTERNAL_PREFIX
        path = self._directory / f"{prefix}-{uuid.uuid4().hex}.{sniff_extension(data)}"
        path.write_bytes(data)
        return path

    def is_trusted(self, reference: str) -> bool:
        return reference.startswith(f"{GENERATED_PREFIX}-") and self._find(reference) is not None

    def load(self, reference: str) -> Reference:
        if reference.startswith(("http://", "https://")):
            return reference
        path = self._find(reference)
        if path is None:
            raise ImageGenError(f"Not a known image URL or generated image path: {reference}")
        return path.read_bytes()

    def _find(self, reference: str) -> Path | None:
        if not STORED_NAME_RE.fullmatch(reference):
            return None
        path = self._directory / reference
        return path if path.is_file() else None
