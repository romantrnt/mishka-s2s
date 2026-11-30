"""Day choices stay in stable slots; facts and access are checked on selection."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.foundation.menu_capabilities import day_menu_items
from app.foundation.schedule_weather import DemoScheduleWeatherService, ProductionScheduleWeatherService, YandexWeatherProvider


def app(service=None, profile=None, *, grant=True, identified=True, mode='mock'):
    return SimpleNamespace(schedule_weather=service, settings=SimpleNamespace(profile=mode),
        canonical_runtime=SimpleNamespace(sessions={'s': SimpleNamespace(profile_status='identified' if identified else 'anonymous')}),
        _identity_scope_live=lambda sid, scope: grant,
        _canonical_profiles={'s': profile})


DAY_ITEMS = (('schedule', 'Расписание'), ('date', 'Дата'), ('weather', 'Погода'))
DAY_IDS = tuple(key for key, _ in DAY_ITEMS)


def ids(application): return tuple(key for key, _ in day_menu_items(application, 's'))


@pytest.mark.parametrize('service,mode', [(None,'mock'),
    (DemoScheduleWeatherService(),'mock'),
    (DemoScheduleWeatherService(),'production'),
    (ProductionScheduleWeatherService(),'mock'),
    (SimpleNamespace(weather=lambda: None),'mock')])
def test_all_three_choices_remain_discoverable_when_services_are_absent_or_unusable(service, mode):
    assert day_menu_items(app(service, mode=mode), 's') == DAY_ITEMS


@pytest.mark.parametrize('key,lat,lon', [('key',55,37),(' ',55,37),
    ('key',None,37),('key',True,37),('key',float('nan'),37),
    ('key',55,float('inf')),('key',91,37),('key',55,-181),
    ('key',-90,180),('key','55',37),('key',10**400,37)])
def test_weather_configuration_cannot_remove_choices_or_trigger_a_menu_time_query(key, lat, lon):
    provider = YandexWeatherProvider(key, lat, lon)
    async def forbidden(*args, **kwargs): raise AssertionError('provider called')
    provider.current = forbidden
    service = ProductionScheduleWeatherService(provider)
    service.weather = service.schedule = forbidden
    assert ids(app(service)) == DAY_IDS


def facts():
    now = datetime.now(timezone.utc)
    return {'timezone':'UTC', 'schedule': [
        {'time':'00:00','title':'PRIVATE_NEXT','start_at':(now+timedelta(hours=1)).isoformat(),'status':'scheduled'},
        {'time':'00:00','title':'PRIVATE_CURRENT','start_at':now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),'status':'in_progress'}]}


@pytest.mark.parametrize('grant,identified', [(False,True),(True,False),(False,False)])
def test_stable_public_labels_do_not_expose_private_facts_without_live_identified_grant(grant, identified):
    result = day_menu_items(app(ProductionScheduleWeatherService(), facts(), grant=grant, identified=identified), 's')
    assert result == DAY_ITEMS and 'PRIVATE_' not in repr(result)


def test_loaded_facts_only_no_provider_calls_and_no_private_result():
    service = ProductionScheduleWeatherService()
    async def forbidden(*args, **kwargs): raise AssertionError('provider called')
    service.schedule = service.weather = service.build = forbidden
    result = day_menu_items(app(service, facts()), 's')
    assert result == DAY_ITEMS
    assert 'PRIVATE_' not in repr(result)


@pytest.mark.parametrize('profile', [None, {}, {'timezone':'invalid/zone','schedule':[{'time':'01:00','title':'private'}]},
    {'schedule':[{'time':'25:00','title':'private'}]}, {'schedule':[{'time':'01:00','title':'private','start_at':'tomorrow','status':'scheduled'}]},
    {'schedule':[{'time':'01:00','title':'private','start_at':'2035-01-01T01:00:00','status':'scheduled'}]}])
def test_invalid_or_undated_facts_do_not_distort_stable_public_choices(profile):
    result = day_menu_items(app(ProductionScheduleWeatherService(), profile), 's')
    assert result == DAY_ITEMS and 'private' not in repr(result)


def test_ambiguous_facts_do_not_add_a_claim_about_the_next_or_current_appointment():
    profile = facts()
    profile['schedule'] *= 2
    assert ids(app(ProductionScheduleWeatherService(), profile)) == DAY_IDS
