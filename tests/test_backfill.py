"""抜けた予報の写しを Single Runs で補うコマンド (backfill_forecast_snapshot) と、収集ワークフローの文字列のテスト。
通信なし: Single Runs の応答はフィクスチャ (実際に保存した Single Runs 応答) を返す作り物のセッション。"""
import gzip
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backtest import backfill_forecast_snapshot as bf
from backtest import check_collection, config
from backtest import openmeteo_single_runs as osr

FIX = Path(__file__).parent / "fixtures"
REPO = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)   # slot_for(NOW) = 12-03 06Z (今のスロット、補いの対象外)


def fixture_body(model="jma_msm"):
    with gzip.open(FIX / f"single_runs_{model}_2026-09-01T00Z.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)["body"]


class Resp:
    def __init__(self, status, body=None, text=None):
        self.status_code, self._body, self.url = status, body, "https://single-runs-api.example/v1/forecast"
        self.text = text if text is not None else json.dumps(body)

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    def __init__(self, respond):
        self.respond, self.calls = respond, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        return self.respond(url, params)


def ok_session():
    return FakeSession(lambda url, params: Resp(200, fixture_body(params["models"])))


def write_snapshot(snap: Path, day: str, hh: str, model: str):
    p = snap / day / f"{hh}Z_{model}.json.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(p, "wt") as f:
        f.write("{}")


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """12-02 06Z〜12-03 06Z の写し。抜け = 12-02 12Z jma_msm, 12-03 00Z ecmwf_ifs025, 12-03 06Z 両モデル (今のスロット)。"""
    monkeypatch.setattr(osr.time, "sleep", lambda s: None)
    monkeypatch.setattr(bf.time, "sleep", lambda s: None)
    snap, back = tmp_path / "forecast", tmp_path / "forecast_backfill"
    for day, hh in [("2026-12-02", "06"), ("2026-12-02", "12"), ("2026-12-02", "18"), ("2026-12-03", "00")]:
        for m in config.MODELS:
            if (day, hh, m) in {("2026-12-02", "12", "jma_msm"), ("2026-12-03", "00", "ecmwf_ifs025")}:
                continue
            write_snapshot(snap, day, hh, m)
    return snap, back


def files(d: Path) -> dict:
    return {p.relative_to(d).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in d.rglob("*") if p.is_file()} if d.exists() else {}


S12 = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
S00 = datetime(2026, 12, 3, 0, tzinfo=timezone.utc)


def test_candidates_are_only_missing_past_slots(dirs):
    snap, back = dirs
    assert check_collection.missing_snapshot_slots(1, NOW, snap) == [
        (S12, "jma_msm"), (S00, "ecmwf_ifs025"),
        (datetime(2026, 12, 3, 6, tzinfo=timezone.utc), "jma_msm"),
        (datetime(2026, 12, 3, 6, tzinfo=timezone.utc), "ecmwf_ifs025")]
    # 今のスロット (06Z) は通常の収集がまだ取れるので除く
    assert bf.candidates(NOW, 1, snapshot_dir=snap, backfill_dir=back) == [(S12, "jma_msm"), (S00, "ecmwf_ifs025")]
    # ラン初期時刻から MIN_RUN_AGE_HOURS 経っていないものは除く
    assert bf.candidates(NOW, 1, snapshot_dir=snap, backfill_dir=back, min_run_age_hours=13) == [(S12, "jma_msm")]


def test_backfills_only_missing_slots_into_separate_dir(dirs):
    snap, back = dirs
    before = files(snap)
    raw_before = files(osr.RAW_DIR)
    s = ok_session()
    res = bf.backfill(session=s, now=NOW, days=1, max_per_run=10, snapshot_dir=snap, backfill_dir=back)
    assert res["stopped"] is None and len(res["saved"]) == 2 and res["unavailable"] == []
    assert [c[1]["run"] for c in s.calls] == ["2026-12-02T12:00", "2026-12-03T00:00"]
    assert [c[1]["models"] for c in s.calls] == ["jma_msm", "ecmwf_ifs025"]
    assert all(c[0] == osr.SINGLE_RUNS_URL for c in s.calls)
    # 今ある写しの場所 (と Track B の生データの場所) には書かない
    assert files(snap) == before and files(osr.RAW_DIR) == raw_before
    p = bf.backfill_path(S00, "ecmwf_ifs025", back)
    assert p == back / "2026-12-03" / "00Z_ecmwf_ifs025.json.gz" and p.exists()
    env = json.loads(gzip.decompress(p.read_bytes()))
    assert env["kind"] == "forecast_backfill" and "single-runs-api" in env["source"]
    assert env["run_utc"] == env["slot_utc"] == S00.isoformat() and env["fetched_at"]
    assert "precipitation_probability" not in env["requested_vars"]
    assert "precipitation_probability" in env["not_requested_vars"] and "cloud_cover_900hPa" in env["not_requested_vars"]
    assert set(env["vars_with_values"]) | set(env["vars_all_null"]) == set(env["requested_vars"])
    assert env["request"]["hourly"].split(",") == env["requested_vars"]
    assert env["request"]["wind_speed_unit"] == "ms" and env["request"]["timezone"] == "UTC"
    # フィクスチャに無い変数 (例 cape) は「全 null」側に入る
    assert "cape" in env["vars_all_null"] and "cloud_cover_low" in env["vars_with_values"]


def test_does_not_fetch_twice(dirs):
    snap, back = dirs
    bf.backfill(session=ok_session(), now=NOW, days=1, max_per_run=10, snapshot_dir=snap, backfill_dir=back)
    s2 = ok_session()
    res = bf.backfill(session=s2, now=NOW, days=1, max_per_run=10, snapshot_dir=snap, backfill_dir=back)
    assert s2.calls == [] and res["candidates"] == 0 and res["saved"] == []


def test_respects_per_run_cap(dirs):
    snap, back = dirs
    s = ok_session()
    res = bf.backfill(session=s, now=NOW, days=1, max_per_run=1, snapshot_dir=snap, backfill_dir=back)
    assert len(s.calls) == 1 and len(res["saved"]) == 1
    assert res["not_started"] == ["2026-12-03T00Z/ecmwf_ifs025"]
    # 次の回で残りを取る
    s2 = ok_session()
    bf.backfill(session=s2, now=NOW, days=1, max_per_run=1, snapshot_dir=snap, backfill_dir=back)
    assert [c[1]["run"] for c in s2.calls] == ["2026-12-03T00:00"]


def test_stops_on_persistent_429(dirs):
    snap, back = dirs
    s = FakeSession(lambda url, params: Resp(429, {"error": True, "reason": "Minutely API request limit exceeded"}))
    res = bf.backfill(session=s, now=NOW, days=1, max_per_run=10, snapshot_dir=snap, backfill_dir=back)
    assert res["stopped"] and "429" in res["stopped"]
    # 最初のスロットで再試行 (今の Single Runs の作りのまま) を使い切ったら、次のスロットには進まない
    assert len(s.calls) == osr.MAX_RETRIES and {c[1]["run"] for c in s.calls} == {"2026-12-02T12:00"}
    assert res["saved"] == [] and res["not_started"] == ["2026-12-03T00Z/ecmwf_ifs025"]
    assert files(back) == {}   # 補えない印も残さない (次の回でまた試す)


def test_run_not_available_leaves_marker_and_is_not_retried(dirs):
    snap, back = dirs
    s = FakeSession(lambda url, params: Resp(400, {"error": True, "reason": "The requested model run is not available."}))
    res = bf.backfill(session=s, now=NOW, days=1, max_per_run=10, snapshot_dir=snap, backfill_dir=back)
    assert len(res["unavailable"]) == 2 and res["saved"] == []
    assert bf.status(S12, "jma_msm", back) == "unavailable"
    s2 = ok_session()
    bf.backfill(session=s2, now=NOW, days=1, max_per_run=10, snapshot_dir=snap, backfill_dir=back)
    assert s2.calls == []


def test_other_400_stops_without_marker(dirs):
    snap, back = dirs
    s = FakeSession(lambda url, params: Resp(400, {"error": True, "reason": "Invalid value: Cannot initialize ..."}))
    res = bf.backfill(session=s, now=NOW, days=1, max_per_run=10, snapshot_dir=snap, backfill_dir=back)
    assert res["stopped"] and len(s.calls) == 1 and files(back) == {}


def test_dry_run_makes_no_requests(dirs):
    snap, back = dirs
    s = ok_session()
    res = bf.backfill(session=s, now=NOW, days=1, snapshot_dir=snap, backfill_dir=back, dry_run=True)
    assert s.calls == [] and res["not_started"] == ["2026-12-02T12Z/jma_msm", "2026-12-03T00Z/ecmwf_ifs025"]


def test_check_collection_labels_gaps_but_still_counts_them(dirs):
    snap, back = dirs
    _, problems_before = check_collection.check_snapshots(1, NOW, snap, back)
    bf.backfill(session=ok_session(), now=NOW, days=1, max_per_run=1, snapshot_dir=snap, backfill_dir=back)
    p = bf.unavailable_path(S00, "ecmwf_ifs025", back)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}", encoding="utf-8")
    lines, problems = check_collection.check_snapshots(1, NOW, snap, back)
    assert problems == problems_before and len(problems) == 4   # 赤にする条件は変わらない
    text = "\n".join(lines)
    assert "12Z/jma_msm:MISSING[backfilled]" in text
    assert "00Z/ecmwf_ifs025:MISSING[unavailable]" in text
    assert "06Z/jma_msm:MISSING[pending]" in text
    assert "2026-12-02: 5/6" in text
    assert "backfilled 1" in text and "unavailable 1" in text and "pending 2" in text


# ---- ワークフロー (.github/workflows/collect.yml) ----

def test_workflow_collect_cron_is_hourly_and_if_matches():
    wf = (REPO / ".github" / "workflows" / "collect.yml").read_text(encoding="utf-8")
    crons = re.findall(r'- cron: "([^"]+)"', wf)
    assert crons == ["20 * * * *", "50 0 * * *", "7,37 11-15 * * *"]   # 3 つ目は 00Z ENS の公開の窓 (2026-12-20 本人の承認)
    assert "github.event.schedule == '20 * * * *'" in wf      # 収集ジョブ
    assert "github.event.schedule == '7,37 11-15 * * *'" in wf   # 収集ジョブ (00Z ENS の窓)
    assert "github.event.schedule == '50 0 * * *'" in wf      # 欠損チェック (変えない)
    assert "*/3" not in wf


def test_workflow_collects_on_the_gap_check_run_too():
    """欠損チェックの回 (50 0) でも収集ジョブが動く (2026-12-16 本人の決定)。"""
    wf = (REPO / ".github" / "workflows" / "collect.yml").read_text(encoding="utf-8")
    ifs = re.findall(r"^    if: (.+)$", wf, flags=re.M)      # ジョブの条件 (収集, 欠損チェック)
    assert len(ifs) == 2
    assert "'20 * * * *'" in ifs[0] and "'50 0 * * *'" in ifs[0]
    assert "'20 * * * *'" not in ifs[1] and "'50 0 * * *'" in ifs[1]
    assert "cancel-in-progress: false" in wf


def test_workflow_backfill_step_is_after_collectors_and_before_commit():
    wf = (REPO / ".github" / "workflows" / "collect.yml").read_text(encoding="utf-8")
    i_conf = wf.index("python -m backtest.plugin_confidence_snapshot")
    i_back = wf.index("python -m backtest.backfill_forecast_snapshot")
    i_commit = wf.index("name: Commit data")
    assert i_conf < i_back < i_commit
    step = wf[wf.rindex("- name:", 0, i_back):i_back]
    assert "continue-on-error: true" in step and "timeout-minutes:" in step
    assert "git add data/obs data/snapshots" in wf   # data/snapshots/forecast_backfill を含む


def test_workflow_never_embeds_inputs_in_run_scripts():
    """手動起動の値を run: の文に直接埋め込まない (命令の紛れ込みを防ぐ)。環境変数で渡し、引用して使う。"""
    wf = (REPO / ".github" / "workflows" / "collect.yml").read_text(encoding="utf-8")
    lines = [l.strip() for l in wf.splitlines() if re.search(r"\$\{\{[^}]*(inputs\.|github\.event\.inputs)", l)]
    assert lines == ["ENSEMBLE_RUN_HOURS: ${{ inputs.ensemble_run_hours || '0' }}"]
    assert wf.count('--run-hours "$ENSEMBLE_RUN_HOURS"') == 2


def test_workflow_checks_run_hours_before_anything_else():
    wf = (REPO / ".github" / "workflows" / "collect.yml").read_text(encoding="utf-8")
    assert wf.index("name: Check inputs") < wf.index("uses: actions/checkout")
    pattern = re.search(r"pattern='([^']+)'", wf).group(1)
    for ok in ("0", "12", "0,12", "0,6,12,18", "23"):
        assert re.fullmatch(pattern, ok), ok
    for bad in ("", "24", "0,", ",0", "0, 12", "-1", "0;ls", '0"; ls; "', "$(ls)", "0\nls", "`ls`"):
        assert not re.fullmatch(pattern, bad), bad
