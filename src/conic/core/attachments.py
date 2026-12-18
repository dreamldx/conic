ATTACHED_IMAGES_HEADER = "[Attached image URL(s), can be passed to edit_image's image_urls:]"
NO_CAPTION = "(image attached, no caption)"


def format_user_content(text: str, image_urls: list[str]) -> str:
    if not image_urls:
        return text
    urls = "\n".join(image_urls)
    return f"{text or NO_CAPTION}\n\n{ATTACHED_IMAGES_HEADER}\n{urls}"


def attached_image_urls(content: object) -> list[str]:
    if not isinstance(content, str):
        return []
    _, header, block = content.rpartition(f"{ATTACHED_IMAGES_HEADER}\n")
    if not header:
        return []
    urls = []
    for line in block.splitlines():
        if not line.startswith("https://"):
            break
        urls.append(line)
    return urls


def _current_turn_start(messages: list[dict]) -> int:
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "assistant" and not messages[index].get("tool_calls"):
            return index + 1
    return 0


def attach_images(messages: list[dict]) -> list[dict]:
    start = _current_turn_start(messages)
    result = list(messages)
    for index in range(start, len(result)):
        message = result[index]
        if message.get("role") != "user":
            continue
        urls = attached_image_urls(message.get("content"))
        if urls:
            parts = [{"type": "text", "text": message["content"]}]
            parts += [{"type": "image_url", "image_url": {"url": url}} for url in urls]
            result[index] = {**message, "content": parts}
    return result
