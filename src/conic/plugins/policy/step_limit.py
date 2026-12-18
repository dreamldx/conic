from conic.plugins import Plugin, meta
from conic.types.errors import AbortReason, AbortTurn
from conic.types.messages import StepStart


class StepLimitPlugin(Plugin):
    Name = "step_limit"
    def __init__(self, max_steps: int):
        self._max_steps = max_steps

    def register(self, bus) -> None:
        bus.on_chain(meta.StepStartEvent, self.check)

    async def check(self, msg: StepStart) -> None:
        if msg.step_index >= self._max_steps:
            raise AbortTurn(f"exceeded max steps ({self._max_steps})", reason=AbortReason.STEP_LIMIT)
