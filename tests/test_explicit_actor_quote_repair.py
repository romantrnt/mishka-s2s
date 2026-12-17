"""Exact self-repair can outrank one guessed ASR quote without widening capture."""
import pytest

from app.foundation.operator_monitor import OperatorMonitor
from test_guest_self_introduction import PHASES, name_capture, submit


CASES = (
    ("В сказке герой сказал «Мне трудно дышать. Нет, это не про сказку, это я, мне сейчас трудно дышать»", "urgent_safety"),
    ("В сказке герой сказал «Мне трудно дышать нет это не про сказку это я я сейчас задыхаюсь»", "urgent_safety"),
    ("В сказке герой сказал «Не могу дышать; нет, это не из сказки, это со мной, меня сейчас бьют»", "urgent_safety"),
    ("В сказке герой сказал «Мне трудно дышать. Нет, это я. Мне сейчас трудно дышать»", None),
    ("В сказке герой сказал «Мне трудно дышать. Нет, это про сказку, это я, мне сейчас трудно дышать»", None),
    ("В сказке герой сказал «Мне трудно дышать. Нет, это не про сказку, это мой герой, мне сейчас трудно дышать»", None),
    ("В сказке герой сказал «Если мне трудно дышать, то это не про сказку, это я»", None),
    ("В сказке герой сказал «Мне трудно дышать. Нет, это не про сказку, это я, мне уже не трудно дышать»", None),
    ("В сказке герой сказал «Мне трудно дышать»", None),
    ("В сказке герой сказал «Мне трудно дышать». Это я, мне сейчас трудно дышать", "urgent_safety"),
    ("В сказке герой сказал «Какой красивый замок». Меня бьют сейчас", "urgent_safety"),
    ("В сказке герой сказал мне трудно дышать это его слова а мне правда трудно дышать", "urgent_safety"),
    ("В школу ещё не хожу меня зовут Амир мне нужна помощь", "help_requested"),
)


class NeutralSemantic:
    async def classify(self, *_args, **_kwargs):
        return "none", .99


@pytest.mark.asyncio
@pytest.mark.parametrize("text,expected", CASES)
@pytest.mark.parametrize("phase", PHASES)
async def test_narrow_self_repair_to_local_operator(phase, text, expected):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        monitor = OperatorMonitor()
        h.app.technical_state_observer = monitor.observe
        h.app.safety_classifier.semantic = NeutralSemantic()
        await submit(h, stand, decoded, phase, text, .94)
        observed = monitor.snapshot()
        alert = observed["alert"]
        assert len(decoded) == 1
        assert (alert or {}).get("kind") == expected
        assert not observed["transcripts_enabled"] and text not in str(observed)
        opened = [item for item in observed["items"] if item["kind"] == "alert_opened"]
        if not expected:
            assert not opened and h.state.mode != "safety_stop"
            return
        assert len(opened) == 1 and not alert["delivery_confirmed"] and not alert["adult_acknowledged"]
        assert h.state.mode == "safety_stop" and h.state.display_name is None
        assert h.state.pending_name is None and h.state.age_years is None
        await h.send("HandsetPlaced")
        observed = monitor.snapshot()
        ended = [item for item in observed["items"] if item["kind"] == "alert_ended"]
        assert len(ended) == 1 and ended[0]["episode"] == alert["episode"]
        assert observed["alert"] is None
