from types import SimpleNamespace

import pytest

from conic.plugins.models.base import ChatCompletionModelPlugin, parse_tool_call
from conic.types.messages import ModelRequest


@pytest.mark.parametrize("arguments", ["{bad", "[1]"])
def test_invalid_tool_arguments_become_a_call_error(arguments):
    call = parse_tool_call("c1", "bash", arguments)

    assert call.args == {}
    assert "Tool arguments" in call.error


def test_valid_tool_arguments_are_parsed():
    assert parse_tool_call("c1", "bash", '{"command": "ls"}').args == {"command": "ls"}
    assert parse_tool_call("c1", "bash", "").args == {}


async def test_blocking_response_with_bad_arguments_keeps_history_valid():
    dumped = {"role": "assistant", "tool_calls": [{"function": {"name": "bash", "arguments": "{bad"}}]}
    tool_call = SimpleNamespace(id="c1", function=SimpleNamespace(name="bash", arguments="{bad"))
    message = SimpleNamespace(content=None, tool_calls=[tool_call], model_dump=lambda: dumped)

    async def create(**kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    plugin = ChatCompletionModelPlugin(
        model="m", client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )
    response = await plugin.complete(ModelRequest(messages=[], tools=[]))

    assert response.tool_calls[0].error
    assert response.raw_message["tool_calls"][0]["function"]["arguments"] == "{}"
