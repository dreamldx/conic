import json

import pytest

from conic.core.attachments import NO_CAPTION
from conic.core.bus import MessageBus, infer_payload_type
from conic.imagegen import ImageGenError, ImageStore
from conic.plugins import meta
from conic.plugins.tools.image import (
    EditImageCall,
    EditImageToolPlugin,
    GenerateImageCall,
    GenerateImageToolPlugin,
)
from conic.types.messages import BuildSystemPrompt, ImagesGenerated

PNG = b"\x89PNG data"


class FakeClient:
    def __init__(self):
        self.calls = []

    async def generate(self, prompt, **kwargs):
        self.calls.append(("generate", prompt, kwargs))
        return [PNG]

    async def edit(self, prompt, references, **kwargs):
        self.calls.append(("edit", references, kwargs))
        return [PNG]


class FailingClient:
    async def generate(self, prompt, **kwargs):
        raise ImageGenError("boom")


@pytest.fixture
def setup(tmp_path):
    clients = {"fal": FakeClient(), "venice": FakeClient(), "wiro": FakeClient()}
    store = ImageStore(tmp_path)
    bus = MessageBus()
    sent = []

    async def collect(msg: ImagesGenerated):
        sent.extend(msg.paths)

    bus.on_chain(meta.ImagesGeneratedEvent, collect)
    generate = GenerateImageToolPlugin(clients=clients, store=store, default_provider="fal")
    edit = EditImageToolPlugin(clients=clients, store=store, default_provider="fal")
    generate.register(bus)
    edit.register(bus)
    return clients, store, bus, sent


def refs(result):
    return json.loads(result.output)["image_urls"]


async def test_generate_uses_default_provider_and_delivers_images(setup):
    clients, store, bus, sent = setup

    result = await bus.request(meta.ToolCallRequestEvent, GenerateImageCall(prompt="a cat", num_images=9))

    assert clients["fal"].calls[0][2]["num_images"] == 4
    assert clients["fal"].calls[0][2]["safe"] is False
    assert [path.name for path in sent] == refs(result)
    assert store.is_trusted(refs(result)[0])


async def test_edit_of_generated_image_stays_unfiltered(setup):
    clients, _, bus, _ = setup
    first = await bus.request(meta.ToolCallRequestEvent, GenerateImageCall(prompt="a cat"))

    second = await bus.request(
        meta.ToolCallRequestEvent, EditImageCall(prompt="blue", image_urls=refs(first), provider="wiro")
    )

    assert clients["wiro"].calls[0] == ("edit", [PNG], {"image_size": "square_hd", "num_images": 1,
                                                        "resolution": None, "safe": False})
    assert refs(second)[0].startswith("gen-")


async def test_edit_of_external_image_is_filtered_and_stays_filtered(setup):
    clients, store, bus, _ = setup

    first = await bus.request(
        meta.ToolCallRequestEvent,
        EditImageCall(prompt="hat", image_urls=["https://example.com/p.png"], provider="venice"),
    )
    second = await bus.request(
        meta.ToolCallRequestEvent, EditImageCall(prompt="more", image_urls=refs(first), provider="venice")
    )

    assert [call[2]["safe"] for call in clients["venice"].calls] == [True, True]
    assert not store.is_trusted(refs(first)[0])
    assert not store.is_trusted(refs(second)[0])


@pytest.mark.parametrize("reference", ["../secret.png", "gen-missing.png", "C:/x.png", "file:///x.png"])
async def test_edit_rejects_unknown_references(setup, reference):
    clients, _, bus, _ = setup

    result = await bus.request(meta.ToolCallRequestEvent, EditImageCall(prompt="x", image_urls=[reference]))

    assert "Not a known image" in result.error
    assert not clients["fal"].calls


async def test_edit_requires_references(setup):
    _, _, bus, _ = setup
    result = await bus.request(meta.ToolCallRequestEvent, EditImageCall(prompt="x"))
    assert "at least one image URL" in result.error


async def test_unknown_provider_and_client_failure_are_tool_errors(setup):
    clients, _, bus, _ = setup
    unknown = await bus.request(meta.ToolCallRequestEvent, GenerateImageCall(prompt="x", provider="nope"))
    clients["fal"] = FailingClient()
    failed = await bus.request(meta.ToolCallRequestEvent, GenerateImageCall(prompt="x"))

    assert "Unknown image provider" in unknown.error
    assert "boom" in failed.error


def test_schemas_and_payload_types():
    generate = GenerateImageToolPlugin.schema["function"]["parameters"]
    edit = EditImageToolPlugin.schema["function"]["parameters"]
    assert list(generate["properties"]) == ["prompt", "provider", "image_size", "resolution", "num_images"]
    assert edit["required"] == ["prompt", "image_urls"]
    assert infer_payload_type(GenerateImageToolPlugin.execute) is GenerateImageCall


async def test_prompt_section_tells_model_to_answer_image_questions_directly(setup):
    _, _, bus, _ = setup

    result = await bus.chain(meta.BuildSystemPromptEvent, BuildSystemPrompt(sections={}))

    assert "directly from what you see" in result.sections["image"]
    assert "instead of guessing" in result.sections["image"]
    assert NO_CAPTION in result.sections["image"]
    assert "briefly describe what it shows" in result.sections["image"]
