"""Explicit child commands scoped to the scene that heard the utterance."""
from __future__ import annotations

import re


ROOT_MODES = frozenset({'root_menu', 'menu_ready',
    'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons', 'exhibition_menu_wave'})
MENU_MODES = frozenset({'game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather', 'support_menu'})
STORY_PLAYING_MODES = frozenset({'fixed_story_playing', 'personal_story_playing', 'story_speech_analysis'})
STORY_MODES = STORY_PLAYING_MODES | {'story_paused', 'story_pause_announcement', 'story_resume_announcement',
                                    'personal_story_generating', 'personal_story_validating'}


def command_text(text):
    """Quoted or reported speech never grants a navigation command."""
    value = ' '.join(str(text or '').casefold().replace('ё', 'е').split())
    if any(mark in value for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`')):
        return None
    value = re.sub(r'^(?:(?:мишка|здоровяк|пожалуйста)(?:[,!:.?…]+\s*|\s+))+', '', value)
    return re.sub(r'(?:,?\s+пожалуйста)?[.!?…]*$', '', value).strip(' ,.!?…')


def bare_attention_requested(text):
    return bool(re.fullmatch(r'\s*(?:мишка|здоровяк)[\s,.!?:…]*', str(text or ''), re.I))


def explicit_root_requested(text):
    value = command_text(text)
    return value is not None and bool(re.fullmatch(
        r'(?:главное меню|в главное меню|(?:открой|покажи) главное меню|'
        r'(?:вернись|верни меня|вернемся|давай вернемся|хочу вернуться|я хочу вернуться) в главное меню|'
        r'(?:я )?хочу в главное меню)', value))


def game_exit_requested(text):
    value = command_text(text)
    if value is not None:
        value = re.sub(r'^(?:(?:да|ну)[,\s]+)+', '', value)
    return value is not None and bool(re.fullmatch(
        r'(?:(?:я )?(?:же )?(?:не хочу|не буду|не надо|не нужно)(?: больше)?'
        r'(?: (?:иг(?:р(?:а(?:т(?:ь)?)?)?)?|игру|игры|поиграть|[а-я]{1,2}))?|'
        r'стоп(?: игра| играть)?|хватит(?: играть)?|закончим(?: игру| играть)?|'
        r'закончить игру|останови игру|выйди из игры|выйти(?: из игры)?|'
        r'давай (?:закончим|в меню)|вернись в меню|надоело играть|'
        r'назад|вернись назад|вернемся назад|(?:я )?хочу выйти(?: из игры)?|'
        r'(?:верни меня |вернись |давай вернемся )?в (?:главное )?меню)', value))


def menu_help_requested(text):
    value = command_text(text)
    if not value:
        return False
    if value == 'подскажи':
        return True
    value = re.sub(r'^(?:подскажи|скажи|расскажи)(?: мне)?[, ]+', '', value)
    return bool(re.fullmatch(
        r'(?:повтори(?: меню| варианты| еще раз)?|повторить меню|еще раз|'
        r'что(?: здесь| тут)? (?:есть|доступно|можно(?: выбрать)?)|'
        r'какие(?: здесь| тут| у тебя)?(?: есть)? (?:варианты|игры|сказки|истории|занятия)|'
        r'какие (?:варианты|игры|сказки|истории|занятия)(?: здесь| тут| у тебя)? есть|'
        r'во что(?: здесь| тут| у тебя)?(?: можно)? поиграть)', value))


def navigation_intent(text, *, mode=None, descriptor=None):
    """Return an intent only; canonical ownership and safety still authorize it."""
    value = command_text(text)
    if not value:
        return None
    if (mode in ROOT_MODES | MENU_MODES | STORY_MODES | {'game_active', 'bear_dialogue', 'support_intake'}
            and explicit_root_requested(text)):
        return 'open_root_menu'
    if mode == 'game_active' and game_exit_requested(text):
        return 'stop_game'
    if mode in STORY_MODES or mode is None:
        if mode in STORY_PLAYING_MODES or mode is None:
            if re.fullmatch(r'(?:пауза|(?:поставь|поставить)(?: сказку| историю)?(?: на)? паузу|'
                            r'можно паузу|на паузу|приостанови(?: сказку| историю)?)', value):
                return 'pause_story'
        if mode == 'story_paused' or mode is None:
            if re.fullmatch(r'(?:(?:помоги )?(?:продолжи|продолжить|возобнови)(?: сказку| историю)?|'
                            r'дальше|давай дальше|продолжай(?: сказку| историю)?)', value):
                return 'resume_story'
        if re.fullmatch(r'(?:стоп|остановись|хватит(?: слушать)?|(?:выключи|останови)(?: сказку| историю)?|(?:закончить|закончи)(?: сказку| историю)|'
                        r'(?:я )?не хочу(?: больше)? (?:слушать(?: сказку| историю)?|сказку|историю)|отмена)', value):
            return 'stop_story'
        if (mode in STORY_MODES and re.fullmatch(
                r'(?:назад|вернись назад|вернемся назад|(?:я )?хочу выйти|(?:вернись |верни меня )?в (?:главное )?меню)', value)):
            return 'stop_story'
    if mode in MENU_MODES:
        if mode == 'game_menu' and game_exit_requested(text):
            return 'menu_back'
        if re.fullmatch(r'(?:назад|отмена|вернись назад|вернемся назад|выйти|выйди|(?:я )?хочу выйти|'
                        r'(?:вернись |верни меня )?в (?:главное )?меню)', value):
            return 'menu_back'
        if menu_help_requested(text):
            return 'menu_repeat'
        if mode == 'support_menu' and value == 'о клинике':
            return 'menu_select_1'
        if (mode == 'personal_story_theme' and isinstance(descriptor, dict)
                and descriptor.get('scene') == mode
                and 6 in descriptor.get('buttons', ())):
            target = r'(?:(?:придумать|придумай)(?: новую)?(?: сказку| историю)?|(?:своя|свою|индивидуальная|индивидуальную) (?:сказка|сказку|история|историю))'
            if (re.fullmatch(r'(?:кнопк[ау] |номер )?(?:6|шесть|шестая|шестую)', value)
                    or re.fullmatch(r'(?:(?:покажи|открой|давай) )?' + target, value)):
                return 'menu_select_6'
        if (isinstance(descriptor, dict) and descriptor.get('scene') == mode
                and type(descriptor.get('page_count')) is int and descriptor['page_count'] > 1
                and isinstance(descriptor.get('buttons'), (list, tuple)) and 6 in descriptor['buttons']
                and re.fullmatch(r'(?:дальше|следующая страница|следующие варианты|'
                                 r'покажи (?:еще|следующую страницу|следующие варианты))', value)):
            return 'menu_next'
        from .menu_content import catalogue_slot
        slot = (catalogue_slot(text, descriptor)
                if isinstance(descriptor, dict) and descriptor.get('scene') == mode else None)
        if slot is not None:
            return f'menu_select_{slot}'
    if mode in ROOT_MODES | {'support_menu', 'bear_dialogue'} and not menu_help_requested(text):
        from .clinic_content import direct_conversation_intent
        conversation = direct_conversation_intent(value)
        if conversation and (conversation != 'ask_mishka_now' or mode != 'bear_dialogue'):
            return conversation
    if mode in ROOT_MODES | MENU_MODES:
        if menu_help_requested(text):
            return 'menu_repeat'
        # Normalize complete polite requests; the target still needs a full match.
        value = re.sub(r'^(?:я )?(?:бы хотел[а]?|хотел[а]? бы|хотелось бы) ', 'хочу ', value)
        polite = re.fullmatch(r'(?:ты )?можешь(?: мне)? (включить|рассказать|открыть|показать|запустить)(?: мне)? (.+)', value)
        if polite:
            value = {'включить': 'включи', 'рассказать': 'расскажи', 'открыть': 'открой',
                     'показать': 'покажи', 'запустить': 'запусти'}[polite[1]] + ' ' + polite[2]
        value = re.sub(r'\bсказочк([ауи])\b', r'сказк\1', value)
        if mode in ROOT_MODES:
            from .menu_content import numbered_choice
            number = numbered_choice(text)
            if number is not None:
                return {1: 'open_game_menu', 2: 'open_fixed_story_menu',
                        3: 'open_personal_story_theme', 4: 'open_support_menu',
                        5: 'open_wellbeing_check', 6: 'open_bear_dialogue',
                        7: 'open_schedule_weather'}[number]
        choices = (
            ('open_game_menu', r'(?:игры|меню игр|играть|поиграть|поиграем|давай(?:те)? (?:играть|поиграем|сыграем)(?: в (?:(?:какую-нибудь|любую) )?игру| во что[- ]нибудь)?|(?:я )?хочу (?:играть|поиграть|сыграть)(?: в (?:(?:какую-нибудь|любую) )?игру)?|можно(?: мне)? (?:поиграть|сыграть)(?: в игру)?|(?:давай(?:те)? )?(?:открой|откроем|включи|включим|покажи|покажем|запусти|запустим)(?: мне)? (?:игры|меню игр))'),
            ('open_personal_story_theme', r'(?:(?:новые|авторские) (?:сказки|истории)|новая (?:сказка|история)|новую (?:сказку|историю)|(?:я )?хочу (?:новую|авторскую) (?:сказку|историю)|(?:расскажи|сочини|придумай)(?: мне)? новую (?:сказку|историю)|(?:давай(?:те)? )?(?:открой|откроем|включи|включим|покажи|покажем|запусти|запустим)(?: мне)? (?:новые|авторские) (?:сказки|истории))'),
            ('open_fixed_story_menu', r'(?:сказки|меню сказок|записанные сказки|выбор сказок|(?:я )?хочу (?:(?:послушать|слушать) )?(?:записанную )?(?:сказку|сказки|истории)|(?:давай(?:те)? )?(?:открой|откроем|включи|включим|покажи|покажем)(?: мне)? (?:меню сказок|сказки|записанные сказки|выбор сказок)|(?:давай(?:те)? )?(?:послушаем|включи|включим|расскажи)(?: мне)? сказку)'),
            ('open_bear_dialogue', r'(?:(?:поговорим|поболтаем|давай(?:те)? (?:поговорим|поболтаем|общаться)|(?:я )?хочу (?:поговорить|поболтать|пообщаться))(?: с тобой| с мишкой)?|поговори со мной|(?:открой|включи) (?:разговор|болталку)|болталка)'),
            ('open_support_menu', r'(?:расскажи или спроси|рассказать или спросить|меню вопросов)'),
            ('open_wellbeing_check', r'(?:проверь(?: мое)? самочувствие|проверка самочувствия|поговорим о самочувствии)'),
            ('open_schedule_weather', r'(?:мой день|расписание|(?:давай(?:те)? )?(?:открой|откроем|покажи|покажем|включи|включим)(?: мне)? (?:мой день|расписание))'),
            ('help_request', r'(?:помоги(?: мне)?|помощь|мне нужна помощь)'),
        )
        for intent, pattern in choices:
            if re.fullmatch(pattern, value):
                return intent
        if mode in ROOT_MODES and re.fullmatch(r'(?:меню|(?:вернись |верни меня |открой |покажи )?(?:главное )?меню|в (?:главное )?меню)', value):
            return 'return_to_menu'
        from .activity_requests import _StoryCatalogueView, current_request_evidence
        from .game_engine import IMMERSIVE_GAME_SPECS
        from .menu_content import catalogue_choice
        root_scope = mode in ROOT_MODES
        stories_view = _StoryCatalogueView()
        named_game = (catalogue_choice(text, 'game_menu', '3-5', game_specs=IMMERSIVE_GAME_SPECS,
                                       dialogue_context=root_scope)
                      if current_request_evidence(text, 'offer_game') else None)
        named_story = (catalogue_choice(text, 'fixed_story_menu', '3-5', stories=stories_view,
                                        dialogue_context=root_scope)
                       if (current_request_evidence(text, 'play_story') or '?' not in text) else None)
        if named_game is not None and named_story is None and mode != 'game_menu':
            return 'play_named_game'
        if named_story is not None and named_game is None and mode != 'fixed_story_menu':
            return 'play_named_story'
    if mode == 'wellbeing_check' and re.fullmatch(
            r'(?:повтори(?: вопрос| еще раз)?|еще раз|что ты спросил|не расслышал[а]?|не услышал[а]?)', value):
        return 'wellbeing_repeat'
    # Conversation's existing full-utterance exit authority stays the authority;
    # ordinary activity mentions still go through validated offers, not here.
    if mode in {'bear_dialogue', 'support_intake'}:
        from .s2s import dialogue_exit_requested
        if dialogue_exit_requested(text):
            return 'return_to_menu'
    return None
