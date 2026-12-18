from conic.core.attachments import (
    attach_images,
    attached_image_urls,
    format_user_content,
)

URL = "https://cdn.discordapp.com/attachments/1/2/a.png?ex=1"


def test_format_round_trips_urls():
    assert attached_image_urls(format_user_content("look", [URL])) == [URL]
    assert format_user_content("look", []) == "look"
    assert format_user_content("", [URL]).startswith("(image attached, no caption)")


def test_only_current_turn_gets_image_parts():
    content = format_user_content("look", [URL])
    messages = [
        {"role": "user", "content": content},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": content},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": content},
    ]

    result = attach_images(messages)

    assert result[0] == messages[0]
    assert result[2]["content"] == [
        {"type": "text", "text": content}, {"type": "image_url", "image_url": {"url": URL}},
    ]
    assert result[4] == messages[4]
    assert messages[2]["content"] == content
