"""Stable day controls: missing facts are explained by the requested service."""

def day_menu_items(app, sid):
    return (("schedule", "Расписание"), ("date", "Дата"), ("weather", "Погода"))


def information_kind(app, sid, kind):
    profile = app._canonical_profiles.get(sid) or {}
    if (kind == 'schedule' and app._identity_scope_live(sid, 'personalize')
            and profile.get('card_doctors_source') == 'expo.phone.v1'
            and not profile.get('schedule_ref')):
        return 'card_doctors'
    return kind
