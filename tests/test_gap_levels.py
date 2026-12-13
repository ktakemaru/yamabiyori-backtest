"""欠損チェックの区分 (2026-12-13。本人の決定 13 番) の単体テスト。ネットワーク不使用。

補い済み (Single Runs の写しがある) のスナップショットと、代わりのラン (--fallback-latest) があるアンサンブルの抜けは
「注意」(WARN) にし、補いも代わりも無い抜けだけを「失敗」(FAIL) にする。抜けとして数えること (problems) は変えない。"""
from datetime import datetime, timezone

from backtest import backfill_forecast_snapshot as bf
from backtest import check_collection as cc
from backtest import collect_ensemble as ce
from backtest import config
from backtest import plugin_confidence_snapshot as pcs

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)   # slot_for(NOW) = 12-03 06Z


def utc(y, mo, d, h=0):
    return datetime(y, mo, d, h, tzinfo=timezone.utc)


def touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    ce.save_gz(path, {"run_utc": "x"})


def snapshots(tmp_path):
    """12-02 06Z〜12-03 06Z。抜け = 12-02 12Z jma_msm (補い済み)、12-03 00Z ecmwf_ifs025 (補えない)、12-03 06Z 両モデル (まだ)。"""
    snap, back = tmp_path / "forecast", tmp_path / "forecast_backfill"
    for day, hh in [("2026-12-02", "06"), ("2026-12-02", "12"), ("2026-12-02", "18"), ("2026-12-03", "00")]:
        for m in config.MODELS:
            if (day, hh, m) in {("2026-12-02", "12", "jma_msm"), ("2026-12-03", "00", "ecmwf_ifs025")}:
                continue
            touch(snap / day / f"{hh}Z_{m}.json.gz")
    touch(bf.backfill_path(utc(2026, 12, 2, 12), "jma_msm", back))
    p = bf.unavailable_path(utc(2026, 12, 3, 0), "ecmwf_ifs025", back)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}", encoding="utf-8")
    return snap, back


def test_backfilled_snapshot_is_warning_others_fail(tmp_path):
    snap, back = snapshots(tmp_path)
    levels = {}
    _, problems = cc.check_snapshots(1, NOW, snap, back, levels=levels)
    _, problems_plain = cc.check_snapshots(1, NOW, snap, back)
    assert problems == problems_plain and len(problems) == 4       # 抜けの数え方は変わらない
    assert levels["snapshot missing 2026-12-02 12Z jma_msm"] == cc.WARN          # 補い済み
    assert levels["snapshot missing 2026-12-03 00Z ecmwf_ifs025"] == cc.FAIL     # 補えない
    assert {levels[p] for p in problems if "06Z" in p} == {cc.FAIL}             # まだ補っていない
    fails, warns = cc.split_levels(problems, levels)
    assert warns == ["snapshot missing 2026-12-02 12Z jma_msm"] and len(fails) == 3


def test_ensemble_fallback_is_warning_without_fallback_fails(tmp_path):
    ens, conf = tmp_path / "ens", tmp_path / "conf"
    touch(ce.snapshot_path(utc(2026, 12, 8, 0), ens))
    touch(pcs.snapshot_path(utc(2026, 12, 8, 0), conf))
    touch(ce.snapshot_path(utc(2026, 12, 9, 12), ens))
    touch(pcs.snapshot_path(utc(2026, 12, 9, 12), conf))
    touch(ce.snapshot_path(utc(2026, 12, 10, 6), ens))          # 確信度の代わりは無い日
    levels = {}
    _, problems = cc.check_ensemble(3, utc(2026, 12, 10, 20), ens, conf, levels=levels)
    assert len(problems) == 4                                     # 12/9・12/10 の 00Z は抜けのまま数える
    assert levels["ensemble missing 2026-12-09 00Z members"] == cc.WARN
    assert levels["ensemble missing 2026-12-09 00Z confidence"] == cc.WARN
    assert levels["ensemble missing 2026-12-10 00Z members"] == cc.WARN
    assert levels["ensemble missing 2026-12-10 00Z confidence"] == cc.FAIL    # 代わりがあるのはメンバーだけ


def test_unlabelled_gaps_are_failures():
    """区分の無い抜け (アメダスの抜け) は失敗。"""
    fails, warns = cc.split_levels(["amedas 2026-12-01: missing hours ['0100']", "x"], {"x": cc.WARN})
    assert fails == ["amedas 2026-12-01: missing hours ['0100']"] and warns == ["x"]


def _main_with(monkeypatch, amedas, snaps, ens):
    """main() の 3 つの確認を差し替える (各 (lines, problems, {抜け: 区分}))。"""
    def fake(result):
        def f(*a, levels=None, **k):
            if levels is not None:
                levels.update(result[2])
            return result[0], result[1]
        return f
    monkeypatch.setattr(cc, "check_amedas", lambda *a, **k: (amedas[0], amedas[1]))
    monkeypatch.setattr(cc, "check_snapshots", fake(snaps))
    monkeypatch.setattr(cc, "check_ensemble", fake(ens))
    return cc.main(["--days", "1"])


def test_main_exit_code_zero_when_only_warnings(monkeypatch, capsys):
    rc = _main_with(monkeypatch, ([], []), ([], ["s1"], {"s1": cc.WARN}), ([], ["e1"], {"e1": cc.WARN}))
    out = capsys.readouterr().out
    assert rc == 0 and "注意 (WARN): 2" in out and "失敗" not in out


def test_main_exit_code_one_when_any_failure(monkeypatch, capsys):
    rc = _main_with(monkeypatch, ([], []), ([], ["s1", "s2"], {"s1": cc.WARN, "s2": cc.FAIL}), ([], [], {}))
    out = capsys.readouterr().out
    assert rc == 1 and "失敗 (FAIL): 1" in out and "注意 (WARN): 1" in out


def test_main_ok_when_no_gaps(monkeypatch, capsys):
    rc = _main_with(monkeypatch, ([], []), ([], [], {}), ([], [], {}))
    assert rc == 0 and "OK: no gaps" in capsys.readouterr().out
