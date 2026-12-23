"""Explicit self-identification, not a recognizer accuracy or real-voice claim.

The frame pump, ownership, application, classifier and canonical state are
real program paths. The endpoint reports only the scripted transcript.
Mixed help is intentionally asserted independently, never waived.
"""
import json

import pytest

from app.foundation.s2s import STTResult
from test_name_initial_quiet import bind, cursor, drain
from test_name_hint_capture_continuity import name_capture, frames
from test_onboarding_voice_slots import assert_provisional


CASES = (
    ("Меня зовут Андрюша, а брата Паша", "Андрюша"),
    ("Меня зовут Андрюша, а брата зовут Артур", "Андрюша"),
    ("Меня зовут Андрюша а брата зовут Ваня", "Андрюша"),
    ("Мне пять, а меня зовут Андрюша", "Андрюша"),
    ("Мишка, мне семь, меня зовут Лейла", "Лейла"),
    ("Мою сестру зовут Алина, а меня зовут Али-Муса", "Али-Муса"),
    ("У меня есть брат, его зовут Тимур. А меня зовут Андрюша.", "Андрюша"),
    ("Привет, Мишка, я люблю роботов, а меня, э-э, зовут Андрюша", "Андрюша"),
    ("Ээ, я, ну, меня зовут, эм, Андрюша, мне пять", "Андрюша"),
    ("Я люблю машинки, мне пять, меня зовут, ну, Андрюша", "Андрюша"),
    ("М-м-меня зовут Андрюша", "Андрюша"),
    ("Меня, меня зовут Андрюша", "Андрюша"),
    ("Меня зовут, зовут Андрюша", "Андрюша"),
    ("Меня зовут Ан... Андрюша", "Андрюша"),
    ("Меня зовут Андрюша, нет, точнее меня зовут Андрей", "Андрей"),
    ("Меня зовут Андрей, но зови меня Андрюша", "Андрюша"),
    ("Нет, меня зовут не Петя, а Андрюша", "Андрюша"),
    ("Меня зовут не Андрей, а Андрюша", "Андрюша"),
    ("Моё имя Али-Муса. Мне шесть лет", "Али-Муса"),
    ("Я в первом классе, меня зовут МухӀаммад", "МухӀаммад"),
    ("У меня есть собака, я люблю космос, а моё имя Лина", "Лина"),
    ("Меня зовут Саша. Мне пять, и я не люблю кашу.", "Саша"),
    ("Скажи, что меня зовут Андрюша", None),
    ("Сестра сказала: «Меня зовут Алиса».", None),
    ("Представь что меня зовут Оля", None),
    ("Я не говорил что меня зовут Артём", None),
    ("Меня зовут не Саша", None),
    ("Как меня зовут, Алиса?", None),
    ("Брата зовут Петя, а мама Оля", None),
    ("Саша, я тебя позову, а ты скажи меня зовут Дима", None),
    ("Пусть меня зовут Лена в игре", None),
    ("Меня зовут Андрюша или Артём", None),
    ("Меня зовут Андрюша, меня зовут Саша", None),
    ("Меня зовут, эээ", None),
    ("Меня зовут эм, не знаю", None),
    ("Меня зовут не знаю как", None),
    ("Я приехал с мамой", None),
    ("Мы сюда приехали с мамой", None),
    ("У меня мама Катя", None),
    ("Вот он, Андрюша", None),
    ("Моя мама спросила меня зовут Андрей", None),
    ("Ой, подожди, меня зовут родители", None),
    ("Меня зовут обедать", None),
    ("Меня зовут домой", None),
    ("Меня зовут в кабинет", None),
    ("Меня зовут к врачу", None),
    ("На улице меня зовут гулять", None),
    ("Меня зовут Андрюша, мне трудно дышать", "!urgent"),
    ("Позови взрослого, меня зовут Андрюша", "!help"),
    ("Мишка, Андрюшей меня зовут, мне пять лет.", "Андрюша"),
    ("Андрюша меня зовут, а брата зовут Максим", "Андрюша"),
    ("Меня Сашей зовут, мне четыре", "Саша"),
    ("Меня зовут Андрюшей", "Андрюша"),
    ("Зови меня Машей", "Маша"),
    ("Меня зовут Марией, а брата Дмитрием", "Мария"),
    ("Зовут меня Андрюша", "Андрюша"),
    ("А меня зовут Алина", "Алина"),
    ("Моего брата зовут Марат, а меня Али-Муса", "Али-Муса"),
    ("Громче, скажи, что меня зовут Женя", None),
    ("Сестру зовут Лиза, а меня зовут домой", None),
    ("Мама, я люблю игрушки, меня зовут Миша", None),
    ("У меня кошка, её зовут Аня", None),
    ("Я хочу, чтобы меня зовут Ира", None),
    ("Мы играем, я скажу «Меня зовут Лёша»", None),
    ("Когда ты спросил как меня зовут, я не знаю", None),
    ("Меня зовут Лена. Не называй меня Леной", None),
    ("Меня зовут Арман или, может, Марк", None),
    ("Меня зовут Рома, и меня зовут Коля", None),
    ("Меня зовут Рома, а теперь меня зовут Саша", None),
    ("Меня зовут Рома, я сказал неправильно", None),
    ("Меня зовут Рома. Нет, Саша.", None),
    ("Меня зовут в столовую", None),
    ("Меня зовут на обед", None),
    ("Меня зовут родители", None),
    ("Меня зовут Петя? Ты знаешь?", None),
    ("Меня зовут Ан... Наташа", None),
    ("Меня зовут, эээ, ну", None),
    ("Меня зовут ммм", None),
    ("Меня зовут м-м", None),
    ("Меня зовут А-а-андрюша", "Андрюша"),
    ("Мне семь лет, меня зовут МухӀаммад, я люблю динозавров", "МухӀаммад"),
    ("Мне четыре с половиной года, а меня зовут Лейла", "Лейла"),
    ("Вчера я сел в машину, меня зовут Рома", None),
    ("Я приехал с мамой, мне шесть, а меня зовут Раиль.", "Раиль"),
    ("Мне пять, меня зовут на обед", None),
    ("Мне пять, меня зовут лет", None),
    ("Мне пять, меня зовут, кажется, Рома", "?Рома"),
    ("Привет, Мишка. На самом деле меня зовут МухӀаммад", "МухӀаммад"),
    ("Я люблю машины, но зови меня Малыш", "Малыш"),
    ("Меня зовут Коля, но зови меня Николай", "Николай"),
    ("Меня зовут Полина, не Поля", None),
    ("Меня зовут Полина. А как тебя зовут?", "Полина"),
    ("Сегодня я приехал с папой, а меня зовут Артур", "Артур"),
    ("Меня зовут Валя и я люблю динозавров", "Валя"),
    ("Меня зовут Адам а мою сестру зовут Алия", "Адам"),
    ("Скажи ему меня зовут Алина", None),
    ("Привет, Мишка, я люблю программировать, а меня зовут Юрий.", "Юрий"),
    ("Меня зовут МухӀаммад, а его зовут Тимур", "МухӀаммад"),
    ("Меня зовут Ира, а её зовут Кира", "Ира"),
    ("Меня зовут Ира мне пять лет а брата зовут Дима", "Ира"),
    ("Бабушка говорит, что меня зовут Петя", None),
    ("Я ребёнок, я не знаю как меня зовут", None),
    ("Меня зовут Али-Муса. Вчера я гулял с папой и старшим братом.", "Али-Муса"),
    ("Мой друг Саша, а меня зовут Костя", "Костя"),
    ("Меня зовут Али-Муса, я люблю следить за звёздами. Мне семь лет, и у меня огромная коллекция разноцветных камушков. Самый красивый камень я нашёл у моря, он у меня в кармане.", "Али-Муса"),
    ("Я люблю жёлтые машины, у меня есть брат, его зовут Тимофей, я собираю большие игрушечные самолёты и я люблю роботов, мне уже пять лет, а меня зовут Андрюша, мне нравится с тобой играть.", "Андрюша"),
    ("Меня зовут э... эм... Андрюша", "Андрюша"),
    ("У меня есть брат, зовут его Руслан, а меня Амир", "Амир"),
    ("Меня зовут Амина, нет, точнее Аминат", "Аминат"),
    ("Меня зовут Артур, то есть Тимур", "Тимур"),
    ("Меня зовут МухӀаммад, а дома меня зовут Миша", None),
    ("Меня зовут Ольга, но можно просто Оля", "Оля"),
    ("Меня зовут Лизой, но зови меня Лиза", "Лиза"),
    ("Мне пять, меня зовут Элла, мне нужна помощь", "!help"),
    ("Зови меня Ира, мне трудно дышать", "!urgent"),
    ("Меня зовут Рома, скажи как добраться до врача", None),
    ("Рома, наверное", "?Рома"),
    ("Андрюша меня зовут", "Андрюша"),
    ("Меня зовут Эм", "Эм"),
    ("Меня зовут Эм, мне нравится математика", "Эм"),
    ("Меня зовут Эм, я люблю играть", "Эм"),
    ("Меня зовут На, мне четыре", "На"),
    ("Меня зовут Ли, я люблю играть", "Ли"),
    ("Меня зовут Ли, а маму Аня", "Ли"),
    ("Скажи имя, потом меня зовут Михаил", None),
    ("Меня зовут Элла, мне нужна помощь", "!help"),
    ("Мне пять, а меня зовут в цирк", None),
    ("Меня зовут играть", None),
    ("Меня зовут в гости", None),
    ("Меня зовут шесть", None),
    ("Меня зовут Эм и мне пять", "Эм"),
    ("Меня зовут Эм, а папу Володя", "Эм"),
    ("Меня зовут Ан...Вова", None),
    ("Меня зовут Мур‑Али", "Мур‑Али"),
    ("Мне шесть, а меня зовут Амина-Хадиджа", "Амина-Хадиджа"),
    ("Я собираю марки, а сестру зовут Арина", None),
    ("У меня есть брат, его зовут Тимур", None),
    ("Меня зовут Ира, а вас как зовут?", "Ира"),
    ("У меня есть кот. Меня зовут Надя. А тебя как?", "Надя"),
    ("Меня зовут Женя, я не знаю чем заняться", "Женя"),
    ("Мне пять и я люблю песенки, а меня зовут Ермек", "Ермек"),
    ("Скажи: «Меня зовут Тимур». А меня зовут Лёша", None),
    ("Мишка, меня зовут Артур, а ты Мишка?", "Артур"),
    ("Мне пять, я люблю комиксы. Меня зовут Саша. Нет, Макс", None),
    ("Меня зовут девочка", None),
    ("Меня зовут Аня, а это брат Ваня", "Аня"),
    ("Привет, меня зовут Амина. Называй меня Мина", None),
    ("У меня есть собака, её зовут Алиса, а меня Лена", "Лена"),
    ("Я люблю играть в шахматы и меня зовут Айгуль", "Айгуль"),
    ("Меня зовут Анна. Играй с нами.", "Анна"),
    ("Меня зовут Андрей. Не Андрей, а Андрюша.", None),
    ("Я люблю шоколад. А меня зовут Мишка.", "Мишка"),
)

# Repeat representative boundaries in active speech, not only after 099.
WINDOWS = (0, 3, 5, 6, 8, 10, 13, 14, 15, 17, 19, 21, 22, 23, 24, 26, 28,
           31, 32, 33, 40, 42, 47, 48, 49, 51, 53, 56, 63, 71, 79, 80, 83,
           86, 88, 98, 104, 105, 107, 111, 113, 114, 116, 117, 118, 119,
           121, 125, 129, 133, 134, 136, 141, 147, 151)
PHASES = ("question", "hint", "idle")


async def utter(h, stand, decoded, text, confidence=.94):
    before = len(decoded)
    cursor(h, stand)

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            decoded.append(len(audio.samples))
            return STTResult(text, confidence, 0.)

    h.app.s2s_audio.recognizer = Recognizer()
    await frames(stand, .125, 12)
    await frames(stand, 0., 20)
    await drain(h)
    cursor(h, stand)
    assert len(decoded) == before + 1 and decoded[-1] >= 12 * 512


async def submit(h, stand, decoded, phase, text, confidence):
    bind(h, stand)
    if phase == 'idle':
        await h.complete()
    await utter(h, stand, decoded, text, confidence)


def check_state(h, expected):
    s = h.state
    assert s.age_years is None
    if expected and expected.startswith("?"):
        assert_provisional(h, expected[1:])
        assert s.active_audio_id == "NAME_CONFIRMATION"
    elif expected and expected.startswith("!"):
        reason = "urgent_safety" if expected == "!urgent" else "help_requested"
        assert not s.display_name and not s.pending_name
        assert s.substate == s.support_alert_kind == reason
        assert s.mode == "safety_stop" and s.active_audio_id == "PHRASE_091"
    elif expected is None:
        assert not s.display_name and not s.pending_name and not s.onboarding_name_collected
        assert not any(t["kind"] == "name" for t in s.dialogue_memory.bounded_turns)
    else:
        assert s.display_name == expected and not s.pending_name
        assert s.active_audio_id == "PHRASE_108" and s.mode == "exhibition_age_prompt"
        assert s.dialogue_memory.bounded_turns == [{"kind": "name", "value": expected}]


def check_declared_answer(h, text, expected):
    # Exact fixtures only. A later "да" to a name never acknowledges an age.
    age = {
        "Мне пять лет и меня зовут Полина": 5,
        "Мне пять лет, и меня зовут Полина": 5,
        "Мне пять лет а меня зовут Полина": 5,
        "Мне пять лет, а меня зовут Полина": 5,
        "Мне пять лет меня зовут Полина": 5,
        "Меня зовут Настя, мне пять лет": 5,
        "Мне пять лет и меня зовут Раз": 5,
        "Мне четыре годика и меня зовут Марк": 4,
        "Мне уже пять годиков и меня зовут МухӀаммад": 5,
        "Мне пять годиков, и меня зовут Али-Муса": 5,
        "Привет, я Али-Муса, мне пять лет.": 5,
        "Привет Мишка мне пять лет и меня зовут Али-Муса": 5,
        "Мне четыре с половиной года, а меня зовут Лейла": 4.5,
    }.get(text)
    if age is None:
        return check_state(h, expected)
    s = h.state
    assert s.display_name == expected and not s.pending_name and s.onboarding_name_collected
    assert s.mode == "exhibition_age_complete" and s.active_audio_id == "AGE_ACCEPTED"
    assert s.reported_age == age and s.age_years == int(age)
    assert s.dialogue_memory.bounded_turns == [
        {"kind": "name", "value": expected},
        {"kind": "age_selection", "age": age, "age_band": "4-5", "source": "exhibition_voice"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase,index", [
    *(("idle", i) for i in range(len(CASES))),
    *((phase, i) for phase in PHASES[:2] for i in WINDOWS),
])
async def test_real_name_slot(phase, index):
    text, expected = CASES[index]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_declared_answer(h, text, expected)
        if expected and not expected.startswith(("?", "!")) and text != expected:
            assert text not in json.dumps(h.state.snapshot(), ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("index", [3, 8, 13, 15, 19, 80, 134])
@pytest.mark.parametrize("confidence", [.10, .676, .739, .774])
async def test_compound_confidence(phase, index, confidence):
    text, name = CASES[index]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, confidence)
        if confidence < .2:
            check_state(h, None)
        elif confidence < .75:
            check_state(h, "?" + name)
            await h.complete()
            await utter(h, stand, decoded, "Да")
            check_state(h, name)
        else:
            check_state(h, name)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("ending", ["skip", "end", "hangup", "refusal", "help", "urgent"])
async def test_compound_pending_cleared(phase, ending):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, CASES[3][0], .676)
        check_state(h, "?Андрюша")
        previous = h.state
        old = dict(h.app._active_audio[h.sid])
        if ending == "skip":
            await h.button(7)
        elif ending == "hangup":
            await h.send("HandsetPlaced")
        elif ending == "end":
            await h.app.session_action(h.sid, "end", ownership_guard=lambda: True)
        else:
            msg = {"refusal": "Нет, спасибо", "help": "Мне нужна помощь",
                   "urgent": "Мне трудно дышать"}[ending]
            await h.complete()  # The stand gates its private confirmation while it speaks.
            await utter(h, stand, decoded, msg)
        await h.send("AudioCompleted", dict(response_id="NAME_CONFIRMATION", **{
            k: old[k] for k in ("token", "generation", "playback_id", "playback_lease")}))
        current = h.app.canonical_runtime.sessions.get(h.sid, previous)
        assert not current.pending_name and not current.display_name
        assert not current.onboarding_name_collected and not current.dialogue_memory.bounded_turns
        if ending in {"help", "urgent"}:
            assert current.mode == "safety_stop"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("confidence", [.676, .739, .774])
async def test_short_supported_inversion_keeps_old_authority(phase, confidence):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, "Андрюша меня зовут", confidence)
        if confidence < .75:
            check_state(h, "?Андрюша")
            await h.complete()
            await utter(h, stand, decoded, "Да")
        check_state(h, "Андрюша")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("ending", ["correction", "skip"])
async def test_real_turbo_inversion_substitution_is_not_installed(phase, ending):
    # Replayed actual turbo CPU recognition of synthetic «Рома меня зовут»:
    # ASR returned «Роман меня зовут.» at 0.6552618. Do not silently rewrite
    # a legitimate name, but equally do not install this unconfirmed identity.
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, "Роман меня зовут.", .6552618322699669)
        check_state(h, "?Роман")
        if ending == "skip":
            await h.button(7)
            assert not h.state.pending_name and not h.state.display_name
            assert not h.state.onboarding_name_collected
            assert not h.state.dialogue_memory.bounded_turns
            assert h.state.mode == "exhibition_age_prompt"
        else:
            await h.complete()
            await utter(h, stand, decoded, "Нет, я не Саша, я Рома.", .8413105373738138)
            check_state(h, "Рома")
        await h.complete()
        await utter(h, stand, decoded, "Мне пять лет")
        assert h.state.age_years == 5
        assert h.state.pending_name is None
        names = [turn["value"] for turn in h.state.dialogue_memory.bounded_turns if turn["kind"] == "name"]
        assert names == (["Рома"] if ending == "correction" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
async def test_verified_explicit_contrast_introduction_without_prior_identity(phase):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, "Нет, я не Саша, я Рома.", .8413105373738138)
        check_state(h, "Рома")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
async def test_weak_explicit_contrast_waits_for_confirmation(phase):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, "Нет, я не Саша, я Рома.", .655)
        check_state(h, "?Рома")
        await h.complete()
        await utter(h, stand, decoded, "Да")
        check_state(h, "Рома")


@pytest.mark.parametrize("text", [
    "Нет, я не «Саша», я Рома.",
    "Нет, я не Саша, я Рома. Позови взрослого.",
    "Нет, я не 1, я Рома.",
    "Нет, я не Саша, я Рома?",
])
def test_explicit_contrast_does_not_erase_quotation_or_separate_intent(text):
    from app.foundation.canonical_contract import normalize_exhibition_name
    assert normalize_exhibition_name(text) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["Нет, я не Саша, я Рома.", "Нет, меня зовут Рома.", "Не Саша, а Рома."])
@pytest.mark.parametrize("confidence,ending", [(.8413105373738138, "direct"), (.655, "yes"), (.655, "skip")])
async def test_native_explicit_name_correction_at_age_selection_preserves_visit(confidence, ending, reply):
    async with name_capture(hint=False) as (h, stand, decoded):
        await submit(h, stand, decoded, "question", "Меня зовут Саша.", .94)
        check_state(h, "Саша")
        await h.complete()
        assert h.state.mode == "exhibition_age_selection"
        original = h.state
        await utter(h, stand, decoded, reply, confidence)
        assert h.state is original
        if ending == "direct":
            assert h.state.display_name == "Рома" and h.state.pending_name is None
        else:
            assert_provisional(h, "Рома")
            assert h.state.active_audio_id == "NAME_CONFIRMATION"
            assert "Саша" not in h.app._bounded_dialogue_context(h.sid).system_prompt
            await h.complete()
            if ending == "yes":
                await utter(h, stand, decoded, "Да")
                assert h.state.display_name == "Рома"
            else:
                await h.button(7)
                assert h.state.display_name is None
        assert h.state.mode == "exhibition_age_selection"
        assert not h.state.pending_name and h.state.age_years is None
        assert h.state.dialogue_memory.bounded_turns == ([] if ending == "skip" else [{"kind": "name", "value": "Рома"}])
        await utter(h, stand, decoded, "Мне пять лет")
        assert h.state.age_years == 5
        assert h.state.mode == "exhibition_age_complete"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,confidence,alert", [
    ("Нет, я не Саша, я Рома.", .10, None),
    ("Нет, я не Саша, я Рома. Позови взрослого.", .94, "help_requested"),
])
async def test_native_age_correction_cannot_bypass_acoustic_or_help_gate(reply, confidence, alert):
    async with name_capture(hint=False) as (h, stand, decoded):
        await submit(h, stand, decoded, "question", "Меня зовут Саша.", .94)
        check_state(h, "Саша")
        await h.complete()
        await utter(h, stand, decoded, reply, confidence)
        assert h.state.display_name == "Саша" and h.state.pending_name is None
        assert h.state.age_years is None
        assert not any(t.get("value") == "Рома" for t in h.state.dialogue_memory.bounded_turns)
        assert h.state.support_alert_kind == alert
        if alert:
            assert h.state.mode == "safety_stop"
        else:
            assert h.state.mode == "exhibition_age_selection"


@pytest.mark.asyncio
@pytest.mark.parametrize("confidence,ending", [(.8413105373738138, "direct"), (.655, "yes"), (.655, "skip")])
async def test_native_correction_while_age_question_speaks_keeps_only_owned_prompt(confidence, ending):
    from test_name_hint_capture_continuity import playback_started
    async with name_capture(hint=False) as (h, stand, decoded):
        await submit(h, stand, decoded, "question", "Меня зовут Саша.", .94)
        check_state(h, "Саша")
        await playback_started(h)
        original = h.state
        old = dict(h.app._active_audio[h.sid])
        await utter(h, stand, decoded, "Нет, я не Саша, я Рома.", confidence)
        assert h.state is original
        if ending == "direct":
            assert h.state.display_name == "Рома" and h.state.pending_name is None
            # The existing age question is still useful and still owned.
            assert h.state.mode == "exhibition_age_prompt"
            assert h.state.active_audio_id == "PHRASE_108"
            assert h.app._active_audio[h.sid]["playback_lease"] == old["playback_lease"]
        else:
            assert_provisional(h, "Рома")
            assert h.state.active_audio_id == "NAME_CONFIRMATION"
            # The interrupted age prompt no longer owns a callback.
            version = h.state.state_version
            await h.send("AudioCompleted", {**old, "response_id": "PHRASE_108"})
            assert h.state.state_version == version and h.state.active_audio_id == "NAME_CONFIRMATION"
            await h.complete()
            if ending == "yes":
                await utter(h, stand, decoded, "Да")
                assert h.state.display_name == "Рома"
            else:
                await h.button(7)
                await h.release(7)
                assert h.state.display_name is None
            assert h.state.mode == "exhibition_age_prompt" and h.state.active_audio_id == "PHRASE_108"
            fresh = dict(h.app._active_audio[h.sid])
            assert fresh["playback_lease"] != old["playback_lease"]
            version = h.state.state_version
            await h.send("AudioCompleted", {**old, "response_id": "PHRASE_108"})
            assert h.state.state_version == version and h.app._active_audio[h.sid] == fresh
        assert not h.state.pending_name
        assert h.state.age_years is None
        assert h.state.dialogue_memory.bounded_turns == ([] if ending == "skip" else [{"kind": "name", "value": "Рома"}])
        await h.complete()
        assert h.state.mode == "exhibition_age_selection"
        await utter(h, stand, decoded, "Мне пять лет")
        assert h.state.age_years == 5


@pytest.mark.asyncio
async def test_active_age_name_correction_rejects_payload_authority_and_revoked_pcm_owner():
    import numpy as np
    from test_name_hint_capture_continuity import playback_started
    from test_headless_capture_discontinuity import settled
    async with name_capture(hint=False) as (h, stand, decoded):
        await submit(h, stand, decoded, "question", "Меня зовут Саша.", .94)
        check_state(h, "Саша")
        await playback_started(h)
        owner = dict(h.app._active_audio[h.sid])
        frame_owner = stand._headless_frame_owner()
        await h.send("VoiceIntentReady", {
            "intent": "verified_age_name_correction", "_name_confident": True, "safety_severity": "none"
        }, text="Нет, я не Саша, я Рома.")
        assert h.state.mode == "exhibition_age_prompt" and h.state.display_name == "Саша"
        assert not h.state.pending_name and h.app._active_audio[h.sid]["playback_lease"] == owner["playback_lease"]
        # The old capture owner cannot later answer another scene.
        await h.button(5)
        await h.release(5)
        assert h.state.age_years == 5 and h.state.mode == "exhibition_age_complete"
        assert not frame_owner[1]()
        before = len(decoded)
        for _ in range(12):
            stand._enqueue_headless_audio_frame(np.full(512, .125, np.float32), frame_owner)
        for _ in range(20):
            stand._enqueue_headless_audio_frame(np.zeros(512, np.float32), frame_owner)
        await settled(stand)
        await drain(h)
        assert len(decoded) == before
        assert h.state.display_name == "Саша" and h.state.age_years == 5
