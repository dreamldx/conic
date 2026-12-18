import json
from dataclasses import dataclass, field
from typing import Any, ClassVar

import aiohttp
from loguru import logger

from conic.imagegen import ImageGenError, ImageStore
from conic.plugins import Plugin, meta
from conic.types.messages import BuildSystemPrompt, ImagesGenerated, ToolCallResult

PROVIDERS = ("fal", "venice", "wiro")
DEFAULT_PROVIDER = "fal"
DEFAULT_IMAGE_SIZE = "square_hd"
MAX_IMAGES = 4

IMAGE_SECTION = (
    "When the user's message includes the image itself, you can see it: answer questions "
    "about it (what it shows, text in it, style, details) directly from what you see, "
    "without calling any tool or fetching its link, unless the user asks you to create "
    "or change an image. '(image attached, no caption)' means the user sent only a picture with no "
    "request: briefly describe what it shows, in the language of the conversation (Chinese if there "
    "is none yet). If you only see an attachment link and no image, say you can't "
    "see the picture instead of guessing what is in it.\n"
    "Generated and edited images are attached to the thread automatically; the `image_urls` "
    "a tool returns are reference ids for edit_image, so don't repeat them in your reply.\n"
    "Uploaded or linked images can only be edited with safety filtering, by fal or venice. "
    "Never create sexual content involving real people or minors."
)


def _provider_property(default_provider: str) -> dict[str, Any]:
    return {
        "type": "string",
        "description": (
            "Which image provider to use. \"wiro\": uncensored — the "
            "default for anything NSFW, adult, or explicit (including "
            "editing NSFW images), and the choice whenever unsure. "
            "\"venice\": also uncensored, the backup for NSFW if wiro "
            "fails. \"fal\": highest quality, but must never be used for "
            "NSFW prompts or NSFW source images — only for requests that "
            "are clearly safe for work."
        ),
        "enum": list(PROVIDERS),
        "default": default_provider,
    }


def build_generate_image_schema(default_provider: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": (
                "Generate one or more images from a text prompt using a "
                "text-to-image model. Returns the URLs of the generated images."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "A detailed text-to-image prompt describing the desired image.",
                    },
                    "provider": _provider_property(default_provider),
                    "image_size": {
                        "type": "string",
                        "description": "Output image aspect ratio/size preset.",
                        "enum": [
                            "square_hd",
                            "square",
                            "portrait_4_3",
                            "portrait_16_9",
                            "landscape_4_3",
                            "landscape_16_9",
                        ],
                        "default": "square_hd",
                    },
                    "resolution": {
                        "type": "string",
                        "description": (
                            "Output resolution tier. Wiro and Venice only (ignored for "
                            "fal); omit unless the user asks for a specific "
                            "resolution, as not every Venice model supports it."
                        ),
                        "enum": ["1K", "2K", "4K"],
                    },
                    "num_images": {
                        "type": "integer",
                        "description": "Number of images to generate.",
                        "minimum": 1,
                        "maximum": 4,
                        "default": 1,
                    },
                },
                "required": ["prompt"],
            },
        },
    }


def build_edit_image_schema(default_provider: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "edit_image",
            "description": (
                "Edit or compose from reference image(s) using an "
                "image-editing model, following a text instruction. Use this "
                "instead of generate_image whenever the user wants to modify, "
                "touch up, restyle, or combine elements into an *existing* "
                "image rather than create a brand-new one. You must pass the "
                "URL(s) of the image(s) to edit yourself via `image_urls` — "
                "pick them from this conversation's history (e.g. the "
                "`image_urls` a prior generate_image/edit_image call "
                "returned); usually that's just the most recently "
                "generated/edited image, unless the user points at an "
                "earlier one or supplies their own URL. Returns the URLs of "
                "the edited images."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "A detailed instruction describing the desired edit.",
                    },
                    "image_urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "URL(s) of the reference image(s) to edit or "
                            "compose from, taken from earlier tool results in "
                            "this conversation (or a URL the user supplied)."
                        ),
                        "minItems": 1,
                    },
                    "provider": _provider_property(default_provider),
                    "image_size": {
                        "type": "string",
                        "description": "Output image aspect ratio/size preset.",
                        "enum": [
                            "square_hd",
                            "square",
                            "portrait_4_3",
                            "portrait_16_9",
                            "landscape_4_3",
                            "landscape_16_9",
                        ],
                        "default": "square_hd",
                    },
                    "num_images": {
                        "type": "integer",
                        "description": "Number of images to generate.",
                        "minimum": 1,
                        "maximum": 4,
                        "default": 1,
                    },
                },
                "required": ["prompt", "image_urls"],
            },
        },
    }


@dataclass
class GenerateImageCall:
    prompt: str
    provider: str = ""
    image_size: str = DEFAULT_IMAGE_SIZE
    resolution: str = ""
    num_images: int = 1
    model: str = ""


@dataclass
class EditImageCall:
    prompt: str
    image_urls: list[str] = field(default_factory=list)
    provider: str = ""
    image_size: str = DEFAULT_IMAGE_SIZE
    resolution: str = ""
    num_images: int = 1
    model: str = ""


class _ImageToolPlugin(Plugin):
    Name = "image_tool"

    def __init__(self, clients: dict, store: ImageStore, default_provider: str = DEFAULT_PROVIDER):
        self._clients = clients
        self._store = store
        self._default_provider = default_provider
        self._bus = None

    def register(self, bus) -> None:
        self._bus = bus
        bus.on_request(meta.ToolCallRequestEvent, self.execute)
        bus.on_chain(meta.BuildSystemPromptEvent, self.contribute_image_guidance)

    async def contribute_image_guidance(self, msg: BuildSystemPrompt) -> BuildSystemPrompt:
        msg.sections["image"] = IMAGE_SECTION
        return msg

    def _client(self, provider: str):
        name = (provider or self._default_provider).strip().lower()
        if name not in self._clients:
            raise ImageGenError(f"Unknown image provider {name!r}; expected one of: {', '.join(self._clients)}")
        return self._clients[name]

    def _options(self, call, safe: bool) -> dict:
        return {
            "image_size": call.image_size,
            "num_images": min(max(int(call.num_images), 1), MAX_IMAGES),
            "resolution": call.resolution or None,
            "safe": safe,
        }

    async def _deliver(self, images: list[bytes], trusted: bool) -> ToolCallResult:
        if not images:
            return ToolCallResult(error="the image provider returned no images")
        paths = [self._store.save(image, trusted) for image in images]
        await self._bus.chain(meta.ImagesGeneratedEvent, ImagesGenerated(paths=paths))
        return ToolCallResult(output=json.dumps({"image_urls": [p.name for p in paths], "count": len(paths)}))

    def _failure(self, tool: str, exc: Exception) -> ToolCallResult:
        logger.warning("{} failed: {}", tool, exc)
        return ToolCallResult(error=f"{type(exc).__name__}: {exc}")


class GenerateImageToolPlugin(_ImageToolPlugin):
    Name = "generate_image"
    llm_name = "generate_image"
    schema: ClassVar[dict] = build_generate_image_schema(DEFAULT_PROVIDER)

    async def execute(self, call: GenerateImageCall) -> ToolCallResult:
        logger.debug("generate_image: provider={}", call.provider or self._default_provider)
        try:
            client = self._client(call.provider)
            images = await client.generate(call.prompt, **self._options(call, safe=False))
            return await self._deliver(images, trusted=True)
        except (ImageGenError, aiohttp.ClientError, TimeoutError, OSError, ValueError, KeyError) as exc:
            return self._failure(self.llm_name, exc)


class EditImageToolPlugin(_ImageToolPlugin):
    Name = "edit_image"
    llm_name = "edit_image"
    schema: ClassVar[dict] = build_edit_image_schema(DEFAULT_PROVIDER)

    async def execute(self, call: EditImageCall) -> ToolCallResult:
        logger.debug("edit_image: provider={}", call.provider or self._default_provider)
        if not call.image_urls:
            return ToolCallResult(error="edit_image requires at least one image URL in image_urls")
        try:
            client = self._client(call.provider)
            references = [self._store.load(reference) for reference in call.image_urls]
            trusted = all(self._store.is_trusted(reference) for reference in call.image_urls)
            images = await client.edit(call.prompt, references, **self._options(call, safe=not trusted))
            return await self._deliver(images, trusted)
        except (ImageGenError, aiohttp.ClientError, TimeoutError, OSError, ValueError, KeyError) as exc:
            return self._failure(self.llm_name, exc)
