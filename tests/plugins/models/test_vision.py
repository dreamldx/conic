from types import SimpleNamespace

import pytest

from conic.core.attachments import format_user_content
from conic.plugins.models.base import ChatCompletionModelPlugin
from conic.services.models import ModelCatalogEntry
from conic.types.messages import ModelRequest

URL = "https://cdn.discordapp.com/a.png"


class Completions:
    def __init__(self):
        self.messages = None

    async def create(self, **kwargs):
        self.messages = kwargs["messages"]
        message = SimpleNamespace(content="ok", tool_calls=None, model_dump=dict)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)


async def send(modalities, variables):
    completions = Completions()
    entry = ModelCatalogEntry(slug="m", input_modalities=modalities)
    plugin = ChatCompletionModelPlugin(
        model="m", client=SimpleNamespace(chat=SimpleNamespace(completions=completions)),
        catalog_lookup=lambda _: [entry],
    )
    messages = [{"role": "user", "content": format_user_content("look", [URL])}]
    await plugin.complete(ModelRequest(messages=messages, tools=[], variables=variables))
    return completions.messages[0]["content"]


async def test_vision_model_receives_image_parts():
    content = await send(["text", "image"], {"turn": {}})
    assert content[1] == {"type": "image_url", "image_url": {"url": URL}}


@pytest.mark.parametrize("modalities, variables", [(["text"], {"turn": {}}), (["text", "image"], {})])
async def test_text_only_model_or_internal_request_stays_text(modalities, variables):
    assert isinstance(await send(modalities, variables), str)
