"""R-IV.1680: the 10-year, the dollar and the yen outside the session, and the close a change is measured from.
ALL FIGURES MADE UP; no network."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from stable_engine import ext_hours, phone_daily as pd_, phone_home as ph, phone_screens as ps, rare_moves as ra

ET, UTC = ZoneInfo("America/New_York"), timezone.utc
THU, MON = "2026-12-24", "2026-12-28"


def at(h, m=0, day=28):
    return datetime(2026, 12, day, h, m, tzinfo=ET)


@pytest.fixture(autouse=True)
def _clean():
    for m in (pd_, ra, ph):
        m.reset_for_tests()
    ext_hours.note_clear()
    yield
    for m in (pd_, ra, ph):
        m.reset_for_tests()
    ext_hours.note_clear()


# ── the yields ──────────────────────────────────────────────────────────────────────────────

CL = {pd_.TNX: [(date(2026, 12, 23), 4.50), (date(2026, 12, 24), 4.52)], pd_.TYX: [(date(2026, 12, 23), 4.80), (date(2026, 12, 24), 4.79)]}
EMPTY = {"intraday": {"tenors": {t: {"verified": True, "bars": [], "last_pct": None, "as_of": None} for t in ("5Y", "10Y", "30Y")}}}
NOTE = {"pct": 0.1, "bar_ts": at(8, 15).isoformat(), "base_session": THU}


def day_of_bars(when, ten=4.53, thirty=4.81):
    b = {"verified": True, "as_of": when.isoformat()}
    return {"intraday": {"tenors": {"10Y": dict(b, last_pct=ten), "30Y": dict(b, last_pct=thirty), "5Y": dict(b, last_pct=4.2)}}}


def yields(y, now, cl=CL, note=NOTE, regular=False):
    return pd_.live_yields(y, cl, now, regular=regular, note=note)


def test_when_yahoos_day_is_empty_the_last_bar_goes_on():
    yields(day_of_bars(at(15, 0, 24)), at(15, 30, 24), note=None)
    got = yields(EMPTY, at(8, 26))
    assert (got["10Y"]["state"], got["10Y"]["approx"], got["10Y"]["pct"], got["10Y"]["change_bp"]) == ("ok", True, 4.513, -1.7)      # 4.53 less 1.7 bp
    assert (got["30Y"]["state"], got["30Y"]["pct"], got["30Y"]["change_bp"]) == ("closed", 4.81, 1.0) and got["5Y"]["pct"] == 4.2
    assert yields(EMPTY, at(8, 26), note=None)["10Y"]["state"] == "closed"                                                     # no future to carry it
    late = yields(EMPTY, at(10, 0), note=None, regular=True)["10Y"]
    assert late["state"] == "stale" and late["as_of"].startswith(THU)                                                         # a day whose bars come late


def test_after_a_restart_the_newest_daily_close_goes_on():
    got = yields(EMPTY, at(8, 26))
    assert got["10Y"]["approx"] and got["10Y"]["pct"] == 4.503                                                                 # 4.52 less 1.7 bp
    assert (got["30Y"]["state"], got["30Y"]["pct"], got["30Y"]["change_bp"]) == ("closed", 4.79, -1.0) and "5Y" not in got
    assert got["30Y"]["as_of"] == at(15, 0, 24).isoformat()


def test_a_later_close_beats_an_older_bar_and_nothing_known_is_nothing():
    yields(day_of_bars(at(15, 0, 23), ten=4.99), at(15, 30, 23), note=None)
    assert yields(EMPTY, at(8, 26), note=None)["10Y"]["pct"] == 4.52
    pd_.reset_for_tests()
    assert yields(EMPTY, at(8, 26), cl={}) == {}


def test_one_failed_read_does_not_send_the_tile_back_to_fred():
    yields(day_of_bars(at(11, 0)), at(11, 16), regular=True)
    bad = {"intraday": {"tenors": {"10Y": {"verified": False, "bars": [], "last_pct": None, "as_of": None}}}}
    got = yields(bad, at(11, 32), regular=True)["10Y"]
    assert (got["state"], got["pct"], got["approx"]) == ("ok", 4.53, False)


# ── the close a change is measured from ─────────────────────────────────────────────────────

def test_the_base_is_the_trading_day_before_never_an_older_one():
    assert ph.close_before(MON, (14.8, THU)) == 14.8 and ph.close_before("2026-12-27", (14.8, THU)) == 14.8                    # Monday, and Sunday evening
    assert ph.close_before(MON, (15.3, "2026-12-23")) is None                                                                  # two days in one
    assert ph.close_before(MON, (15.3, "2026-12-23"), (14.8, THU)) == 14.8 and ph.close_before(None, (14.8, THU)) is None
    assert ph.close_before("1999-01-04", (14.8, THU)) is None


def test_a_history_without_the_newest_close_does_not_stretch_the_vix():
    fp = {"curve": {"tenors": ["9D", "1M", "3M", "6M"], "values": [11.7, 14.8, 18.7, 21.1], "date": THU}, "series_read_at": at(16, 40, 24).isoformat()}
    lv = {"last": 17.2, "day": MON, "bar_ts": at(8, 5).isoformat()}
    old = {"VIX": {"prior_close": 15.3, "prior_date": "2026-12-23", "size": 1.0}}
    t = ph.attach_usual(ph.vix_tile(fp, None, at(8, 20), lv), {}, old)
    assert t["change_pts"] == 2.4 and t["change_from"] == "the %s close" % THU                                                 # from the curve's own close
    t = ph.attach_usual(ph.vix_tile({}, None, at(8, 20), lv), {}, old)
    assert t["last"] == 17.2 and "change_pts" not in t


# ── the dollar and the yen ──────────────────────────────────────────────────────────────────

FX = {"market_session": "pre_market", "fx": [{"symbol": "DXY", "level": 104.1, "day_change_pct": -0.3, "as_of": at(13, 0, 24).isoformat()},
                                              {"symbol": "USDJPY", "level": 150.2, "day_change_pct": 0.2, "as_of": at(13, 0, 24).isoformat()}]}
PRIOR = {"prior_close": 104.0, "prior_date": THU}


def bar(last, when, **kw):
    return dict({"last": last, "bar_ts": when.astimezone(UTC)}, **kw)


def test_the_dollar_moves_at_night_from_the_last_daily_close():
    t = ph.dxy_tile(FX, None, at(8, 26), bar(104.26, at(8, 10)), PRIOR)
    assert (t["state"], t["last"], t["pct"], t["as_of"]) == ("ok", 104.26, 0.25, at(8, 10).astimezone(UTC).isoformat())
    assert ph.dxy_tile(FX, None, at(8, 26), bar(104.26, at(8, 10)), dict(PRIOR, prior_date="2026-12-23"))["pct"] is None
    assert ph.dxy_tile(FX, None, at(19, 0, 27), bar(104.26, at(18, 45, 27)), PRIOR)["pct"] == 0.25                             # Sunday evening


@pytest.mark.parametrize("live", [None, bar(104.26, at(7, 40))])
def test_without_a_fresh_bar_it_is_the_close(live):
    t = ph.dxy_tile(FX, None, at(8, 26), live, PRIOR)
    assert (t["state"], t["last"], t["pct"]) == ("closed", 104.1, -0.3)


def session_fx(when):
    return dict(FX, market_session="regular", fx=[dict(r, as_of=when.isoformat()) for r in FX["fx"]])


def test_in_the_session_the_strip_is_read_once_it_is_of_today():
    t = ph.dxy_tile(session_fx(at(10, 58)), None, at(11), bar(104.26, at(10, 50)), PRIOR)
    assert (t["state"], t["last"]) == ("ok", 104.1)
    just_open = dict(FX, market_session="regular")                        # two minutes in, the strip still holds Thursday's figure
    t = ph.dxy_tile(just_open, None, at(9, 32), bar(104.26, at(9, 15)), PRIOR)
    assert (t["state"], t["last"], t["pct"]) == ("ok", 104.26, 0.25)
    assert ph.dxy_tile(just_open, None, at(9, 32), None, PRIOR)["state"] == "stale"
    assert ph.dxy_tile({"market_session": "regular", "fx": []}, "down", at(11), None, PRIOR)["state"] == "no_reading"


def rates(now, session, currencies):
    fx = session_fx(now) if session == "regular" else dict(FX, market_session=session)
    src = {"fx": fx, "index_strip": {"market_session": session, "indices": []}, "currencies": currencies, "usual": {"DXY": PRIOR}}
    return ps.rates_screen(src, ph.tiles(src, {}, now), now)


def test_the_yen_stands_on_its_own_bar():
    both = {"DXY": bar(104.26, at(8, 10)), "USDJPY": bar(151.6, at(8, 20), pct=0.93)}
    got = rates(at(8, 26), "pre_market", both)
    assert (got["yen"]["state"], got["yen"]["last"], got["yen"]["pct"]) == ("ok", 151.6, 0.93) and got["dollar"]["last"] == 104.26
    got = rates(at(8, 26), "pre_market", dict(both, USDJPY=None))
    assert (got["yen"]["state"], got["yen"]["last"], got["dollar"]["state"]) == ("closed", 150.2, "ok")                        # never alive because the dollar is
    got = rates(at(11), "regular", both)
    assert (got["yen"]["state"], got["yen"]["last"]) == ("ok", 150.2)


def test_one_read_brings_both_and_an_older_bar_never_replaces_a_newer():
    def frame(yen, dollar, when):
        idx = pd.DatetimeIndex([when.astimezone(UTC)])
        f = {(ra.YEN, "Close"): [yen]}
        if dollar is not None:
            f[(ra.DOLLAR, "Close")] = [dollar]
        f = pd.DataFrame(f, index=idx)
        f.columns = pd.MultiIndex.from_tuples(f.columns)
        return f

    class Y:
        shared = type("S", (), {"_ERRORS": {}})

        def __init__(self, *frames):
            self.frames = list(frames)

        def download(self, syms, **kw):
            assert syms == [ra.YEN, ra.DOLLAR]
            return self.frames.pop(0)
    now = at(8, 26).astimezone(UTC)
    y = Y(frame(151.0, 104.2, at(8, 10)), frame(151.2, None, at(8, 20)), frame(150.0, 100.0, at(7)))
    assert ra.currencies() == {"DXY": None, "USDJPY": None}
    assert ra.fetch_yen(now, y) and ra.currencies()["DXY"] == {"last": 104.2, "bar_ts": at(8, 10).astimezone(UTC)}
    assert ra.fetch_yen(now + timedelta(minutes=10), y) and ra.currencies()["USDJPY"]["last"] == 151.2 and ra.currencies()["DXY"]["last"] == 104.2
    assert not ra.fetch_yen(now + timedelta(minutes=20), y) and ra.currencies()["DXY"]["last"] == 104.2 and ra.currencies()["USDJPY"]["last"] == 151.2
    ra._year["yen"] = [(date(2026, 12, 23), 149.9), (date(2026, 12, 24), 150.0)]
    assert ra.currencies()["USDJPY"]["pct"] == ra.yen_move(ra._yen["now"], ra._year["yen"], {}) and "currencies" in ph._sources()
