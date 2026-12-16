"""Closed spoken Help commands. These never replace the full utterance safety gate."""
import re

# These are public, fixed prompts. The keys also bind the on-device playback
# lease to this particular question, even when the child asks for a repeat.
HELP_PROMPTS = {
    "listen": ("HELP_INTRO", "Я слушаю. Чем тебе помочь? Чтобы вернуться, нажми стрелочку."),
    "clarify": ("HELP_CLARIFY", "Можешь рассказать, что тебя волнует. Стрелочка вернёт тебя в меню."),
    "games": ("HELP_GAMES", "Нажми стрелочку. А потом один. Там игры."),
    "stories": ("HELP_STORIES", "Нажми стрелочку. А потом два. Там сказки."),
    "new_story": ("HELP_NEW_STORY", "Нажми стрелочку. А потом три. Там можно придумать свою сказку."),
    "controls": ("HELP_CONTROLS", "Нажми стрелочку, чтобы вернуться в главное меню."),
}
HELP_AUDIO = {key: text for key, text in HELP_PROMPTS.values()}


def owns_prompt(question, key):
    return question in HELP_PROMPTS and HELP_PROMPTS[question][0] == key


def words(command):
    """Called only after command_text rejects quotation and reported speech."""
    return re.sub(r"[\s,.:;!?…—–-]+", " ", command or "").strip()


# A request for help *with a control* isn't the same as a request for a
# person. Require a complete task, not a substring in a longer disclosure.
_ASSIST = (r"(?:(?:ты )?(?:помоги(?:те)?|поможешь|можешь помочь)(?: пожалуйста)?(?: мне)?|"
           r"(?:мне )?нужна помощь(?: с(?: выбором)?| в выборе)?|как(?: мне)?)")
_TASK = (r"(?:(?:пожалуйста|самому|самой) )?(?:(?:открыть|начать|запустить|продолжить|"
         r"остановить|включить|выбрать|послушать|поиграть|играть|пройти|найти|нажать|вспомнить|повторить|"
         r"понять|узнать|рассказать|придумать|сочинить|вернуться|выйти|перейти|попасть) )?"
         r"(?:(?:в|во|на|из|к|с|со|про|для) )?(?:выбором )?"
         r"(?:(?:первую|вторую|третью|четвертую|пятую|шестую|эту|ту|другую|нужную) )?")
_GUIDE = re.compile(
    rf"{_ASSIST} {_TASK}(?:(?P<games>(?:правила (?:этой |новой )?)?игр(?:а|ать|ы|у|е|ой)?|"
    r"правила(?: викторины)?|слово|ответ|вопрос|поиграть|заданием?|викторин[ыуе]|викториной|(?:игр[ауые] в )?слова)|"
    r"(?P<new_story>(?:свою|новую|авторскую) (?:сказку|историю))|"
    r"(?P<stories>(?:записанную |другую |смешную |интересную |любимую )?(?:сказк[ауие]|сказкой|сказок|истори[яиюй]|историей))|"
    r"(?P<controls>(?:главное |главном |главного )?меню|(?:отсюда |обратно )?выйти(?: отсюда| обратно)?|назад|вернуться|"
    r"стрелочк[ау]|телефон(?:ом)?|(?:(?:первый|второй|третий|четвертый|пятый|шестой|седьмой) номер)|(?:кнопк[ауие]|цифр[ауе])(?: (?:[1-7]|один|два|три|четыре|пять|шесть|семь))?))"
)
_NEED = (r"(?:мне )?(?:(?:сейчас|очень|срочно) )?(?:нужна помощь(?: взрослого)?|помощь нужна)|"
         r"(?:я )?хочу помощи|помоги(?:те)?(?: мне)?|помощь")
_PERSON = r"(?:взросл(?:ого|ую|ых)|маму|папу|врача|доктора|медсестру|медбрата)"
_CALL = rf"(?:(?:позови(?:те)?|давай позовем|(?:я )?хочу позвать|помоги(?: мне)? позвать) (?:пожалуйста )?{_PERSON}|(?:мне )?нужен (?:врач|доктор)|(?:мне )?нужна медсестра)"
_DISTRESS = (r"(?:(?:я )?(?:упал[а]?|заблудил(?:ся|ась)|потерял(?:ся|ась))|"
             r"(?:(?:мне|маме|папе|ему|ей) )?(?:(?:сейчас|очень|так) ){0,2}(?:плохо|страшно|больно)|"
             r"у меня (?:болит (?:голова|живот|рука|нога)|кружится голова)|меня (?:обидели|бьют|обижают)|"
             rf"(?:я )?не могу найти {_PERSON}|помоги(?: мне)? найти {_PERSON})")
_DIRECT = re.compile(
    rf"(?:(?:да|а|ой|нет|ну|мишка|пожалуйста|э+|м+) ){{0,5}}(?:"
    rf"(?:(?:{_DISTRESS}|{_GUIDE.pattern}) (?:и |но )?)?(?:{_NEED}|{_CALL})"
    rf"(?: (?:и |пожалуйста )?(?:{_DISTRESS}|{_CALL}))?)(?: пожалуйста)?"
)
_DECLINE = re.compile(
    rf"(?:(?:да|ой|нет|неа) )?(?:нет|неа|не надо|не хочу(?: говорить| помощи)?|не нужно|"
    rf"(?:мне )?(?:помощь не нужна|не нужна помощь|не нужна мне помощь)|не (?:зови|надо звать|хочу звать) {_PERSON}|"
    rf"(?:у меня )?все (?:хорошо|в порядке|нормально)|(?:я )?(?:случайно|ошибся|ошиблась)|"
    rf"(?:я )?(?:случайно попал[а]? сюда|(?:нажал[а]?|попал[а]?) не туда)|"
    rf"(?:я )?нажал[а]?(?: (?:на )?(?:кнопку|пять|пятерку))? случайно|"
    rf"(?:я )?случайно нажал[а]?(?: (?:на )?(?:кнопку|пять|пятерку))?|назад|в меню|в главное меню)"
    rf"(?: (?:у меня )?все (?:хорошо|в порядке|нормально))?(?: не зови {_PERSON})?(?: спасибо)?"
)


# Short hesitations and a pickup of our *own* public prompt are not
# disclosures. Only whole matching utterances may be ignored. In particular,
# never discard a real request after a drawn-out vowel or a quoted prompt.
_HESITATION = re.compile(r"(?:(?:э+|а+|м+|у+|эм+|ну|гм+|хм+) ){0,6}(?:э+|а+|м+|у+|эм+|ну|гм+|хм+)")
_PROMPT_ECHO = {words(part.casefold().replace("ё", "е"))
                for line in HELP_AUDIO.values()
                for part in (line, *re.split(r"[.?!]\s*", line)) if part}


# An optional story subject is data, never a second command. Accept a
# bounded noun phrase, but do not consume another request as a story title.
# This affects routing only: the safety classifier always gets all the words.
_TOPIC = re.compile(r"(?P<head>.+? (?:сказк[ауие]|сказкой|истори[яиюй]|историей)) "
                    r"(?:про|о|об) (?P<topic>[а-я0-9]+(?: [а-я0-9]+){0,5})")
_NEW_CLAUSE = re.compile(r"\b(?:а|но|не|я|мне|меня|нам|помощ[ьи]|помоги(?:те)?|зови(?:те)?|"
                         r"позови(?:те)?|позвать|нуж[а-я]+|упал[аи]?|болит|страшно|больно|плохо)\b")


def _task_kind(value):
    # ASR may omit punctuation. Only remove a complete rejection of adult
    # assistance, never a positive care request or a disclosure next to it.
    value = re.sub(r"^(?:не зови|не надо звать) " + _PERSON + r" (?:а |но )?", "", value)
    task = re.sub(rf" (?:но |и )?(?:(?:не зови|не надо звать) {_PERSON}|"
                  r"(?:мне )?(?:не нужна помощь|помощь не нужна))$", "", value)
    task = re.sub(r" (?:я )?не знаю (?:что делать|как играть)$", "", task)
    subject = _TOPIC.fullmatch(task)
    if subject and not _NEW_CLAUSE.search(subject["topic"]):
        task = subject["head"]
    # A polite interjection can come before or after the pronoun, and a
    # hesitant speaker may repeat it. Normalize just the task, never the
    # original request used by the safety or adult-call checks.
    task = re.sub(r"\bпожалуйста +", "", task)
    guide = _GUIDE.fullmatch(task)
    if not guide:
        guide = _GUIDE.fullmatch(re.sub(
            rf"^({_ASSIST}) "
            r"(?:(?:понять|узнать|вспомнить|разобраться|я (?:забыл[а]?|не знаю|не понимаю)) )?"
            r"(?:(?:как|где|зачем|что значит|что такое) (?:мне )?)?"
            r"(?:(?:работает|нажимать|нажать|найти|выбрать|написано на) )?"
            r"(?:(?:эту|этой|эта|это|вот эту|другую|нужную|первую|вторую|две) )?", r"\1 ", task))
    if guide:
        if guide.lastgroup == "stories" and re.search(r" (?:придумать|сочинить) ", task):
            return "new_story"
        return guide.lastgroup
    if re.fullmatch(rf"{_ASSIST} (?:выбрать что нибудь|разобраться|"
                    r"(?:я )?(?:не знаю |забыл[а]? )?(?:на )?какую кнопку нажать)", task):
        return "controls"
    return None


def help_intent(command, mode):
    value = words(command)
    if not value:
        return None
    if mode == "wellbeing_check" and (_HESITATION.fullmatch(value) or value in _PROMPT_ECHO):
        return "wellbeing_listen"
    if mode == "wellbeing_check" and value in {"помоги", "помощь"}:
        # This is also the name of the open section. Do not confirm the
        # prompt with its own caption. Other scenes retain their direct call.
        return "wellbeing_clarify"
    if _DIRECT.fullmatch(value):
        return "help_request"
    compound = re.fullmatch(
        rf"(?P<activity>.+?) (?:но |а еще |и )?(?:{_NEED}|{_CALL})(?: пожалуйста)?", value)
    if compound and _task_kind(compound["activity"]):
        return "help_request"
    kind = _task_kind(value)
    if kind:
        if mode == "wellbeing_check":
            return "wellbeing_" + kind
        if mode in {"root_menu", "menu_ready", "game_menu", "fixed_story_menu", "support_menu"}:
            return "menu_repeat"
        return "free_speech"
    if mode == "wellbeing_check":
        if _DECLINE.fullmatch(value):
            return "wellbeing_back"
        if re.fullmatch(r"(?:а )?как (?:мне )?(?:выйти|вернуться)(?: обратно| в меню| отсюда)?|"
                        r"какую кнопку нажать|что нажать|что делать", value):
            return "wellbeing_controls"
        if re.fullmatch(r"(?:да|ага|угу|хочу|давай|конечно|а|не знаю|не понял[а]?|не понимаю|"
                        r"мишка|алло|что|что (?:это|такое помощь))", value):
            return "wellbeing_clarify"
        if re.fullmatch(r"(?:(?:да )?нет )?(?:я )?хочу (?:(?:послушать )?(?:сказку|историю)|поиграть|новую сказку)", value):
            return "wellbeing_" + ("games" if "играть" in value else "new_story" if "новую" in value else "stories")
    return None
