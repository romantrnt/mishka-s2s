"""Voice wording for model-authored Russian speech only, never for speech recognition."""
import re

GENERATED_WORDING_INSTRUCTION = (
    " Не произноси междометие «ого». Обычно лучше сразу ответить по существу. "
    "Когда уместна реакция, отреагируй на конкретную мысль собеседника своими словами, "
    "не заменяй каждую реплику одним и тем же восклицанием."
)
# The story generator does not converse with a listener mid-narration. Keep
# this wording constraint concise so a complete four-part repair draft fits
# the unchanged conservative UTF-8 byte budget.
GENERATED_STORY_WORDING_INSTRUCTION = "Never use the Russian interjection «ого» in the story narration or dialogue."

# Exact Unicode word boundaries, not a suffix replacement. The voice
# spelling may insert a hyphen after the first vowel («о-го», «о-г+о»)
# or put a + before either stressed vowel. Treat + as word-internal at
# the boundaries too: «мн+ого», «дор+ого» are ordinary whole words.
_WORD = r"(?<![\w\u0301+])\+?о\u0301?[-‑]?г\+?о\u0301?(?:[-‑]г\+?о\u0301?)*(?![\w\u0301+])"
_INTERJECTION = re.compile(_WORD, re.IGNORECASE)
_START = re.compile(r"^(\s*)" + _WORD + r"(?:\s*[,!.…:;?—–-]+\s*|\s+)(?=[А-Яа-яЁё])", re.I)

# Only an actual unquoted invitation, with either a terminal mark or a
# small known conversational continuation. Never replace a general noun,
# proper name, quoted title or unrecognized language fragment.
_LIGHT_INVITATION = re.compile(
    r"(?P<lead>^\s*(?:[Дд]авай\s+)?|(?<=[.!?])\s+(?:[Дд]авай\s+)?)"
    r"(?P<verb>[Пп]оиграем|[Сс]ыграем)\s+в\s+света"
    r"(?=[.!?…]|$|(?:,\s*|\s+[—–-]\s+)(?:хорошо|ладно|хочешь)(?:[.!?…]|$)"
    r"|\s+(?:прямо сейчас|сейчас|вместе|ещ[её] немного|ещ[её] раз)(?:[.!?…]|$))"
)
_QUOTE_END = {'«': '»', '„': '“', '“': '”', '‘': '’', '"': '"', "'": "'"}


def _inside_quote(text: str, position: int) -> bool:
    pending: list[str] = []
    for i, char in enumerate(text[:position]):
        # A foreign-language apostrophe within a name/word is not a quote.
        if (char in {"'", "’"} and i > 0 and i + 1 < len(text)
                and text[i - 1].isalnum() and text[i + 1].isalnum()):
            continue
        if pending and char == pending[-1]:
            pending.pop()
        elif char in _QUOTE_END:
            pending.append(_QUOTE_END[char])
    return bool(pending)


def dialogue_wording(text: str) -> str:
    value = without_interjection(text)

    def invitation(match: re.Match[str]) -> str:
        # A sentence boundary inside a quote is not an invitation to the child.
        if _inside_quote(value, match.start("verb")):
            return match.group(0)
        verb = "Поиграем" if match["verb"][0].isupper() else "поиграем"
        return match["lead"] + verb + " со светом"

    return _LIGHT_INVITATION.sub(invitation, value)

def uses_disallowed_interjection(s: str) -> bool:
    return bool(_INTERJECTION.search(s))

def without_interjection(s: str) -> str:
    """Drop a leading filler, keep the thought. Else retain the surprise/quote."""
    if not uses_disallowed_interjection(s):
        return s
    # A model occasionally repeats its opener. Do not leave a second one.
    while (m := _START.match(s)):
        rest = s[m.end():]
        s = m.group(1) + rest[:1].upper() + rest[1:]
    def equivalent(m):
        return "Ничего себе" if m.group().lstrip("+")[0].isupper() or not s[:m.start()].strip() else "ничего себе"
    return _INTERJECTION.sub(equivalent, s)
