"""backtest/collect_webcam.py のテスト(通信なし。ページと画像は作った値)。"""
import json
from datetime import datetime

import pytest
import requests

from backtest import collect_webcam as cw

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100

PAGE = """<script>
file_array[0]="../camera/302_820075F8/20261211082800.jpg";
file_array[1]="../camera/302_820075F8/20261211082600.jpg";
file_array[2]="../camera/302_820075F8/20261211072800.jpg";
</script><img src='../camera/302_820075F8/20261211072800.jpg' name='myImg'>"""


class Resp:
    def __init__(self, status=200, text="", content=b""):
        self.status_code, self.text, self.content, self.encoding = status, text, content, "utf-8"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


class Session:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, **k):
        self.calls.append(url)
        r = self.routes.get(url)
        if isinstance(r, Exception):
            raise r
        return r or Resp(404)


NOW = datetime(2026, 12, 11, 8, 35, tzinfo=cw.JST)
CAM = {"id": "30201", "name": "日光白根山 歌ヶ浜", "mountain": "日光白根山"}
IMG = "https://www.data.jma.go.jp/vois/data/obs/camera/302_820075F8/20261211082800.jpg"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(cw, "SLEEP_SECONDS", 0)


def test_parse_frames_newest_first():
    fr = cw.parse_frames(PAGE)
    assert fr[0] == ("302_820075F8", "20261211082800")
    assert len(fr) == 3
    assert cw.image_url(*fr[0]) == IMG


def test_saves_one_image_with_index(tmp_path):
    s = Session({cw.page_url("30201"): Resp(text=PAGE), IMG: Resp(content=JPEG)})
    res = cw.collect(tmp_path, cameras=[CAM], session=s, now=NOW)
    assert res[0]["action"] == "saved"
    d = tmp_path / "30201" / "2026-12-11"
    assert (d / "20261211082800.jpg").read_bytes() == JPEG
    row = json.loads((d / "index.jsonl").read_text(encoding="utf-8"))
    assert row["taken_at"] == "2026-12-11T08:28:00+09:00"
    assert row["fetched_at"] == "2026-12-11T08:35:00+09:00"
    assert (row["camera"], row["name"], row["bytes"]) == ("30201", "日光白根山 歌ヶ浜", len(JPEG))


def test_same_hour_is_not_fetched_again(tmp_path):
    s = Session({cw.page_url("30201"): Resp(text=PAGE), IMG: Resp(content=JPEG)})
    cw.collect(tmp_path, cameras=[CAM], session=s, now=NOW)
    later = PAGE.replace("20261211082800", "20261211083000")
    s2 = Session({cw.page_url("30201"): Resp(text=later)})
    res = cw.collect(tmp_path, cameras=[CAM], session=s2, now=NOW)
    assert res[0]["action"] == "skip_have_hour"
    assert s2.calls == [cw.page_url("30201")]                    # 画像は取りに行かない


def test_one_camera_failing_does_not_stop_the_others(tmp_path):
    cam2 = {"id": "21401", "name": "安達太良山 若宮", "mountain": "安達太良山"}
    page2 = PAGE.replace("302_820075F8", "214_82005654")
    img2 = IMG.replace("302_820075F8", "214_82005654")
    s = Session({cw.page_url("30201"): requests.ConnectionError("x"), cw.page_url("21401"): Resp(text=page2), img2: Resp(content=JPEG)})
    res = cw.collect(tmp_path, cameras=[CAM, cam2], session=s, now=NOW)
    assert [r["action"] for r in res] == ["failed", "saved"]


def test_not_jpeg_or_no_list_is_failed(tmp_path):
    s = Session({cw.page_url("30201"): Resp(text=PAGE), IMG: Resp(content=b"<html>")})
    assert cw.collect(tmp_path, cameras=[CAM], session=s, now=NOW)[0]["reason"] == "JPEG ではない"
    s = Session({cw.page_url("30201"): Resp(text="<html></html>")})
    assert cw.collect(tmp_path, cameras=[CAM], session=s, now=NOW)[0]["action"] == "failed"
    assert not any(tmp_path.rglob("*.jpg"))


def test_daytime_only(tmp_path):
    s = Session({})
    night = datetime(2026, 12, 11, 18, 0, tzinfo=cw.JST)
    assert cw.collect(tmp_path, cameras=[CAM], session=s, now=night)[0]["action"] == "skip_not_daytime"
    assert s.calls == []
    assert cw.is_daytime(datetime(2026, 12, 11, 6, 0, tzinfo=cw.JST))
    assert cw.is_daytime(datetime(2026, 12, 11, 17, 59, tzinfo=cw.JST))
    assert not cw.is_daytime(datetime(2026, 12, 11, 5, 59, tzinfo=cw.JST))


def test_default_dest_is_in_data_obs_webcam():
    assert cw.OBS_DIR.parts[-3:] == ("data", "obs", "webcam")
    assert [c["id"] for c in cw.CAMERAS] == ["30201", "21401", "21402"]
