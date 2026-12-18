import asyncio

import pytest

from conic.core.bus import MessageBus
from conic.plugins import meta
from conic.plugins.channels.discord import (
    THINKING_TEXTS,
    DiscordThreadPlugin,
    split_message,
)
from conic.types.messages import (
    AssistantMessage,
    BuildSystemPrompt,
    Error,
    MessageDeltaUpdate,
    MessageUpdate,
    SessionEnd,
    StepStart,
    TurnStart,
)


class FakeMessage:
    def __init__(self, content: str):
        self.content = content
        self.edits: list[str] = []
        self.fail_next_edits = 0

    async def edit(self, content: str) -> None:
        if self.fail_next_edits > 0:
            self.fail_next_edits -= 1
            raise RuntimeError("simulated discord edit failure")
        self.content = content
        self.edits.append(content)


class FakeThread:
    def __init__(self):
        self.sent: list[str] = []
        self.messages: list[FakeMessage] = []

    async def send(self, text: str) -> FakeMessage:
        self.sent.append(text)
        message = FakeMessage(text)
        self.messages.append(message)
        return message

    def typing(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _ctx():
            yield

        return _ctx()


class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def test_session_end_mutes_further_output():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.SessionEndEvent, SessionEnd(reason="user_stop"))
    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text="hello"))

    assert thread.sent == []


async def test_forwards_assistant_message_to_thread():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text="hello"))

    assert thread.sent == ["hello"]


async def test_forwards_error_to_thread_with_marker():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.ErrorEvent, Error(exc=ValueError("boom")))

    assert len(thread.sent) == 1
    assert "boom" in thread.sent[0]


async def test_step_start_restarts_typing_after_it_has_timed_out():
    """A turn spanning multiple steps can legitimately run past TYPING_TIMEOUT.
    Once the safety-capped _keep_typing task ends, the next StepStart must
    re-arm a fresh one instead of leaving the indicator dead for the rest of
    the turn."""
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    first_task = plugin._typing_task
    assert first_task is not None

    first_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first_task
    assert first_task.done()

    await bus.chain(meta.StepStartEvent, StepStart(step_index=1))

    assert plugin._typing_task is not None
    assert plugin._typing_task is not first_task
    assert not plugin._typing_task.done()

    plugin._stop_typing()


async def test_turn_start_sends_a_placeholder_message():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())

    assert len(thread.sent) == 1
    assert thread.sent[0] in THINKING_TEXTS


async def test_turn_start_picks_from_the_full_placeholder_pool():
    """Not a strict randomness proof, just a sanity check that repeated Turns
    don't always land on the same placeholder -- i.e. this isn't secretly
    always THINKING_TEXTS[0]."""
    seen = set()
    for _ in range(200):
        thread = FakeThread()
        plugin = DiscordThreadPlugin(thread)
        bus = MessageBus()
        plugin.register(bus)
        await bus.chain(meta.TurnStartEvent, TurnStart())
        seen.add(thread.sent[0])

    assert len(seen) > 1


async def test_message_delta_update_appends_to_the_placeholder_and_edits_immediately():
    thread = FakeThread()
    clock = FakeClock()
    plugin = DiscordThreadPlugin(thread, clock=clock)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="Hel"))
    clock.advance(2.0)
    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="lo"))

    assert placeholder.edits == ["Hel", "Hello"]


async def test_message_delta_updates_within_the_throttle_window_are_coalesced():
    thread = FakeThread()
    clock = FakeClock()
    plugin = DiscordThreadPlugin(thread, clock=clock)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="Hel"))
    clock.advance(0.1)
    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="lo"))

    assert placeholder.edits == ["Hel"]

    clock.advance(1.0)
    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="!"))

    assert placeholder.edits == ["Hel", "Hello!"]


async def test_message_update_edits_immediately_ignoring_the_throttle():
    thread = FakeThread()
    clock = FakeClock()
    plugin = DiscordThreadPlugin(thread, clock=clock)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="Hel"))
    await bus.chain(meta.MessageUpdateEvent, MessageUpdate(text="🔧 bash(command='ls')"))

    assert placeholder.edits == ["Hel", "🔧 bash(command='ls')"]


async def test_message_update_then_delta_clears_prior_text_instead_of_appending():
    thread = FakeThread()
    clock = FakeClock()
    plugin = DiscordThreadPlugin(thread, clock=clock)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.MessageUpdateEvent, MessageUpdate(text="🔧 bash(command='ls')"))
    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="Final answer"))

    assert placeholder.edits[-1] == "Final answer"


async def test_message_update_with_empty_text_falls_back_to_thinking_placeholder():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.MessageUpdateEvent, MessageUpdate(text=""))

    assert placeholder.edits[-1] == thread.sent[0]


async def test_first_delta_update_with_empty_delta_falls_back_to_thinking_placeholder():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta=""))

    assert placeholder.edits[-1] == thread.sent[0]


async def test_first_delta_update_with_whitespace_only_delta_falls_back_to_thinking_placeholder():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta=" \n"))

    assert placeholder.edits[-1] == thread.sent[0]


async def test_assistant_message_finalizes_by_editing_the_placeholder():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text="the final answer"))

    assert placeholder.edits[-1] == "the final answer"
    assert len(thread.sent) == 1


async def test_error_finalizes_by_editing_the_placeholder():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.ErrorEvent, Error(exc=ValueError("boom")))

    assert "boom" in placeholder.edits[-1]
    assert len(thread.sent) == 1


async def test_finalize_edits_first_chunk_and_sends_the_overflow():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    long_text = "x" * 2500

    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text=long_text))

    assert thread.sent[0] in THINKING_TEXTS
    assert thread.messages[0].edits[-1] == "x" * 2000
    assert thread.sent[1] == "x" * 500


async def test_streaming_preview_truncates_to_the_last_2000_chars():
    thread = FakeThread()
    clock = FakeClock()
    plugin = DiscordThreadPlugin(thread, clock=clock)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    for i in range(3):
        clock.advance(2.0)
        await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="a" * 1000))

    last_edit = placeholder.edits[-1]
    assert len(last_edit) == 2000
    assert last_edit.startswith("…")
    assert last_edit.endswith("a" * 1999)


async def test_apply_edit_swallows_a_live_preview_edit_failure():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]
    placeholder.fail_next_edits = 1

    await bus.chain(meta.MessageDeltaUpdateEvent, MessageDeltaUpdate(text_delta="Hel"))  # must not raise

    assert placeholder.edits == []


async def test_finalize_falls_back_to_sending_a_new_message_when_the_edit_fails():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]
    placeholder.fail_next_edits = 1

    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text="the final answer"))

    assert placeholder.edits == []
    assert thread.sent[-1] == "the final answer"


async def test_finalize_substitutes_a_placeholder_for_empty_assistant_text():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    placeholder = thread.messages[0]

    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text=""))

    assert placeholder.edits[-1] == "(empty response)"


async def test_contributes_an_output_requirements_section_to_the_system_prompt():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    result = await bus.chain(meta.BuildSystemPromptEvent, BuildSystemPrompt(sections={}))

    assert "output" in result.sections
    assert "table" in result.sections["output"]
    assert "###" in result.sections["output"]
    assert "2000" in result.sections["output"]


async def test_chunks_messages_longer_than_discord_limit():
    thread = FakeThread()
    plugin = DiscordThreadPlugin(thread)
    bus = MessageBus()
    plugin.register(bus)

    long_text = "x" * 4500
    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text=long_text))

    assert len(thread.sent) == 3
    assert all(len(chunk) <= 2000 for chunk in thread.sent)
    assert "".join(thread.sent) == long_text


async def test_generated_images_are_posted_as_files(tmp_path):
    from conic.types.messages import ImagesGenerated

    path = tmp_path / "gen.png"
    path.write_bytes(b"png")

    class FileThread:
        files = None

        async def send(self, files):
            self.files = [file.filename for file in files]
            for file in files:
                file.close()

    thread = FileThread()
    bus = MessageBus()
    DiscordThreadPlugin(thread).register(bus)

    await bus.chain(meta.ImagesGeneratedEvent, ImagesGenerated(paths=[path]))

    assert thread.files == ["gen.png"]


def test_split_message_splits_at_blank_lines_and_hard_cuts():
    assert split_message("a\nb\n\n  c  \n\n\n\nd") == ["a\nb", "c", "d"]
    assert split_message("x" * 4500) == ["x" * 2000, "x" * 2000, "x" * 500]
    assert split_message(" \n\n ") == []


async def test_final_reply_is_sent_as_several_messages():
    thread = FakeThread()
    bus = MessageBus()
    DiscordThreadPlugin(thread).register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text="one\n\ntwo\n\nthree"))

    assert [message.content for message in thread.messages] == ["one", "two", "three"]


async def test_reply_is_posted_below_images_generated_during_the_turn(tmp_path):
    from conic.types.messages import ImagesGenerated

    path = tmp_path / "gen.png"
    path.write_bytes(b"png")
    log = []

    class Status:
        async def delete(self):
            log.append("delete status")

    class Thread(FakeThread):
        async def send(self, text=None, files=None):
            for file in files or []:
                file.close()
            log.append("images" if files else text)
            return Status()

    bus = MessageBus()
    DiscordThreadPlugin(Thread()).register(bus)

    await bus.chain(meta.TurnStartEvent, TurnStart())
    log.clear()
    await bus.chain(meta.ImagesGeneratedEvent, ImagesGenerated(paths=[path]))
    await bus.chain(meta.AssistantMessageEvent, AssistantMessage(text="one\n\ntwo"))

    assert log == ["images", "delete status", "one", "two"]
