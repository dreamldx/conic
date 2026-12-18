import asyncio
import hashlib
import hmac
import time
from collections.abc import Callable

import aiohttp

from conic.imagegen.base import ImageGenError, Reference, sniff_extension
from conic.imagegen.http import download, read_json

WIRO_BASE_URL = "https://api.wiro.ai/v1"
DEFAULT_MODEL = "bytedance/seedream-5-5-uncensored-advanced"
REQUEST_TIMEOUT = 60.0
POLL_INTERVAL = 2.0
TASK_TIMEOUT = 600.0
MAX_INPUT_IMAGES = 10
TERMINAL_STATUSES = {"task_postprocess_end", "task_cancel"}
ASPECT_RATIOS = {
    "square_hd": (1, 1),
    "square": (1, 1),
    "portrait_4_3": (3, 4),
    "portrait_16_9": (9, 16),
    "landscape_4_3": (4, 3),
    "landscape_16_9": (16, 9),
}
PIXELS = {"1K": 1024 * 1024, "2K": 2048 * 2048, "4K": 4_600_000}
SIZE_MULTIPLE = 16


def _params(prompt: str, image_size: str, resolution: str | None) -> dict[str, str]:
    ratio_w, ratio_h = ASPECT_RATIOS.get(image_size, (1, 1))
    pixels = PIXELS.get((resolution or "").upper(), PIXELS["1K"])
    scale = (pixels / (ratio_w * ratio_h)) ** 0.5
    return {
        "prompt": prompt,
        "width": str(round(ratio_w * scale / SIZE_MULTIPLE) * SIZE_MULTIPLE),
        "height": str(round(ratio_h * scale / SIZE_MULTIPLE) * SIZE_MULTIPLE),
        "outputFormat": "png",
        "watermark": "false",
    }


class WiroClient:
    def __init__(
        self, api_key: str, secret: str = "", model: str = DEFAULT_MODEL, edit_model: str = "",
        session_factory=aiohttp.ClientSession, poll_interval: float = POLL_INTERVAL,
        clock: Callable[[], float] = time.monotonic, time_source: Callable[[], float] = time.time,
    ):
        self._api_key = api_key
        self._secret = secret
        self._model = model
        self._edit_model = edit_model or model
        self._session_factory = session_factory
        self._poll_interval = poll_interval
        self._clock = clock
        self._time_source = time_source

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            raise ImageGenError("WIRO_KEY is not set in the environment (.env)")
        headers = {"x-api-key": self._api_key}
        if self._secret:
            nonce = str(int(self._time_source()))
            headers["x-nonce"] = nonce
            headers["x-signature"] = hmac.new(
                self._api_key.encode(), (self._secret + nonce).encode(), hashlib.sha256
            ).hexdigest()
        return headers

    async def generate(
        self, prompt: str, *, image_size: str, num_images: int, resolution: str | None = None, safe: bool = False,
    ) -> list[bytes]:
        self._require_unfiltered(safe)
        return await self._run(self._model, _params(prompt, image_size, resolution), [], num_images)

    async def edit(
        self, prompt: str, references: list[Reference], *, image_size: str, num_images: int,
        resolution: str | None = None, safe: bool = False,
    ) -> list[bytes]:
        self._require_unfiltered(safe)
        if len(references) > MAX_INPUT_IMAGES:
            raise ImageGenError(f"Wiro accepts at most {MAX_INPUT_IMAGES} reference images")
        return await self._run(self._edit_model, _params(prompt, image_size, resolution), references, num_images)

    def _require_unfiltered(self, safe: bool) -> None:
        if safe:
            raise ImageGenError(
                "Wiro has no safety filter, so it cannot edit uploaded or linked images; use fal or venice"
            )

    async def _run(
        self, model: str, params: dict[str, str], references: list[Reference], num_images: int
    ) -> list[bytes]:
        self._headers()
        async with self._session_factory(timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as session:

            async def one() -> bytes:
                url = await self._run_task(session, model, params, references)
                return await download(session, url, "Wiro")

            return list(await asyncio.gather(*(one() for _ in range(num_images))))

    def _submit_arguments(self, params: dict[str, str], references: list[Reference]) -> dict:
        urls = [ref for ref in references if isinstance(ref, str)]
        files = [ref for ref in references if isinstance(ref, bytes)]
        if not files:
            body: dict = dict(params)
            if urls:
                body["inputImage"] = urls[0] if len(urls) == 1 else urls
            return {"json": body}
        form = aiohttp.FormData()
        for key, value in params.items():
            form.add_field(key, value)
        for url in urls:
            form.add_field("inputImage", url)
        for index, data in enumerate(files):
            form.add_field("inputImage", data, filename=f"reference-{index}.{sniff_extension(data)}")
        return {"data": form}

    async def _run_task(self, session, model: str, params: dict[str, str], references: list[Reference]) -> str:
        label = f"Wiro /Run/{model}"
        async with session.post(
            f"{WIRO_BASE_URL}/Run/{model}", headers=self._headers(), **self._submit_arguments(params, references)
        ) as response:
            task_id = (await self._read(response, label)).get("taskid")
        if not task_id:
            raise ImageGenError(f"{label} returned no task id")

        deadline = self._clock() + TASK_TIMEOUT
        while True:
            await asyncio.sleep(self._poll_interval)
            async with session.post(
                f"{WIRO_BASE_URL}/Task/Detail", headers=self._headers(), json={"taskid": task_id}
            ) as response:
                tasks = (await self._read(response, "Wiro /Task/Detail")).get("tasklist") or []
            task = tasks[0] if tasks else {}
            if task.get("status") in TERMINAL_STATUSES:
                break
            if self._clock() > deadline:
                raise ImageGenError(f"Wiro task {task_id} timed out (last status {task.get('status')})")

        outputs = task.get("outputs") or []
        if task.get("status") == "task_cancel" or str(task.get("pexit")) != "0" or not outputs:
            detail = (task.get("debugerror") or task.get("debugoutput") or "")[:500]
            raise ImageGenError(
                f"Wiro task {task_id} failed (status {task.get('status')}, pexit {task.get('pexit')}): {detail}"
            )
        return outputs[0]["url"]

    async def _read(self, response, label: str) -> dict:
        body = await read_json(response, label)
        if body.get("result") is False or body.get("errors"):
            raise ImageGenError(f"{label} failed: {body.get('errors')}")
        return body
