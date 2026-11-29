from datetime import UTC, datetime, timedelta

from screentime import session

T0 = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def test_record_opens_and_closes_a_stretch():
    away: session.Away = []
    assert not session.record(away, at(0), True)
    assert session.record(away, at(1), False)
    assert not session.record(away, at(2), False)
    assert away == [[at(1).isoformat(), None]]
    assert not session.record(away, at(30), None)  # unknown changes nothing
    assert session.record(away, at(31), True)
    assert away == [[at(1).isoformat(), at(31).isoformat()]]


def test_old_stretches_are_forgotten():
    away: session.Away = [[at(0).isoformat(), at(5).isoformat()]]
    assert session.record(away, at(0) + session.KEEP + timedelta(minutes=10), True)
    assert away == []


def test_sample_writes_only_changes(tmp_path, monkeypatch):
    path = tmp_path / "away.json"
    monkeypatch.setattr(session, "last_sleep", lambda: None)
    monkeypatch.setattr(session, "on_screen", lambda: False)
    session.sample(path, at(0))
    session.sample(path, at(1))
    assert session.load(path) == [[at(0).isoformat(), None]]
    monkeypatch.setattr(session, "on_screen", lambda: True)
    session.sample(path, at(2))
    assert session.load(path) == [[at(0).isoformat(), at(2).isoformat()]]


def test_in_background_needs_a_minute_of_overlap():
    away = [[at(10).isoformat(), at(70).isoformat()]]
    assert session.in_background(at(0), at(80), away, at(90))  # the app left in front the whole time
    assert not session.in_background(at(0), at(10.5), away, at(90))  # switched out right after
    assert not session.in_background(at(70), at(80), away, at(90))  # after coming back


def test_open_stretch_lasts_until_now():
    away = [[at(10).isoformat(), None]]
    assert session.in_background(at(0), at(20), away, at(20))


def test_locked_or_asleep_screen_is_away(monkeypatch):
    monkeypatch.setattr(session, "on_console", lambda: True)
    monkeypatch.setattr(session, "_screen_in_use", lambda: False)
    assert session.on_screen() is False
    monkeypatch.setattr(session, "_screen_in_use", lambda: None)  # cannot tell: the console decides
    assert session.on_screen() is True
    monkeypatch.setattr(session, "on_console", lambda: False)
    assert session.on_screen() is False


def test_sleep_is_kept_once_and_merged(tmp_path, monkeypatch):
    path = tmp_path / "away.json"
    monkeypatch.setattr(session, "on_screen", lambda: True)
    monkeypatch.setattr(session, "last_sleep", lambda: (at(10), at(40)))
    session.sample(path, at(41))
    session.sample(path, at(42))
    assert session.load(path) == [[at(10).isoformat(), at(40).isoformat()]]
    away = session.load(path)
    assert session.add_closed(away, at(35), at(50))
    assert not session.add_closed(away, at(12), at(20))
    assert away == [[at(10).isoformat(), at(50).isoformat()]]


def test_sleep_reaching_the_open_stretch_moves_its_start():
    away: session.Away = [[at(20).isoformat(), None]]
    assert session.add_closed(away, at(10), at(30))
    assert away == [[at(10).isoformat(), None]]
    assert not session.add_closed(away, at(15), at(25))


def test_real_kernel_values_parse():
    sleep = session.last_sleep()
    assert sleep is None or sleep[0] < sleep[1]
    assert session._screen_in_use() in (True, False, None)
