"""検証地点の座標の切り替え (2026-12-12) のテスト。通信しない。
- SITE_COORD_HISTORY と site_coords_on(): 切り替えの日の前は古い座標、当日からは新しい座標、履歴の無い地点はいつも今の座標。
- SITES の今の座標が、履歴の「新しい座標」と同じであること。
- 本体 (ヤマビヨリ main 8695400) の m039・m002・m073 の値であること。
"""
from datetime import date, timedelta

import pytest

from backtest import config

SITE_BY_ID = {s["site_id"]: s for s in config.SITES}

# 本体 main 8695400 (2026-12-12) の mountain_weather_core.MOUNTAINS から写した値。
PLUGIN_COORDS = {
    "karamatsu": (36.68723, 137.75469),      # m039
    "akadake": (35.97080, 138.37007),        # m002
    "adatara": (37.62112, 140.28789),        # m073
    "fuji": (35.3606, 138.7274),             # m012 (変えていない)
    "nikko_shirane": (36.7983, 139.3742),    # m056 (変えていない)
}


def test_sites_match_plugin_coords():
    for site_id, (lat, lon) in PLUGIN_COORDS.items():
        s = SITE_BY_ID[site_id]
        assert (s["lat"], s["lon"]) == (lat, lon), site_id


def test_sites_other_fields_unchanged():
    assert [s["site_id"] for s in config.SITES] == ["karamatsu", "fuji", "akadake", "nikko_shirane", "adatara"]
    k = SITE_BY_ID["karamatsu"]
    assert (k["name"], k["elevation_m"], k["station_id"]) == ("唐松岳", 2696, "48141")
    assert (SITE_BY_ID["akadake"]["station_id"], SITE_BY_ID["adatara"]["station_id"]) == ("48571", "36196")


def test_history_new_equals_current_sites():
    assert set(config.SITE_COORD_HISTORY) == {"karamatsu", "akadake", "adatara"}
    for site_id, h in config.SITE_COORD_HISTORY.items():
        s = SITE_BY_ID[site_id]
        assert h["new"] == (s["lat"], s["lon"]), site_id
        assert h["old"] != h["new"], site_id


def test_history_old_coords():
    h = config.SITE_COORD_HISTORY
    assert h["karamatsu"]["old"] == (36.7595, 137.7503)
    assert h["akadake"]["old"] == (35.9722, 138.3672)
    assert h["adatara"]["old"] == (37.6256, 140.2864)


@pytest.mark.parametrize("site_id", ["karamatsu", "akadake", "adatara"])
def test_site_coords_on_switch(site_id):
    h = config.SITE_COORD_HISTORY[site_id]
    d = h["switched_on"]
    assert config.site_coords_on(site_id, d - timedelta(days=1)) == h["old"]
    assert config.site_coords_on(site_id, date(2026, 9, 18)) == h["old"]
    assert config.site_coords_on(site_id, d) == h["new"]
    assert config.site_coords_on(site_id, d + timedelta(days=30)) == h["new"]


@pytest.mark.parametrize("site_id", ["fuji", "nikko_shirane"])
def test_site_coords_on_without_history(site_id):
    s = SITE_BY_ID[site_id]
    for d in [date(2025, 9, 1), date(2026, 12, 11), date(2026, 12, 12), date(2027, 6, 1)]:
        assert config.site_coords_on(site_id, d) == (s["lat"], s["lon"])


def test_site_coords_on_unknown_site():
    with pytest.raises(KeyError):
        config.site_coords_on("happo_ike", date(2026, 12, 12))
