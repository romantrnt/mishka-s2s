"""Deterministic Russian speech copy; never changes structured source values.

Explicit dates, clocks, quantities and ordinal suffixes carry grammar. Bare
numbers use cardinal speech; unknown units/prose are retained, never guessed.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
from num2words import num2words

_DIGITS = ('ноль', 'один', 'два', 'три', 'четыре', 'пять', 'шесть', 'семь', 'восемь', 'девять')
_MONTHS = ('января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября', 'ноября', 'декабря')
# nominative one/few/many, gender, genitive/dative/instrumental/prepositional
# singular/plural; these explicit units avoid a morphology model at synthesis.
_UNITS = {
 'degree': (('градус','градуса','градусов'),'masculine',('градуса','градусов'),('градусу','градусам'),('градусом','градусами'),('градусе','градусах')),
 'percent': (('процент','процента','процентов'),'masculine',('процента','процентов'),('проценту','процентам'),('процентом','процентами'),('проценте','процентах')),
 'meter': (('метр','метра','метров'),'masculine',('метра','метров'),('метру','метрам'),('метром','метрами'),('метре','метрах')),
 'kilometer': (('километр','километра','километров'),'masculine',('километра','километров'),('километру','километрам'),('километром','километрами'),('километре','километрах')),
 'centimeter': (('сантиметр','сантиметра','сантиметров'),'masculine',('сантиметра','сантиметров'),('сантиметру','сантиметрам'),('сантиметром','сантиметрами'),('сантиметре','сантиметрах')),
 'millimeter': (('миллиметр','миллиметра','миллиметров'),'masculine',('миллиметра','миллиметров'),('миллиметру','миллиметрам'),('миллиметром','миллиметрами'),('миллиметре','миллиметрах')),
 'gram': (('грамм','грамма','граммов'),'masculine',('грамма','граммов'),('грамму','граммам'),('граммом','граммами'),('грамме','граммах')),
 'kilogram': (('килограмм','килограмма','килограммов'),'masculine',('килограмма','килограммов'),('килограмму','килограммам'),('килограммом','килограммами'),('килограмме','килограммах')),
 'milligram': (('миллиграмм','миллиграмма','миллиграммов'),'masculine',('миллиграмма','миллиграммов'),('миллиграмму','миллиграммам'),('миллиграммом','миллиграммами'),('миллиграмме','миллиграммах')),
 'liter': (('литр','литра','литров'),'masculine',('литра','литров'),('литру','литрам'),('литром','литрами'),('литре','литрах')),
 'milliliter': (('миллилитр','миллилитра','миллилитров'),'masculine',('миллилитра','миллилитров'),('миллилитру','миллилитрам'),('миллилитром','миллилитрами'),('миллилитре','миллилитрах')),
 'hour': (('час','часа','часов'),'masculine',('часа','часов'),('часу','часам'),('часом','часами'),('часе','часах')),
 'minute': (('минута','минуты','минут'),'feminine',('минуты','минут'),('минуте','минутам'),('минутой','минутами'),('минуте','минутах')),
 'second': (('секунда','секунды','секунд'),'feminine',('секунды','секунд'),('секунде','секундам'),('секундой','секундами'),('секунде','секундах')),
}
_ABBREVIATIONS = {'%':'percent','м':'meter','км':'kilometer','см':'centimeter','мм':'millimeter','г':'gram','кг':'kilogram','мг':'milligram','л':'liter','мл':'milliliter','ч':'hour','мин':'minute','с':'second','сек':'second'}
_ALIASES = dict(_ABBREVIATIONS)
for _name, _unit in _UNITS.items():
    for _forms in (_unit[0], *_unit[2:]):
        for _form in _forms:
            _ALIASES[_form] = _name
_UNIT = r'(?:°\s*[CС]|℃|°|м\s*/\s*с|км\s*/\s*ч|' + '|'.join(sorted(map(re.escape, _ALIASES), key=len, reverse=True)) + ')'
_INT = r'[+\-−–±]?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)'
_NUM = _INT + r'(?:[.,]\d+)?(?:[eE][+\-−]?\d+)?'
_RANGE = rf'{_NUM}\s*[-–—…]\s*{_NUM}'
_FRACTION = rf'{_INT}\s*/\s*\d+'
_MONTH = '(?:' + '|'.join(_MONTHS) + ')'
_TOKEN = re.compile(
 rf'(?<!\w)(?P<date>\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}\.\d{{1,2}}\.\d{{4}})(?!\d)'
 rf'|(?<!\w)(?P<datewords>\d{{1,2}}\s+{_MONTH}(?:\s+\d{{4}}\s+года)?)\b'
 r'|(?<!\w)(?P<clock>(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)(?!\d)'
 rf'|(?<!\w)(?P<quantity>(?:{_RANGE}|{_FRACTION}|{_NUM})\s*{_UNIT})(?!\w)'
 rf'|(?<!\w)(?P<range>{_RANGE})(?!\w)'
 rf'|(?<!\w)(?P<fraction>{_FRACTION})(?!\w)'
 r'|(?<!\w)(?P<ordinal>\d+-(?:го|му|ым|ом|ая|ое|ый|ий|ую|ых|й|я|е|ю|м))(?!\w)'
 rf'|(?<!\w)(?P<number>{_NUM})(?!\w)', re.I)
_QUANTITY = re.compile(rf'(?P<number>{_RANGE}|{_FRACTION}|{_NUM})\s*(?P<unit>{_UNIT})', re.I)
_RANGE_PARTS = re.compile(rf'(?P<a>{_NUM})\s*[-–—…]\s*(?P<b>{_NUM})')


def _case(prefix: str) -> str:
    match = re.search(r'\b(до|от|из|около|после|без|более|менее|к|ко|по|при|о|об|между|с|со)\s*$', prefix, re.I)
    if not match: return 'nominative'
    word = match[1].lower()
    return ('genitive' if word in {'до','от','из','около','после','без','более','менее'} else
            'dative' if word in {'к','ко','по'} else 'prepositional' if word in {'при','о','об'} else 'instrumental')


def _words(raw: str, case='nominative', gender='masculine') -> str:
    value = re.sub(r'[ \u00a0\u202f]', '', raw).replace(',', '.')
    sign = 'плюс-минус ' if value.startswith('±') else 'минус ' if value.startswith(('-', '−', '–')) else 'плюс ' if value.startswith('+') else ''
    value = value.lstrip('+-−–±').replace('−', '-')
    if 'e' in value.lower():
        mantissa, exponent = re.split('[eE]', value)
        if abs(int(exponent)) > 30:
            return sign + _words(mantissa,case,gender) + ' умножить на десять в степени ' + _words(exponent)
        value = format(Decimal(value), 'f')
    try:
        if '/' in value:
            left,right = value.split('/')
            numerator,denominator = int(left),int(right)
            if denominator == 0: return sign + _words(left) + ' делить на ноль'
            denominator_case = 'genitive' if case == 'nominative' and numerator != 1 else case
            return sign + num2words(numerator,lang='ru',gender='feminine',case=case) + ' ' + num2words(denominator,lang='ru',to='ordinal',gender='feminine',case=denominator_case,plural=numerator != 1)
        if '.' in value:
            left,right = value.split('.')
            if case == 'nominative': return sign + num2words(value,lang='ru')
            whole_one = int(left) % 10 == 1 and int(left) % 100 != 11
            whole = {'genitive':('целой','целых'),'dative':('целой','целым'),'instrumental':('целой','целыми'),'prepositional':('целой','целых')}[case][0 if whole_one else 1]
            numerator = int(right)
            return sign + num2words(int(left),lang='ru',gender='feminine',case=case) + ' ' + whole + ' ' + num2words(numerator,lang='ru',gender='feminine',case=case) + ' ' + num2words(10**len(right),lang='ru',to='ordinal',gender='feminine',case=case,plural=numerator != 1)
        if len(value)>1 and value[0]=='0': return sign + ' '.join(_DIGITS[int(c)] for c in value)
        return sign + num2words(int(value),lang='ru',case=case,gender=gender)
    except (ValueError, OverflowError, NotImplementedError, KeyError):
        # Preserve exact precision outside the library's bounded scale vocabulary.
        return sign + ' '.join('запятая' if c=='.' else _DIGITS[int(c)] for c in value)


def _noun(raw: str, unit: str, case: str) -> str:
    forms,gender,*cases = _UNITS[unit]
    clean = re.sub(r'[ \u00a0\u202f]', '', raw).lstrip('+-−–±').replace('−','-')
    if 'e' in clean.lower():
        exponent = int(re.split('[eE]',clean)[1])
        if exponent > 30: return forms[2]
        if exponent < -30: return cases[0][0]
        value = Decimal(clean.replace(',', '.'))
        if value != value.to_integral_value(): return cases[0][0]
        clean = str(int(value))
    if '.' in clean or ',' in clean or '/' in clean: return cases[0][0]
    n = int(clean)
    if case != 'nominative':
        return cases[{'genitive':0,'dative':1,'instrumental':2,'prepositional':3}[case]][0 if n%10==1 and n%100!=11 else 1]
    ending = n % 100
    return forms[0 if ending%10==1 and ending!=11 else 1 if ending%10 in (2,3,4) and ending not in (12,13,14) else 2]


# For these inanimate feminine nouns only a count ending in «одна» changes
# in the accusative. num2words('ru') would otherwise give animate «двух».
def _one(raw: str) -> bool:
    return raw.isdecimal() and raw.endswith('1') and not raw.endswith('11')


_WAIT = re.compile(
    r'\b(?:через|подожди(?:те)?|подожд[её]м|(?:у?держивай|держи)(?:те)?(?:\s+кнопку)?)\s+'
    r'(?:ещ[её]\s+)?(?:\d+\s*(?:ч|час(?:а|ов)?|мин|минут[уы]?)\s+(?:и\s+)?)?$',
    re.I,
)


def _quantity(raw: str, case: str, prefix: str = '') -> str:
    match = _QUANTITY.fullmatch(raw)
    number,unit = match['number'],match['unit'].lower()
    celsius = bool(re.fullmatch(r'°\s*[cс]|℃',unit))
    if celsius and number in {'+0', '-0', '−0', '–0'}:
        number = '0'
    suffix = ' по Цельсию' if celsius else ''
    rate = re.fullmatch(r'(м|км)\s*/\s*(с|ч)',unit)
    if celsius or unit=='°': key='degree'
    elif rate:
        key = 'meter' if rate[1]=='м' else 'kilometer'
        suffix = ' в секунду' if rate[2]=='с' else ' в час'
    else: key=_ALIASES[unit]
    if (key in {'minute', 'second'} and case == 'nominative'
            and _one(number) and _WAIT.search(prefix)):
        noun = 'минуту' if key == 'minute' else 'секунду'
        return f'{_words(number, "accusative", "feminine")} {noun}'
    pair = _RANGE_PARTS.fullmatch(number)
    if pair:
        a = '0' if (celsius and pair['a'] in {'+0', '-0', '−0', '–0'}) else pair['a']
        b = '0' if (celsius and pair['b'] in {'+0', '-0', '−0', '–0'}) else pair['b']
        return f'от {_words(a, "genitive", _UNITS[key][1])} до {_words(b, "genitive", _UNITS[key][1])} {_noun(b,key,"genitive")}{suffix}'
    return f'{_words(number,case,_UNITS[key][1])} {_noun(number,key,case)}{suffix}'


_ARITHMETIC = re.compile(rf'(?<!\w){_NUM}(?:\s*[+−\-×*·÷/:=±]\s*{_NUM})+(?:\s*{_UNIT})?(?!\w)', re.I)
_OPERATORS = {'+':'плюс','-':'минус','−':'минус','×':'умножить на','*':'умножить на','·':'умножить на','÷':'делить на','/':'делить на',':':'делить на','=':'равно','±':'плюс-минус'}

def _equations(text: str) -> str:
    def replace(match):
        raw=match[0]
        if not any(operator in raw.lstrip('+-−–±') for operator in ('=','+','×','*','·','÷')): return raw
        parts=[]; position=0
        while position<len(raw):
            number=re.match(_NUM,raw[position:])
            if number is None: return raw
            rest=raw[position:]
            quantity=_QUANTITY.fullmatch(rest)
            if quantity:
                parts.append(_quantity(rest,'nominative'))
                break
            parts.append(_words(number[0])); position+=number.end()
            if position==len(raw): break
            operator=re.match(r'\s*([+−\-×*·÷/:=±])\s*',raw[position:])
            if operator is None: return raw
            parts.append(_OPERATORS[operator[1]]); position+=operator.end()
        return ' '.join(parts)
    return _ARITHMETIC.sub(replace,text)


# Before unit matching: «12Г» and «12С» could otherwise become grams or seconds.
# The schedule renderer emits a room label without a number marker. Only a
# directly attached uppercase Cyrillic suffix after a room or explicit number label is a letter.
_ROOM_LETTERS = {
    'А': 'а', 'Б': 'бэ', 'В': 'вэ', 'Г': 'гэ', 'Д': 'дэ', 'Е': 'е', 'Ё': 'ё',
    'Ж': 'жэ', 'З': 'зэ', 'И': 'и', 'Й': 'и краткое', 'К': 'ка', 'Л': 'эль',
    'М': 'эм', 'Н': 'эн', 'О': 'о', 'П': 'пэ', 'Р': 'эр', 'С': 'эс', 'Т': 'тэ',
    'У': 'у', 'Ф': 'эф', 'Х': 'ха', 'Ц': 'цэ', 'Ч': 'че', 'Ш': 'ша', 'Щ': 'ща',
    'Ъ': 'твёрдый знак', 'Ы': 'ы', 'Ь': 'мягкий знак', 'Э': 'э', 'Ю': 'ю', 'Я': 'я',
}
_ROOM_ID = re.compile(
    r'(?P<label>(?i:\bкабинет(?:[аеу]|ом)?\s+(?:№\s*|номер\s+)?|\bкаб\.\s*(?:№\s*|номер\s+)?|\bномер\s+|(?<!\w)№\s*))'
    rf'(?P<num>[0-9]{{1,4}})(?P<letter>[{"".join(_ROOM_LETTERS)}{"".join(_ROOM_LETTERS).lower()}])(?=$|\s|[.,!?…;:»)])'
)


# A bare numeral is a count only with evidence in the adjacent word.
# Reuse the optional local lexicon. Never download a model, retain text,
# inflect the source noun, or guess from a guessed/ambiguous word ending.
_NEXT_WORDS = re.compile(r'\s+([а-яё]{1,36})(?![\w-])(?:\s+([а-яё]{1,36})(?![\w-]))?', re.I)
_LABEL = re.compile(r'\b(?:цифр[ауыие]|кнопк[ауыие]|номер|код|пункт|кабинет|этаж|канал)\s+$', re.I)
_KEY = re.compile(r'\b(?:нажми(?:те)?|нажимай(?:те)?|выбери(?:те)?|попробуй(?:те)?|цифр[ауыие]|'
                  r'кнопк[ауыие]|номер|пункт|игра)(?: на)?\s+$', re.I)


def _known_tags(word: str | None):
    if not word:
        return ()
    from .word_game import _morphology
    try:
        morph = _morphology()
        if morph is not None:
            return tuple(p.tag for p in morph.parse(word.casefold()) if p.is_known
                         and not {'Name', 'Surn', 'Patr', 'Abbr', 'Geox', 'Orgn'}.intersection(p.tag.grammemes))
    except (ImportError, OSError, ValueError, RuntimeError):
        pass
    return ()


def _counted_number(raw: str, prefix: str, suffix: str) -> str | None:
    if (not raw.isdecimal() or raw.startswith('0') or raw[-1] not in '12'
            or raw.endswith(('11', '12')) or _LABEL.search(prefix)):
        return None
    following = _NEXT_WORDS.match(suffix)
    if not following:
        return None
    tags = _known_tags(following[1])
    if raw[-1] == '2':
        # Two takes a genitive singular noun. An intervening adjective
        # agrees in the plural and cannot decide gender on its own.
        if any(t.POS == 'ADJF' and t.number == 'plur' for t in tags) and not any(
                t.POS == 'NOUN' and t.number == 'sing' and t.case == 'gent' for t in tags):
            tags = _known_tags(following[2])
        genders = {t.gender for t in tags if t.POS == 'NOUN' and t.number == 'sing' and t.case == 'gent'}
        if genders == {'femn'}:
            return _words(raw, 'nominative', 'feminine')
        return None
    # «одно» is the same in the nominative and accusative. «Одна» is not.
    forms = {(t.gender, t.case == 'accs' and (t.gender == 'femn' or t.animacy == 'anim')) for t in tags
             if t.POS in {'NOUN', 'ADJF'} and t.number == 'sing' and t.case in {'nomn', 'accs'}}
    if len(forms) != 1:
        return None
    gender, accusative = forms.pop()
    if gender == 'masc' and accusative:
        return _words(raw, 'accusative', 'masculine')
    if gender in {'femn', 'neut'}:
        return _words(raw, 'accusative' if accusative else 'nominative',
                      'feminine' if gender == 'femn' else 'neuter')
    return None


def _feminine_ordinal(prefix: str, suffix: str) -> bool:
    if not re.search(r'\b(?:в|во|на|о|об|при|из|от|до|к|ко|с|со)\s+$', prefix, re.I):
        return False
    following = _NEXT_WORDS.match(suffix)
    if not following:
        return False
    if following[1].casefold() == 'комнате':
        return True  # Preserve the original no-lexicon reading.
    tags = _known_tags(following[1])
    if any(t.POS == 'ADJF' and t.number == 'sing' and t.gender == 'femn' for t in tags):
        tags = _known_tags(following[2])
    return {t.gender for t in tags if t.POS == 'NOUN' and t.number == 'sing'
            and t.case in {'gent', 'datv', 'loct', 'ablt'}} == {'femn'}


def _button_with(raw: str, prefix: str, suffix: str) -> bool:
    """A separate с in «нажми 1 с мамой» need not mean 'seconds'."""
    if not re.fullmatch(r'[1-7]\s+с', raw, re.I) or not _KEY.search(prefix):
        return False
    following = _NEXT_WORDS.match(suffix)
    if not following:
        return False
    return following[1].casefold() in {'мамой', 'папой', 'тобой', 'ним', 'ней'} or any(
        t.case == 'ablt' and t.POS in {'NOUN', 'ADJF', 'NPRO'} for t in _known_tags(following[1]))


# The same calendar grammar is used before story segmentation and before TTS.
_MONTH_ABBR = {
    'янв': 1, 'фев': 2, 'февр': 2, 'мар': 3, 'апр': 4, 'июн': 6, 'июл': 7,
    'авг': 8, 'сен': 9, 'сент': 9, 'окт': 10, 'ноя': 11, 'нояб': 11, 'дек': 12,
}
_SHORT_MONTH = '(?:' + '|'.join(_MONTH_ABBR) + r')\.'
_DAY_MONTH = re.compile(rf'\b(\d{{1,2}})\s+({_SHORT_MONTH})(?!\w)', re.I)
_NUMERIC_DATE = r'(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})'
_YEAR_LABEL = re.compile(
    rf'\b(?:(?P<numeric>{_NUMERIC_DATE})|(?P<words>\d{{1,2}}\s+{_MONTH}\s+\d{{4}}))\s+г\.(?!\w)', re.I)
_TIME_LABEL = re.compile(r'\b(\d+)\s+(ч|мин|сек)\.(?=\s)', re.I)
# A dot with no following token may still belong to the abbreviation.
_PENDING_LABEL = re.compile(
    rf'\b(?:\d{{1,2}}\s+{_SHORT_MONTH}|\d+\s+(?:ч|мин|сек)\.|'
    rf'(?:{_NUMERIC_DATE}|\d{{1,2}}\s+(?:{_MONTH}|{_SHORT_MONTH})\s+\d{{4}})\s+г\.)$', re.I)


def _join_label(label: str, tail: str) -> bool:
    # A new line or a capitalized sentence is a real break.
    if re.match(r'[^\S\r\n]+[а-яё]', tail):
        return True
    if label in {'ч', 'мин'}:
        return bool(re.match(r'[^\S\r\n]+\d+\s*(?:мин|сек|с)\b', tail, re.I))
    return label in _MONTH_ABBR and bool(re.match(r'[^\S\r\n]+\d{4}\b', tail))


def _calendar_copy(text: str) -> str:
    def month(m):
        label = m[2][:-1].lower()
        value = m[1] + ' ' + _MONTHS[_MONTH_ABBR[label] - 1]
        tail = text[m.end():]
        return value if _join_label(label, tail) or tail[:1] in (',', ';', ':', '?', '!') else value + '.'

    text = _DAY_MONTH.sub(month, text)

    def year(m):
        # Numeric dates already emit «года». Never reinterpret a bare mass.
        value = m['numeric'] or (m['words'] + ' года')
        tail = text[m.end():]
        return value if _join_label('г', tail) or tail[:1] in (',', ';', ':', '?', '!') else value + '.'

    text = _YEAR_LABEL.sub(year, text)
    return _TIME_LABEL.sub(lambda m: m[0][:-1] if _join_label(m[2].lower(), text[m.end():]) else m[0], text)


def preserve_spoken_label_lines(text: str) -> str:
    """Fold layout whitespace, retaining real line breaks after date/time dots.

    A plain wrap does not create punctuation. Keep the distinction until the
    calendar grammar has decided whether an existing dot ends the sentence.
    """
    if "\n" not in text and "\r" not in text:
        return re.sub(r"\s+", " ", text).strip()

    def space(match):
        gap = match[0]
        if (("\n" in gap or "\r" in gap) and match.start()
                and text[match.start() - 1] == "." and _PENDING_LABEL.search(text[:match.start()])):
            return "\n"
        return " "

    return re.sub(r"\s+", space, text).strip()


def _clock_with_units(raw: str, prefix: str, suffix: str) -> str | None:
    """Give a final unambiguous wall time a spoken ending in Shtorm.

    Keep compact schedules, sub-second and elapsed time, ratios, explicit
    units and generic normalization on the existing digit-preserving path.
    """
    if (raw.count(":") != 1 or not re.fullmatch(r"\s*[.!?…]?\s*", suffix)
            or not re.search(r"\b(?:в|сейчас|уже|на часах|ровно)\s+$", prefix, re.I)
            or re.search(r"\b(?:сч[её]т\w*|соотношени\w*|масштаб\w*|отношени\w*|расписани\w*|"
                         r"при[её]м\w*|запис[ьи]|кабинет\w*|встреч\w*|врач\w*|заняти\w*|процедур\w*)\b",
                         prefix, re.I)
            or re.search(r"\d", prefix)):
        return None
    hour, minute = (str(int(part)) for part in raw.split(":"))
    result = _words(hour) + " " + _noun(hour, "hour", "nominative")
    if minute == "0":
        return result
    if _one(minute) and re.search(r"\bв (?:ровно )?$", prefix, re.I):
        return result + " " + _words(minute, "accusative", "feminine") + " минуту"
    return result + " " + _words(minute, gender="feminine") + " " + _noun(minute, "minute", "nominative")


def normalize_spoken_numbers(text: str, *, flatten_whitespace: bool = False, clock_units: bool = False) -> str:
    """Return a speakable copy, retaining punctuation and nonnumeric words."""
    has_digits = any(c.isdecimal() for c in text)
    if has_digits:
        text = _calendar_copy(text)
    if flatten_whitespace:
        text = re.sub(r"\s+", " ", text).strip()
    if not has_digits:
        return text

    def room(match):
        label = re.sub(r'\bкаб\.\s*', 'кабинет ', match['label'], flags=re.I)
        label = re.sub(r'№\s*', 'номер ', label)
        return f'{label}{_words(match["num"])} {_ROOM_LETTERS[match["letter"].upper()]}'

    # Normalize only the end of the typed schedule. A separated room letter
    # must not become a unit ("12 Г", "12 С", "12 М") or a preposition.
    if text.startswith("Твоё расписание: "):
        text = re.sub(r'(, кабинет [0-9]{1,4})(?:[ \u00a0\u202f]+|[-‑])?([А-ЯЁа-яё])'
                      r'(?=(?:, [1-9][0-9]? этаж)?[.!?…]?$)',
                      lambda m: m[1] + m[2].upper(), text)
        text = re.sub(r', ([1-9][0-9]?) этаж(?=[.!?…]?$)', r', \1-й этаж', text)
    # Signed zero in "от +0 до +5 °C" / "от -0 до +5 °C" should be spoken as plain "ноля".
    text = re.sub(r'(\bот\s+)[+\-−–]0(?=\s+до\s+[+\-−–]?\d+(?:[.,]\d+)?\s*(?:°\s*[cс]|℃))', r'\g<1>0', text, flags=re.I)
    # The typed location ends with e.g. "кабинет 12Г, 2 этаж" or "на 2 этаже".
    text = re.sub(r'(?<!\d)([1-9]\d?)\s+(?i:этаж)(?=$|\s|[.,!?…;:»)])', r'\1-й этаж', text)
    text = re.sub(r'\b(на|в)\s+([1-9]\d?)\s+(этаже)(?=$|\s|[.,!?…;:»)])', r'\1 \2-м \3', text, flags=re.I)
    text = _equations(_ROOM_ID.sub(room, text))
    # Only the standalone ordinal «второй» has the initial cluster, not
    # «два», «двадцать второй», clock readings or a two-metre quantity.
    text = re.sub(r'\b(?:в(?=\s+2-(?:й|м|ом|ое|ую|ый|е|ю)\b)|к(?=\s+2-(?:й|му)\b)|'
                  r'с(?=\s+2-(?:й|го|м|ым)\b))', lambda m: m[0] + 'о', text, flags=re.I)

    def replace(match):
        raw=match[0]; prefix=text[max(0,match.start()-40):match.start()]; case=_case(prefix)
        if re.search(r'\bс(?:о)?\s*$',prefix,re.I) and re.match(r'\s+до\b',text[match.end():],re.I): case='genitive'
        if match['date'] or match['datewords']:
            if match['datewords']:
                parts=raw.split(); day=int(parts[0]); month=_MONTHS.index(parts[1].lower())+1
                year=int(parts[2]) if len(parts)>2 else None
            else:
                parts=raw.split('-' if '-' in raw else '.')
                year,month,day=map(int,parts) if '-' in raw else map(int,reversed(parts))
            try: date(2000 if year is None else year,month,day)
            except ValueError:
                # An invalid date remains a literal sequence, not a fabricated date.
                if match['datewords']:
                    return re.sub(r'\d+', lambda token: _words(token[0]), raw)
                return ' точка '.join(_words(part) for part in re.split(r'[.-]',raw))
            if re.search(r'\b(?:с|со|приём|прием|встреча|занятие|запись)\s*$',prefix,re.I): case='genitive'
            day_case=case if case in {'genitive','dative','instrumental','prepositional'} else 'nominative'
            result=num2words(day,lang='ru',to='ordinal',gender='neuter',case=day_case)+' '+_MONTHS[month-1]
            return result+(f' {num2words(year,lang="ru",to="ordinal",case="genitive")} года' if year else '')
        if match['clock']:
            if clock_units and not text.startswith("Твоё расписание: ") and (
                    time_words := _clock_with_units(raw, prefix, text[match.end():])):
                return time_words
            parts=raw.split(':')
            if len(parts) == 2 and int(parts[0]) == 0 and int(parts[1]) == 0:
                return 'ноль ноль'
            return ' '.join(_words(part,case) if int(part)>=10 else ('ноль ноль' if int(part)==0 else 'ноль '+_words(str(int(part)),case)) if i else _words(str(int(part)),case) for i,part in enumerate(parts))
        if match['quantity']:
            if _button_with(raw, prefix, text[match.end():]):
                return _words(raw[0]) + raw[1:]
            return _quantity(raw, case, prefix)
        if match['range']:
            pair=_RANGE_PARTS.fullmatch(raw)
            return f'от {_words(pair["a"],"genitive")} до {_words(pair["b"],"genitive")}'
        if match['ordinal']:
            number,suffix=raw.lower().split('-')
            gender='feminine' if suffix in {'я','ая','ую','ю'} else 'neuter' if suffix in {'е','ое'} else 'masculine'
            if suffix.lower() == 'й' and _feminine_ordinal(prefix, text[match.end():]):
                gender = 'feminine'
                if case == 'nominative':
                    case = 'prepositional'
            if suffix=='м':
                if re.search(r'\b(?:в|во|на|о|об|при)\s*$',prefix,re.I): case='prepositional'
                elif case!='instrumental': return _words(number)+' эм'
            case={'ю':'accusative','ую':'accusative','го':'genitive','му':'dative','ым':'instrumental','ом':'prepositional','ых':'genitive'}.get(suffix,case)
            return num2words(int(number),lang='ru',to='ordinal',gender=gender,case=case)
        if raw.isdecimal() and case == 'nominative':
            noun = re.match(r'\s+(минуту|секунду|игрушк[ауи])\b', text[match.end():], re.I)
            if noun:
                if noun[1].lower().endswith('у') and _one(raw):
                    return _words(raw, 'accusative', 'feminine')
                return _words(raw, case, 'feminine')
            if agreed := _counted_number(raw, prefix, text[match.end():]):
                return agreed
        return _words(raw,case)
    return _TOKEN.sub(replace,text)


# Keep "каб. 12Г" together even when the current token ends at "каб.".
_SENTENCE = re.compile(r'.+?(?!(?<=\bкаб)\.\s*(?:№|\d|$))[.!?…]+(?=\s|$)', re.S | re.I)

# The spoken copy expands «напр.» to «например». Treat its dot as an
# abbreviation only before a bounded same-line prepositional continuation.
# Do not assume every capitalized address or lowercase line starts a phrase.
_INLINE_EXAMPLE_DOT = re.compile(r"\bнапр\.$", re.I)
_EXAMPLE_SPACE = " \t\u00a0\u202f"
_EXAMPLE_PREPOSITIONS = frozenset({"без", "в", "во", "для", "из", "к", "на", "о", "об", "по",
                                    "под", "про", "с", "со", "у", "через"})


def _continues_spoken_example(tail: str, *, final: bool) -> bool:
    continuation = tail.lstrip(_EXAMPLE_SPACE)
    if not continuation:
        return not final
    # Never join across a new line, punctuation or an unsplit longer token.
    if tail == continuation or not (word := re.match(r"[\w-]+", continuation)):
        return False
    token = word[0]
    if token in _EXAMPLE_PREPOSITIONS:
        after = continuation[word.end():]
        argument = after.lstrip(_EXAMPLE_SPACE)
        if not argument:
            return not final
        return after != argument and bool(re.match(r"[А-Яа-яЁё0-9]", argument))
    return (not final and word.end() == len(continuation)
            and any(preposition.startswith(token) for preposition in _EXAMPLE_PREPOSITIONS))


def sentence_matches(text: str, *, final: bool=False) -> list[re.Match[str]]:
    """Existing sentence matcher with a fence for unfinished numeric dots.

    A stream ending in ``2.`` may continue as ``2.5`` or a numeric date. Wait
    for the next token or explicit EOF; punctuation/prosody stays unchanged.
    """
    result=[]
    for match in _SENTENCE.finditer(text):
        value=match[0]
        if value.endswith('.'):
            head = text[:match.end()]
            if (_INLINE_EXAMPLE_DOT.search(head)
                    and _continues_spoken_example(text[match.end():], final=final)):
                continue
            label = _PENDING_LABEL.search(head)
            if label:
                tail = text[match.end():]
                last = label[0].split()[-1][:-1].lower()
                if (_join_label(last, tail)
                        or (not final and re.fullmatch(r'\s*(?:\d+\s*(?:м|ми|с|се)?)?', tail, re.I))):
                    continue
        # A token may end at the question mark just before ». Match the
        # unsplit input instead of sending a dangling quote to the next block.
        if not final and match.end() == len(text) and text.rfind('«') > text.rfind('»'):
            continue
        if value.endswith('.') and len(value)>1 and value[-2].isdigit():
            tail=text[match.end():].lstrip()
            if tail and tail[0].isdigit():
                return []
            if not tail and not final:
                continue
        result.append(match)
    return result
