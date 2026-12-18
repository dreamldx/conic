import aiohttp

from conic.imagegen.base import ImageGenError


async def check(response, label: str) -> None:
    if not 200 <= response.status < 300:
        raise ImageGenError(f"{label} failed ({response.status}): {(await response.text())[:500]}")


async def read_json(response, label: str) -> dict:
    await check(response, label)
    try:
        body = await response.json(content_type=None)
    except ValueError as exc:
        raise ImageGenError(f"{label} returned invalid JSON") from exc
    if not isinstance(body, dict):
        raise ImageGenError(f"{label} returned an unexpected response")
    return body


async def download(session: aiohttp.ClientSession, url: str, label: str) -> bytes:
    async with session.get(url) as response:
        await check(response, f"{label} output download")
        return await response.read()
