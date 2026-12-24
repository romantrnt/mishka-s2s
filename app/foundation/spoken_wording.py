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

# Exact Unicode word boundaries, not a suffix replacement. Allow optional
# conventional stress marks and the reduplicated exclamation, not other words.
_WORD = r"(?<![\w\u0301])о\u0301?г[+]?о\u0301?(?:[-‑]го\u0301?)*(?![\w\u0301])"
_INTERJECTION = re.compile(_WORD, re.IGNORECASE)
_START = re.compile(r"^(\s*)" + _WORD + r"(?:\s*[,!.…:;?—–-]+\s*|\s+)(?=[А-Яа-яЁё])", re.I)

_LIGHT_INVITATION = re.compile(
    r"(?P<lead>^(?:[Дд]авай )?|(?<=[.!?])\s+(?:[Дд]авай )?)"
    r"(?P<verb>[Пп]оиграем|[Сс]ыграем) в света(?=[.!?…]|$)"
)

def dialogue_wording(text: str) -> str:
    # Correct only an unambiguous game invitation, never someone's name, a
    # quoted title, a story, the child's ASR input or a genitive noun phrase.
    return _LIGHT_INVITATION.sub(lambda m: m['lead'] + m['verb'] + ' со светом',
                                without_interjection(text))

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
        return "Ничего себе" if m.group()[0].isupper() or not s[:m.start()].strip() else "ничего себе"
    return _INTERJECTION.sub(equivalent, s)
