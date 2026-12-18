import base64
import hashlib
import hmac

import pytest

from conic.imagegen import FalClient, ImageGenError, VeniceImageClient, WiroClient

PNG = b"\x89PNG\r\n\x1a\n data"


class Response:
    def __init__(self, status=200, body=None, data=b""):
        self.status = status
        self._body = body
        self._data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self._body

    async def text(self):
        return str(self._body)

    async def read(self):
        return self._data


class Session:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.responses.pop(0)

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses.pop(0)


async def test_fal_generate_sends_model_arguments_and_downloads_outputs():
    session = Session(Response(body={"images": [{"url": "https://cdn.example/a.png"}]}), Response(data=PNG))
    client = FalClient("key", session_factory=session)

    images = await client.generate("a cat", image_size="square", num_images=2, safe=False)

    assert images == [PNG]
    _, url, kwargs = session.calls[0]
    assert url == "https://fal.run/bytedance/seedream/v5/pro/text-to-image"
    assert kwargs["headers"]["Authorization"] == "Key key"
    assert kwargs["json"] == {
        "prompt": "a cat", "image_size": "square", "num_images": 2,
        "enable_prompt_expansion": False, "enable_safety_checker": False,
        "enhance_prompt_mode": "fast",
    }


@pytest.mark.parametrize("safe", [True, False])
async def test_fal_edit_inlines_local_bytes_and_applies_safety(safe):
    session = Session(Response(body={"images": [{"url": "https://cdn.example/a.png"}]}), Response(data=PNG))
    client = FalClient("key", session_factory=session)

    await client.edit("blue", ["https://example.com/x.png", PNG], image_size="square", num_images=1, safe=safe)

    body = session.calls[0][2]["json"]
    assert body["image_urls"] == [
        "https://example.com/x.png", "data:image/png;base64," + base64.b64encode(PNG).decode(),
    ]
    assert body["enable_safety_checker"] is safe


async def test_venice_generate_maps_size_and_decodes_images():
    session = Session(Response(body={"images": [base64.b64encode(PNG).decode()]}))
    client = VeniceImageClient("key", session_factory=session)

    images = await client.generate("a cat", image_size="portrait_16_9", num_images=1, resolution="2K", safe=False)

    assert images == [PNG]
    body = session.calls[0][2]["json"]
    assert (body["aspect_ratio"], body["resolution"], body["safe_mode"]) == ("9:16", "2K", False)
    assert body["model"] == "seedream-v5-pro"


@pytest.mark.parametrize("safe", [True, False])
async def test_venice_edit_makes_one_call_per_image(safe):
    session = Session(Response(data=PNG), Response(data=PNG))
    client = VeniceImageClient("key", session_factory=session)

    images = await client.edit("blue", [PNG], image_size="square", num_images=2, safe=safe)

    assert images == [PNG, PNG]
    body = session.calls[0][2]["json"]
    assert body["modelId"] == "seedream-v5-pro-edit"
    assert body["safe_mode"] is safe
    assert body["images"] == [base64.b64encode(PNG).decode()]


async def test_wiro_generate_signs_polls_and_downloads():
    session = Session(
        Response(body={"result": True, "taskid": "t1"}),
        Response(body={"tasklist": [{"status": "task_start"}]}),
        Response(body={"tasklist": [{
            "status": "task_postprocess_end", "pexit": "0", "outputs": [{"url": "https://cdn.example/a.png"}],
        }]}),
        Response(data=PNG),
    )
    client = WiroClient("key", "secret", session_factory=session, poll_interval=0, clock=lambda: 100.0,
                        time_source=lambda: 1234.0)

    images = await client.generate("a cat", image_size="landscape_16_9", num_images=1)

    assert images == [PNG]
    _, url, kwargs = session.calls[0]
    assert url == "https://api.wiro.ai/v1/Run/bytedance/seedream-5-5-uncensored-advanced"
    assert kwargs["headers"]["x-signature"] == hmac.new(b"key", b"secret1234", hashlib.sha256).hexdigest()
    assert (kwargs["json"]["width"], kwargs["json"]["height"]) == ("1360", "768")


async def test_wiro_refuses_filtered_requests():
    with pytest.raises(ImageGenError, match="no safety filter"):
        await WiroClient("key", session_factory=Session()).edit(
            "x", [PNG], image_size="square", num_images=1, safe=True
        )


async def test_wiro_reports_failed_task():
    session = Session(
        Response(body={"taskid": "t1"}),
        Response(body={"tasklist": [{"status": "task_cancel", "debugerror": "boom"}]}),
    )
    with pytest.raises(ImageGenError, match="boom"):
        await WiroClient("key", session_factory=session, poll_interval=0).generate(
            "x", image_size="square", num_images=1
        )


@pytest.mark.parametrize("client", [FalClient(""), VeniceImageClient(""), WiroClient("")])
async def test_missing_key_is_reported(client):
    with pytest.raises(ImageGenError, match="is not set"):
        await client.generate("x", image_size="square", num_images=1)


async def test_http_error_is_reported():
    client = VeniceImageClient("key", session_factory=Session(Response(status=402, body="no balance")))
    with pytest.raises(ImageGenError, match="402"):
        await client.generate("x", image_size="square", num_images=1)
