"""系統3 の代わりのラン (--fallback-latest, 2026-12-11) の単体テスト。ネットワーク不使用。

00Z が最新のとき / 00Z でなくその日が未保存のとき / その日がもう保存済みのとき / 引数なしのとき、
確信度の写しが同じランで対になること、check_collection の「代わり」の表示、ワークフローの引数を確かめる。"""
import re
import types
from datetime import datetime, timezone
from pathlib import Path

from backtest import check_collection
from backtest import collect_ensemble as ce
from backtest import plugin_confidence_snapshot as pcs

REPO = Path(__file__).resolve().parents[1]


def utc(y, mo, d, h=0):
    return datetime(y, mo, d, h, tzinfo=timezone.utc)


def meta_for(run: datetime) -> dict:
    t = int(run.timestamp())
    return {"last_run_initialisation_time": t, "last_run_modification_time": t + 4 * 3600}


class FakeResponse:
    def __init__(self, body, status=200, url="https://example/"):
        self._body, self.status_code, self.url, self.text = body, status, url, "{}"

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        for key, body in self.routes.items():
            if key in url:
                return FakeResponse(body, url=url)
        raise AssertionError(f"unexpected url {url}")


BODY = {"hourly": {"time": ["2026-12-10T12:00"], "cloud_cover": [50]}}


def ens_session(run):
    return FakeSession({"static/meta.json": meta_for(run), "v1/ensemble": BODY})


def touch(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    ce.save_gz(path, {"run_utc": "x"})


# ---- collect_ensemble ----

def test_00z_latest_is_saved_as_before_with_or_without_flag(tmp_path):
    run = utc(2026, 12, 10, 0)
    now = utc(2026, 12, 10, 20)
    for flag, d in [(False, tmp_path / "a"), (True, tmp_path / "b")]:
        r = ce.collect(session=ens_session(run), run_hours=[0], snapshot_dir=d, now=now,
                       fallback_latest=flag, confidence_dir=tmp_path / "conf")
        assert r["action"] == "saved"
        env = ce.load_gz(Path(r["path"]))
        assert Path(r["path"]).name == "00Z_ecmwf_ifs025_members.json.gz"
        assert env["run_utc"] == "2026-12-10T00:00:00+00:00" and "fallback" not in env


def test_without_flag_non_00z_is_skipped_and_nothing_written(tmp_path):
    run = utc(2026, 12, 10, 12)
    s = ens_session(run)
    r = ce.collect(session=s, run_hours=[0], snapshot_dir=tmp_path, now=utc(2026, 12, 11, 2))
    assert r == {"run_utc": "2026-12-10T12:00:00+00:00", "action": "skip_run_hour", "path": None}
    assert not any(tmp_path.rglob("*")) and not any("v1/ensemble" in c for c in s.calls)


def test_flag_saves_non_00z_when_day_unsaved(tmp_path):
    run = utc(2026, 12, 10, 12)
    s = ens_session(run)
    r = ce.collect(session=s, run_hours=[0], snapshot_dir=tmp_path, now=utc(2026, 12, 11, 2),
                   fallback_latest=True, confidence_dir=tmp_path / "conf")
    assert r["action"] == "saved_fallback"
    p = Path(r["path"])
    assert p == tmp_path / "2026-12-10" / "12Z_ecmwf_ifs025_members.json.gz"   # 名前は今の形のまま (初期時刻の時つき)
    env = ce.load_gz(p)
    assert env["run_utc"] == "2026-12-10T12:00:00+00:00"                        # 中身に初期時刻
    assert env["fallback"] is True and env["fallback_note"]
    assert sum("v1/ensemble" in c for c in s.calls) == 1                         # 通信はメンバー 1 本 (今と同じ)


def test_flag_skips_when_day_already_has_00z_or_a_fallback(tmp_path):
    touch(ce.snapshot_path(utc(2026, 12, 10, 0), tmp_path))
    s = ens_session(utc(2026, 12, 10, 6))
    r = ce.collect(session=s, run_hours=[0], snapshot_dir=tmp_path, now=utc(2026, 12, 10, 20),
                   fallback_latest=True, confidence_dir=tmp_path / "conf")
    assert r["action"] == "skip_fallback_day_done" and r["path"] is None
    assert not any("v1/ensemble" in c for c in s.calls)
    # 代わりが 1 つあれば、同じ日のほかのランは取らない (1 日 1 つまで)
    d2 = tmp_path / "other"
    touch(ce.snapshot_path(utc(2026, 12, 9, 6), d2))
    r = ce.collect(session=ens_session(utc(2026, 12, 9, 18)), run_hours=[0], snapshot_dir=d2, now=utc(2026, 12, 10, 8),
                   fallback_latest=True, confidence_dir=tmp_path / "conf")
    assert r["action"] == "skip_fallback_day_done"
    assert ce.saved_run_hours(utc(2026, 12, 9, 18), d2, ce.snapshot_path) == [6]


def test_flag_does_not_touch_other_days(tmp_path):
    touch(ce.snapshot_path(utc(2026, 12, 9, 0), tmp_path))      # 前の日の 00Z があっても
    r = ce.collect(session=ens_session(utc(2026, 12, 10, 6)), run_hours=[0], snapshot_dir=tmp_path, now=utc(2026, 12, 10, 20),
                   fallback_latest=True, confidence_dir=tmp_path / "conf")
    assert r["action"] == "saved_fallback"                         # 12/10 は未保存なので取る


def test_members_fallback_skipped_when_confidence_of_other_run_exists(tmp_path):
    conf = tmp_path / "conf"
    touch(pcs.snapshot_path(utc(2026, 12, 10, 0), conf))         # 確信度だけ 00Z がある日 (メンバーが失敗した日)
    r = ce.collect(session=ens_session(utc(2026, 12, 10, 6)), run_hours=[0], snapshot_dir=tmp_path / "ens",
                   now=utc(2026, 12, 10, 20), fallback_latest=True, confidence_dir=conf)
    assert r["action"] == "skip_fallback_unpaired"


def test_main_cli_flag(tmp_path, monkeypatch):
    seen = {}

    def fake_collect(**kw):
        seen.update(kw)
        return {"action": "x"}
    monkeypatch.setattr(ce, "collect", fake_collect)
    ce.main(["--snapshot-dir", str(tmp_path)])
    assert seen["fallback_latest"] is False and seen["run_hours"] == [0]
    ce.main(["--snapshot-dir", str(tmp_path), "--fallback-latest", "--confidence-dir", str(tmp_path / "c")])
    assert seen["fallback_latest"] is True and seen["confidence_dir"] == tmp_path / "c"


# ---- plugin_confidence_snapshot (本体はにせもので差し替える。本体の有無によらない) ----

def fake_plugin(monkeypatch):
    mountains = [{"name": s["name"], "lat": s["lat"], "lon": s["lon"], "elevation_m": 2000} for s in pcs.config.SITES]
    core = types.SimpleNamespace(MOUNTAINS=mountains, nearest_pressure_level=lambda elev: 850)
    detail = types.SimpleNamespace(FORECAST_DAYS=14, ENSEMBLE_MODEL="ecmwf_ifs025", ENSEMBLE_MEMBER_COUNT=50,
                                   CONFIDENCE_MIN_DAYS_OUT=2, ENSEMBLE_PRECIP_WET_THRESHOLD_MM=0.2)
    detail.compute_ensemble_confidence_by_day = lambda lat, lon, cv, tv, sun: {"2026-12-13": {"confidence": 3}}
    monkeypatch.setattr(pcs, "load_plugin", lambda plugin_dir: (core, detail))
    monkeypatch.setattr(pcs.time, "sleep", lambda s: None)


def conf_session(run):
    sun = [{"daily": {"time": ["2026-12-13"], "sunrise": ["2026-12-13T06:40"]}} for _ in pcs.config.SITES]
    return FakeSession({"static/meta.json": meta_for(run), "v1/ensemble": BODY, "v1/forecast": sun})


def test_confidence_without_flag_unchanged(tmp_path, monkeypatch):
    fake_plugin(monkeypatch)
    s = conf_session(utc(2026, 12, 10, 12))
    r = pcs.snapshot(plugin_dir=tmp_path, session=s, snapshot_dir=tmp_path / "conf")
    assert r["action"] == "skip_run_hour" and not (tmp_path / "conf").exists()


def test_confidence_fallback_pairs_with_members_of_same_run(tmp_path, monkeypatch):
    fake_plugin(monkeypatch)
    run = utc(2026, 12, 10, 12)
    ens, conf = tmp_path / "ens", tmp_path / "conf"
    # 同じランのメンバーが無ければ取らない
    r = pcs.snapshot(plugin_dir=tmp_path, session=conf_session(run), snapshot_dir=conf, fallback_latest=True, ensemble_dir=ens)
    assert r["action"] == "skip_fallback_unpaired"
    # 別のランのメンバーしか無いときも取らない
    touch(ce.snapshot_path(utc(2026, 12, 10, 6), ens))
    r = pcs.snapshot(plugin_dir=tmp_path, session=conf_session(run), snapshot_dir=conf, fallback_latest=True, ensemble_dir=ens)
    assert r["action"] == "skip_fallback_unpaired"
    # 同じランのメンバーがあれば、対にして保存
    touch(ce.snapshot_path(run, ens))
    r = pcs.snapshot(plugin_dir=tmp_path, session=conf_session(run), snapshot_dir=conf, fallback_latest=True, ensemble_dir=ens)
    assert r["action"] == "saved_fallback" and Path(r["path"]) == conf / "2026-12-10" / "12Z.json.gz"
    env = ce.load_gz(Path(r["path"]))
    assert env["run_utc"] == "2026-12-10T12:00:00+00:00" and env["fallback"] is True
    # その日はもう保存済み
    r = pcs.snapshot(plugin_dir=tmp_path, session=conf_session(utc(2026, 12, 10, 18)), snapshot_dir=conf,
                     fallback_latest=True, ensemble_dir=ens)
    assert r["action"] == "skip_fallback_day_done"


def test_confidence_00z_with_flag_saved_as_before(tmp_path, monkeypatch):
    fake_plugin(monkeypatch)
    r = pcs.snapshot(plugin_dir=tmp_path, session=conf_session(utc(2026, 12, 10, 0)), snapshot_dir=tmp_path / "conf",
                     fallback_latest=True, ensemble_dir=tmp_path / "ens")   # 00Z はメンバーが無くても今までどおり取る
    assert r["action"] == "saved" and "fallback" not in ce.load_gz(Path(r["path"]))


# ---- check_collection ----

def test_check_ensemble_counts_00z_gap_and_shows_fallback(tmp_path):
    ens, conf = tmp_path / "ens", tmp_path / "conf"
    touch(ce.snapshot_path(utc(2026, 12, 8, 0), ens))
    touch(pcs.snapshot_path(utc(2026, 12, 8, 0), conf))
    touch(ce.snapshot_path(utc(2026, 12, 9, 12), ens))
    touch(pcs.snapshot_path(utc(2026, 12, 9, 12), conf))
    touch(ce.snapshot_path(utc(2026, 12, 10, 6), ens))          # 確信度は無い日
    lines, problems = check_collection.check_ensemble(3, utc(2026, 12, 10, 20), ens, conf)
    assert len(problems) == 4                                     # 12/9・12/10 の 00Z は抜けのまま数える
    text = "\n".join(lines)
    assert re.search(r"2026-12-08 00Z: members confidence$", text, re.M)
    assert "2026-12-09 00Z: members:MISSING confidence:MISSING  代わり: 12Z" in text
    assert "2026-12-10 00Z: members:MISSING confidence:MISSING  代わり: 06Z(members only)" in text


# ---- ワークフロー ----

def test_workflow_system3_steps_use_fallback_flag():
    wf = (REPO / ".github" / "workflows" / "collect.yml").read_text(encoding="utf-8")
    for mod in ("collect_ensemble", "plugin_confidence_snapshot"):
        line = next(l for l in wf.splitlines() if f"python -m backtest.{mod}" in l)
        assert "--fallback-latest" in line and "--run-hours" in line
    assert "check_collection --days 7" in wf and "--fallback" not in wf.split("check_collection")[1].splitlines()[0]
