import asyncio
import base64

import aiohttp

from conic.imagegen.base import ImageGenError, Reference, to_base64
from conic.imagegen.http import check, read_json

VENICE_IMAGE_BASE_URL = "https://api.venice.ai/api/v1"
DEFAULT_MODEL = "seedream-v5-pro"
DEFAULT_EDIT_MODEL = "seedream-v5-pro-edit"
OUTPUT_FORMAT = "png"
REQUEST_TIMEOUT = 60.0
ASPECT_RATIOS = {
    "square_hd": "1:1",
    "square": "1:1",
    "portrait_4_3": "3:4",
    "portrait_16_9": "9:16",
    "landscape_4_3": "3:2",
    "landscape_16_9": "16:9",
}


class VeniceImageClient:
    def __init__(
        self, api_key: str, model: str = DEFAULT_MODEL, edit_model: str = DEFAULT_EDIT_MODEL,
        session_factory=aiohttp.ClientSession,
    ):
        self._api_key = api_key
        self._model = model
        self._edit_model = edit_model
        self._session_factory = session_factory

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise ImageGenError("VENICE_API_KEY is not set in the environment (.env)")
        return {"Authorization": f"Bearer {self._api_key}"}

    def _session(self):
        return self._session_factory(timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT))

    async def generate(
        self, prompt: str, *, image_size: str, num_images: int, resolution: str | None = None, safe: bool = False,
    ) -> list[bytes]:
        headers = self._headers()
        payload = {
            "model": self._model,
            "prompt": prompt,
            "aspect_ratio": ASPECT_RATIOS.get(image_size, "1:1"),
            "format": OUTPUT_FORMAT,
            "variants": num_images,
            "safe_mode": safe,
        }
        if resolution:
            payload["resolution"] = resolution
        async with self._session() as session, session.post(
            f"{VENICE_IMAGE_BASE_URL}/image/generate", json=payload, headers=headers
        ) as response:
            body = await read_json(response, "Venice /image/generate")
        return [base64.b64decode(image) for image in body.get("images", [])]

    async def edit(
        self, prompt: str, references: list[Reference], *, image_size: str, num_images: int,
        resolution: str | None = None, safe: bool = False,
    ) -> list[bytes]:
        headers = self._headers()
        payload = {
            "modelId": self._edit_model,
            "prompt": prompt,
            "images": [ref if isinstance(ref, str) else to_base64(ref) for ref in references],
            "output_format": OUTPUT_FORMAT,
            "safe_mode": safe,
        }

        async def edit_once(session) -> bytes:
            async with session.post(
                f"{VENICE_IMAGE_BASE_URL}/image/multi-edit", json=payload, headers=headers
            ) as response:
                await check(response, "Venice /image/multi-edit")
                return await response.read()

        async with self._session() as session:
            return list(await asyncio.gather(*(edit_once(session) for _ in range(num_images))))
