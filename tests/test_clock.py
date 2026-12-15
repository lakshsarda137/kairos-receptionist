"""Tests for receptionist/clock.py: the current time and the date sentence for the backend model."""

from datetime import datetime

from receptionist import clock


def test_date_line_states_the_weekday_the_date_in_words_and_the_iso_date():
    line = clock.date_line(datetime(2026, 12, 14, 9, 30))
    assert line.startswith("Today is Monday, 14 December 2026. The date in the format YYYY-MM-DD is 2026-12-14. ")


def test_date_line_lists_the_next_14_days():
    line = clock.date_line(datetime(2026, 12, 14, 9, 30))
    assert "The next 14 days are: Tuesday, December 15 (2026-12-15); Wednesday, December 16 (2026-12-16);" in line
    assert "Monday, December 28 (2026-12-28). " in line
    assert "December 29" not in line


def test_date_line_names_both_dates_of_each_unclear_next_weekday():
    line = clock.date_line(datetime(2026, 12, 14, 9, 30))
    assert (
        "Today the unclear cases are: "
        "next Tuesday can mean Tuesday, December 15 (2026-12-15) or Tuesday, December 22 (2026-12-22); "
        "next Wednesday can mean Wednesday, December 16 (2026-12-16) or Wednesday, December 23 (2026-12-23); "
        "next Thursday can mean Thursday, December 17 (2026-12-17) or Thursday, December 24 (2026-12-24). "
    ) in line
    assert "next Friday" not in line
    assert line.endswith('Example: "Do you mean tomorrow, December 15, or Tuesday, December 22?"')


def test_date_line_asks_today_or_next_week_for_the_weekday_of_today():
    # 2026-12-15 is a Tuesday. In the call of 2026-12-15 10:31, the caller said "Tuesday" and the server took December 22.
    line = clock.date_line(datetime(2026, 12, 15, 10, 31))
    assert (
        "The word \"Tuesday\" alone is unclear, because the weekday of today is Tuesday. "
        "\"Tuesday\" can mean today, December 15 (2026-12-15), or next week, December 22 (2026-12-22). "
        "Before you look up a time, ask: \"Do you mean today or next week?\" "
    ) in line


def test_the_weekday_of_today_crosses_the_end_of_the_year():
    line = clock.date_line(datetime(2026, 12, 30, 9, 0))
    assert "\"Wednesday\" can mean today, December 30 (2026-12-30), or next week, January 6 (2027-01-06). " in line


def test_the_unclear_dates_cross_the_end_of_the_year():
    line = clock.date_line(datetime(2026, 12, 30, 9, 0))
    assert "next Thursday can mean Thursday, December 31 (2026-12-31) or Thursday, January 7 (2027-01-07)" in line
    assert line.endswith('Example: "Do you mean tomorrow, December 31, or Thursday, January 7?"')


def test_date_line_names_every_weekday_correctly():
    # 2026-12-14 is a Monday. The next six days give the other six weekday names.
    names = [clock.date_line(datetime(2026, 12, 14 + offset)).split(",")[0] for offset in range(7)]
    assert names == [
        "Today is Monday", "Today is Tuesday", "Today is Wednesday", "Today is Thursday",
        "Today is Friday", "Today is Saturday", "Today is Sunday",
    ]


def test_date_line_without_a_time_uses_clock_now(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime(2027, 3, 5, 16, 0))
    assert clock.date_line().startswith("Today is Friday, 5 March 2027. The date in the format YYYY-MM-DD is 2027-03-05.")


def test_now_returns_the_local_time_without_a_time_zone():
    before = datetime.now()
    value = clock.now()
    after = datetime.now()
    assert value.tzinfo is None
    assert before <= value <= after
