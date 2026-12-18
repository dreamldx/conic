import aiohttp

from conic.imagegen.base import ImageGenError, Reference, sniff_extension, to_base64
from conic.imagegen.http import download, read_json

FAL_BASE_URL = "https://fal.run"
DEFAULT_MODEL = "bytedance/seedream/v5/pro/text-to-image"
DEFAULT_EDIT_MODEL = "bytedance/seedream/v5/pro/edit"
MODEL_ARGUMENTS = {
    DEFAULT_MODEL: {"enhance_prompt_mode": "fast"},
    DEFAULT_EDIT_MODEL: {"enhance_prompt_mode": "fast"},
}
REQUEST_TIMEOUT = 600.0
MIME_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


def _image_url(reference: Reference) -> str:
    if isinstance(reference, str):
        return reference
    return f"data:{MIME_TYPES[sniff_extension(reference)]};base64,{to_base64(reference)}"


class FalClient:
    def __init__(self, api_key: str, session_factory=aiohttp.ClientSession):
        self._api_key = api_key
        self._session_factory = session_factory

    async def generate(
        self, prompt: str, *, image_size: str, num_images: int, resolution: str | None = None, safe: bool = False,
    ) -> list[bytes]:
        return await self._run(DEFAULT_MODEL, {"prompt": prompt}, image_size, num_images, safe)

    async def edit(
        self, prompt: str, references: list[Reference], *, image_size: str, num_images: int,
        resolution: str | None = None, safe: bool = False,
    ) -> list[bytes]:
        arguments = {"prompt": prompt, "image_urls": [_image_url(reference) for reference in references]}
        return await self._run(DEFAULT_EDIT_MODEL, arguments, image_size, num_images, safe)

    async def _run(self, model: str, arguments: dict, image_size: str, num_images: int, safe: bool) -> list[bytes]:
        if not self._api_key:
            raise ImageGenError("FAL_KEY is not set in the environment (.env)")
        payload = {
            **arguments,
            "image_size": image_size,
            "num_images": num_images,
            "enable_prompt_expansion": False,
            "enable_safety_checker": safe,
            **MODEL_ARGUMENTS.get(model, {}),
        }
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
        async with self._session_factory(timeout=timeout) as session:
            async with session.post(
                f"{FAL_BASE_URL}/{model}", json=payload, headers={"Authorization": f"Key {self._api_key}"}
            ) as response:
                body = await read_json(response, f"fal {model}")
            return [await download(session, image["url"], "fal") for image in body.get("images", [])]
