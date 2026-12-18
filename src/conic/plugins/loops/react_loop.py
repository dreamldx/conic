import asyncio
import time

from loguru import logger

from conic.plugins import Plugin, meta
from conic.types.errors import AbortReason, AbortTurn
from conic.types.messages import (
    AssistantMessage,
    BeforeModelCall,
    Error,
    MessageUpdate,
    ModelRequest,
    ModelResponse,
    SessionEnd,
    StepEnd,
    StepStart,
    ToolCall,
    ToolCallResult,
    ToolCallSpec,
    ToolExecutionEnd,
    ToolExecutionStart,
    TurnEnd,
    TurnStart,
)
from conic.types.steering import SteeringItem

MAX_CONSECUTIVE_TOOL_ERRORS = 5
FAILURE_NOTE = (
    "[System note: the last tool calls failed repeatedly. Do not call any more tools. "
    "Tell the user briefly what went wrong, in their language, and ask how they want to proceed.]"
)
STEP_LIMIT_NOTE = (
    "[System note: the step limit for this turn has been reached. Do not call any more tools. "
    "Tell the user briefly, in their language, what was done, what is left and how they want to proceed.]"
)


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


class ReactLoopPlugin(Plugin):
    Name = "react"
    def __init__(
        self,
        storage_handle,
        tool_schemas: list[dict],
        tool_payload_map: dict[str, type],
        workspace_dir: str = "",
        global_variables: dict | None = None,
        persisted_session_variables: dict | None = None,
        model_timeout: float = 120,
        max_consecutive_errors: int = MAX_CONSECUTIVE_TOOL_ERRORS,
    ):
        self._storage = storage_handle
        self._tool_schemas = tool_schemas
        self._tool_payload_map = tool_payload_map
        self._global_variables = global_variables if global_variables is not None else {}
        self._session_variables = {
            "tokens_used": 0,
            "turn_count": 0,
            **(persisted_session_variables or {}),
            "workspace_dir": workspace_dir,
        }
        self._model_timeout = model_timeout
        self._max_consecutive_errors = max_consecutive_errors
        self._bus = None

    def register(self, bus) -> None:
        self._bus = bus
        bus.create_mailbox("steering.high", SteeringItem)
        bus.create_mailbox("steering.low", SteeringItem)

    def _format_tool_status(self, call: ToolCallSpec) -> str:
        args = ", ".join(f"{k}={v!r}" for k, v in call.args.items() if v != "" and v != [])
        return f"🔧 {call.name}({args})"

    def _inject(self, items: list[SteeringItem], turn_id: int) -> int:
        count = 0
        for item in items:
            for entry in item.to_history_entries():
                self._storage.append_message(entry, turn_id)
                count += 1
        return count

    async def _call_model(self, messages: list[dict], tools: list[dict], variables: dict) -> tuple[ModelResponse, int]:
        started = time.monotonic()
        try:
            response: ModelResponse = await asyncio.wait_for(
                self._bus.request(
                    meta.ModelRequestEvent,
                    ModelRequest(messages=messages, tools=tools, stream_updates=True, variables=variables),
                ),
                timeout=self._model_timeout,
            )
        except TimeoutError:
            raise AbortTurn("model call timed out", reason=AbortReason.MODEL_TIMEOUT)
        model_ms = _elapsed_ms(started)
        return await self._bus.chain(meta.ModelResponseEvent, response), model_ms

    async def _wrap_up(self, note: str, fallback: str, turn_id: int, variables: dict) -> None:
        ctx = await self._bus.chain(
            meta.BeforeModelCallEvent,
            BeforeModelCall(messages=self._storage.load_history(), tools=[], variables=variables),
        )
        response, model_ms = await self._call_model(
            [*ctx.messages, {"role": "user", "content": note}], [], variables
        )
        out = await self._bus.chain(
            meta.AssistantMessageEvent,
            AssistantMessage(text=response.text or fallback, variables=variables),
        )
        self._storage.append_message({"role": "assistant", "content": out.text}, turn_id, duration_ms=model_ms)

    async def run_loop(self) -> None:
        bus = self._bus
        while True:
            await bus.wait_multiply_mailbox("steering.high", "steering.low")
            high = await bus.drain("steering.high")
            low = await bus.drain("steering.low")
            if not high and not low:
                continue
            if any(item.is_turn_abort() for item in high):
                await self._finalize_session()
                return
            try:
                await self._run_turn(high, low)
            except AbortTurn as exc:
                if exc.reason.ends_session:
                    await self._finalize_session()
                    return
                # else (e.g. ModelTimeout): _run_turn already emitted
                # ErrorEvent/TurnEndEvent — go back to idle and keep looping.

    async def _finalize_session(self) -> None:
        await self._bus.chain(meta.SessionEndEvent, SessionEnd(reason="agent_stop"))

    async def _run_turn(self, high: list[SteeringItem], low: list[SteeringItem]) -> None:
        bus = self._bus
        self._session_variables["turn_count"] += 1
        turn_id = self._session_variables["turn_count"]
        variables: dict = {
            "global": self._global_variables,
            "session": self._session_variables,
            "turn": {},
        }
        variables["turn"]["steering_count"] = self._inject([*high, *low], turn_id)

        await bus.chain(meta.TurnStartEvent, TurnStart(variables=variables))
        step_index = 0
        consecutive_errors = 0
        try:
            while True:
                this_step = step_index
                variables["turn"]["step_count"] = this_step
                if consecutive_errors >= self._max_consecutive_errors:
                    await self._wrap_up(FAILURE_NOTE, "Tool calls kept failing, so I stopped.", turn_id, variables)
                    break
                try:
                    await bus.chain(meta.StepStartEvent, StepStart(step_index=this_step, variables=variables))
                except AbortTurn as exc:
                    if exc.reason is not AbortReason.STEP_LIMIT:
                        raise
                    logger.info("turn reached its step limit: {}", exc)
                    await self._wrap_up(STEP_LIMIT_NOTE, f"Stopped: {exc}", turn_id, variables)
                    break
                step_index += 1
                history = self._storage.load_history()
                ctx = await bus.chain(
                    meta.BeforeModelCallEvent,
                    BeforeModelCall(messages=history, tools=self._tool_schemas, variables=variables),
                )
                response, model_ms = await self._call_model(ctx.messages, ctx.tools, variables)

                if not response.tool_calls:
                    out = await bus.chain(
                        meta.AssistantMessageEvent,
                        AssistantMessage(text=response.text or "", variables=variables),
                    )
                    self._storage.append_message(
                        {"role": "assistant", "content": out.text}, turn_id, duration_ms=model_ms
                    )

                    # checkpoint: drain high once the answer is already in
                    # history, so a stop that lands right as the model
                    # finishes doesn't throw the completed answer away.
                    drained_high = await bus.drain("steering.high")
                    if any(item.is_turn_abort() for item in drained_high):
                        raise AbortTurn("user requested stop", reason=AbortReason.USER_ABORT)

                    if drained_high:
                        self._inject(drained_high, turn_id)
                        await bus.chain(meta.StepEndEvent, StepEnd(step_index=this_step, variables=variables))
                        continue
                    await bus.chain(meta.StepEndEvent, StepEnd(step_index=this_step, variables=variables))
                    break

                self._storage.append_message(response.raw_message, turn_id, duration_ms=model_ms)
                for call in response.tool_calls:
                    original_id = call.id
                    tool_started = time.monotonic()
                    failed = True
                    try:
                        if call.error:
                            raise ValueError(call.error)
                        call_ctx = await bus.chain(
                            meta.ToolCallEvent, ToolCall(call=call, variables=variables)
                        )
                        payload_cls = self._tool_payload_map[call_ctx.call.name]
                        payload = payload_cls(**call_ctx.call.args)
                        await bus.chain(
                            meta.ToolExecutionStartEvent,
                            ToolExecutionStart(call=call_ctx.call, variables=variables),
                        )
                        await bus.chain(
                            meta.MessageUpdateEvent,
                            MessageUpdate(text=self._format_tool_status(call_ctx.call)),
                        )
                        result: ToolCallResult = await bus.request(meta.ToolCallRequestEvent, payload)
                        await bus.chain(
                            meta.ToolExecutionEndEvent,
                            ToolExecutionEnd(call=call_ctx.call, result=result, variables=variables),
                        )
                        result = await bus.chain(meta.ToolCallResultEvent, result)
                        failed = result.error is not None
                        content = result.output if result.error is None else f"Error: {result.error}"
                    except AbortTurn:
                        raise
                    except Exception as exc:
                        logger.warning("tool call failed name={} error={}", call.name, exc)
                        content = f"Error: {exc}"
                    consecutive_errors = consecutive_errors + 1 if failed else 0
                    self._storage.append_message(
                        {"role": "tool", "tool_call_id": original_id, "content": content},
                        turn_id,
                        duration_ms=_elapsed_ms(tool_started),
                    )

                # checkpoint: drain high once every tool_call in this step has
                # finished and has a matching tool_result in history (never
                # mid-loop, so an abort here never leaves a dangling
                # tool_calls/tool_result pairing).
                tool_high = await bus.drain("steering.high")
                if any(item.is_turn_abort() for item in tool_high):
                    raise AbortTurn("user requested stop", reason=AbortReason.USER_ABORT)
                if self._inject(tool_high, turn_id):
                    consecutive_errors = 0

                await bus.chain(meta.StepEndEvent, StepEnd(step_index=this_step, variables=variables))
        except AbortTurn as exc:
            if exc.reason is AbortReason.USER_ABORT:
                await bus.chain(meta.TurnEndEvent, TurnEnd(variables=variables))
                raise
            elif exc.reason is AbortReason.MODEL_TIMEOUT:
                await bus.chain(meta.ErrorEvent, Error(exc=exc, variables=variables))
                await bus.chain(meta.TurnEndEvent, TurnEnd(variables=variables))
                raise
            else:
                logger.info("turn aborted: {}", exc)
                await bus.chain(meta.ErrorEvent, Error(exc=exc, variables=variables))
                return
        except Exception as exc:
            logger.exception("turn failed with unexpected error")
            await bus.chain(meta.ErrorEvent, Error(exc=exc, variables=variables))
            return
        finally:
            self._storage.save_variables(self._session_variables)

        await bus.chain(meta.TurnEndEvent, TurnEnd(variables=variables))
        self._inject(await bus.drain("steering.low"), turn_id)
