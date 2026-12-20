"""収集を強くする (2026-12-20 指示書 biyori-auto-followup 第3部)。通信なし。

- 案1: メタデータの取得が 1 回目に時間切れでも、間を空けて取り直し、2 回目で取れれば保存する。
  3 回ともだめならその段を止め、data/snapshots/collect_stops に記録する。
- 案4: 確信度の較正に使える日を「00Z の日」「代わりの日」「合計」で数える。"""
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

from backtest import calibration_days as cd
from backtest import collect_ensemble as ce

FIX = Path(__file__).parent / "fixtures"
META = {"last_run_initialisation_time": 1789711200, "last_run_modification_time": 1789743571}   # 2026-09-18 06Z
NOW = datetime(2026, 9, 18, 21, tzinfo=timezone.utc)


def load_fixture(name):
    with gzip.open(FIX / name, "rt", encoding="utf-8") as f:
        return json.load(f)


class Resp:
    def __init__(self, body, status=200, url="https://example/"):
        self._body, self.status_code, self.text, self.url = body, status, json.dumps(body), url

    def json(self):
        return self._body


class FlakySession:
    """meta.json は決めた順に (例外 or 応答) を返す。ensemble は固定の応答。"""
    def __init__(self, metas, ensemble_body=None):
        self.metas, self.ensemble_body, self.meta_calls, self.timeouts = list(metas), ensemble_body, 0, []

    def get(self, url, params=None, timeout=None):
        if "static/meta.json" in url:
            self.meta_calls += 1
            self.timeouts.append(timeout)
            m = self.metas.pop(0)
            if isinstance(m, Exception):
                raise m
            return m
        return Resp(self.ensemble_body)


@pytest.fixture
def waits(monkeypatch):
    slept = []
    monkeypatch.setattr(ce, "_sleep", slept.append)
    return slept


def test_timeout_then_success_saves(tmp_path, waits):
    raw = load_fixture("ensemble_ecmwf_ifs025_native_karamatsu_2026-09-18.json.gz")
    s = FlakySession([requests.exceptions.ReadTimeout("Read timed out. (read timeout=60)"), Resp(META), Resp(META)], raw["body"])
    r = ce.collect(session=s, run_hours=[6], snapshot_dir=tmp_path / "ensemble", now=NOW)
    assert r["action"] == "saved" and Path(r["path"]).exists()
    assert waits == [30]                                                     # 1 回目の時間切れのあと 30 秒空けて取り直した
    assert s.timeouts[0] == ce.META_TIMEOUT_SECONDS == 60
    assert not (tmp_path / "collect_stops").exists()


def test_http_error_is_retried_too(tmp_path, waits):
    s = FlakySession([Resp({"reason": "busy"}, 503), Resp({"reason": "busy"}, 503), Resp(META)])
    assert ce.fetch_meta(s) == META and waits == [30, 60]


def test_three_failures_stop_the_step_and_record_it(tmp_path, waits):
    s = FlakySession([requests.exceptions.ReadTimeout("t1"), requests.exceptions.ConnectionError("t2"),
                      requests.exceptions.ReadTimeout("t3")])
    with pytest.raises(RuntimeError, match="metadata unavailable"):
        ce.collect(session=s, run_hours=[0], snapshot_dir=tmp_path / "ensemble", now=NOW)
    assert s.meta_calls == 3 and waits == [30, 60]
    assert not (tmp_path / "ensemble").exists()                              # 何も保存していない
    rec = [json.loads(x) for x in (tmp_path / "collect_stops" / "2026-09.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rec == [{"at": "2026-09-18T21:00:00+00:00", "step": "ensemble", "why": "metadata unavailable", "attempts": 3,
                    "detail": {"reason": "t3"}}]


def _touch(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"")


def test_calibration_days_count_00z_and_fallback_days(tmp_path):
    conf, ens = tmp_path / "plugin_confidence", tmp_path / "ensemble"
    _touch(conf / "2026-12-16" / "00Z.json.gz")
    _touch(ens / "2026-12-16" / "00Z_ecmwf_ifs025_members.json.gz")
    _touch(conf / "2026-12-17" / "00Z.json.gz")                               # メンバーは無い日
    _touch(conf / "2026-12-18" / "06Z.json.gz")                               # 代わり
    _touch(ens / "2026-12-18" / "06Z_ecmwf_ifs025_members.json.gz")
    _touch(conf / "2026-12-19" / "00Z.json.gz")
    _touch(conf / "2026-12-19" / "12Z.json.gz")                               # 00Z があればその日は 00Z
    res = cd.count_days(conf, ens)
    assert (res["00Z"], res["fallback"], res["total"]) == (3, 1, 4)
    assert (res["paired_00Z"], res["paired_fallback"]) == (1, 1)
    assert res["days"]["2026-12-18"] == {"kind": "fallback", "hour": 6, "paired": True}
    text = cd.report(res, 90)
    assert "00Z の日 3 ・ 代わりの日 1 (印つき) ・ 合計 4 / 目安 90 日" in text
    assert "代わりの日: 2026-12-18(06Z)" in text
    from datetime import date
    assert cd.count_days(conf, ens, since=date(2026, 12, 18))["total"] == 2
