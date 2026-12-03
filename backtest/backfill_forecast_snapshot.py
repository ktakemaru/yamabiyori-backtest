"""系統2 の補い: Forecast API の写しが抜けたスロットを、Single Runs API の同じモデル・同じ初期時刻のランで補う。

Forecast API は「今」しか返さないので、抜けたスロットの写しそのものは取り直せない。代わりに
Single Runs API (api-findings §2, §10.3) から「初期時刻 = スロット時刻」のランを取り、**別物として**
`data/snapshots/forecast_backfill/<UTC日>/<HH>Z_<model>.json.gz` に置く (今の写し `data/snapshots/forecast/` には書かない)。
評価のスクリプト (`r12_msm_retrain` など) は `data/snapshots/forecast/` だけを読むので、補った写しは評価に入らない。

Forecast API の写しとの違い (同じふりをしない):
- 写しは複数ランの継ぎ足し (api-findings §10.1)。補いは 1 ランだけ (初期時刻 = スロット時刻)。
  今ある写しの記録では、スロット時刻に最新だったランは ECMWF でスロット−6h が多く、MSM は −3h〜+3h に散る。
- Single Runs では jma_msm / ecmwf_ifs025 とも 900/800hPa が全 null (§10.3) なので要求しない。
  `precipitation_probability` は ecmwf_ifs025 だとリクエストごと HTTP 400、jma_msm は全 null (§2.2) なので要求しない。
- ホライズン: jma_msm 00/12Z は 79h、03/06Z は 40h、ecmwf_ifs025 00Z は 363h・06Z は 147h (§2.1)。18Z ランの有無は未確認
  (API が「ラン無し」と答えたら補えない印を残す)。最古のランは ecmwf_ifs025 2026-04-02、jma_msm 2026-05-13 (§2.1)。
ファイルには取得時刻・取得元・要求した変数・要求しなかった変数 (理由付き)・値のあった変数・全 null の変数を必ず持たせる。

通信の作り (間隔・再試行・429) は Track B の `openmeteo_single_runs.request_with_retry` をそのまま使う。
再試行を使い切って諦めたら (429 が続いた場合を含む)、その回はそこで止める (次のスロットに進まない)。

    python -m backtest.backfill_forecast_snapshot                 # 直近 LOOKBACK_DAYS 日の抜けを最大 MAX_PER_RUN 件
    python -m backtest.backfill_forecast_snapshot --dry-run       # 対象だけ表示 (通信しない)
    python -m backtest.backfill_forecast_snapshot --slot 2026-12-03T00 --models jma_msm --max 1
"""
import argparse
import gzip
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import config
from . import openmeteo_single_runs as osr
from .collect_forecast_snapshot import FORECAST_DAYS, HOURLY_VARS, SNAPSHOT_DIR, slot_for

log = logging.getLogger(__name__)

BACKFILL_DIR = config.DATA_DIR / "snapshots" / "forecast_backfill"
SOURCE = "open-meteo single-runs-api (" + osr.SINGLE_RUNS_URL + ")"

# --- 設定 (いずれも仮の値。決め方は報告 2026-12-03 を参照) ---
LOOKBACK_DAYS = 7            # 仮: check_collection の既定 (--days 7) と同じ範囲の抜けを対象にする
MAX_PER_RUN = 4              # 仮: 1 回の実行で補う上限 (スロット×モデル)。初回 20〜230 秒/本 (§10.3)。時間の上限 (下) が先に効く
MIN_RUN_AGE_HOURS = 12       # 仮: ラン初期時刻からこれだけ経ったものだけ取る。公開は ECMWF +7.7h・MSM +3.5h (§10.1)、
                             #     Single Runs に載るまでの遅れは文書に無いので余裕を見た値
TIME_BUDGET_SECONDS = 480    # 仮: 実行開始からこれを過ぎたら新しい取得を始めない (ワークフローの段は timeout 10 分)

# Single Runs で要求しない変数と理由 (api-findings の記載に基づく)
_NO_900_800 = {f"{k}_{lv}hPa": "Single Runs では 900/800hPa が全 null (api-findings §10.3)"
               for lv in (900, 800) for k in ("relative_humidity", "geopotential_height", "cloud_cover")}
NOT_REQUESTED = {
    "ecmwf_ifs025": {**_NO_900_800,
                     "precipitation_probability": "ecmwf_ifs025 では要求するとリクエストごと HTTP 400 (api-findings §2.2)"},
    "jma_msm": {**_NO_900_800,
                "precipitation_probability": "Single Runs の jma_msm では全 null (api-findings §2.2)"},
}


class BackfillStopped(Exception):
    """再試行を使い切った等で、この回の補いを止めるとき。"""


def backfill_path(slot: datetime, model: str, backfill_dir: Path = BACKFILL_DIR) -> Path:
    return backfill_dir / f"{slot:%Y-%m-%d}" / f"{slot:%H}Z_{model}.json.gz"


def unavailable_path(slot: datetime, model: str, backfill_dir: Path = BACKFILL_DIR) -> Path:
    return backfill_dir / f"{slot:%Y-%m-%d}" / f"{slot:%H}Z_{model}.unavailable.json"


def status(slot: datetime, model: str, backfill_dir: Path = BACKFILL_DIR) -> str:
    """'backfilled' (補った) / 'unavailable' (補えない) / 'pending' (まだ補っていない)。"""
    if backfill_path(slot, model, backfill_dir).exists():
        return "backfilled"
    if unavailable_path(slot, model, backfill_dir).exists():
        return "unavailable"
    return "pending"


def run_for_slot(slot: datetime) -> datetime:
    """補いに使うラン = 初期時刻がスロット時刻と同じラン。"""
    return slot


def requested_vars(model: str) -> list[str]:
    skip = NOT_REQUESTED.get(model, {})
    return [v for v in HOURLY_VARS if v not in skip]


def build_params(model: str, run: datetime, sites=None) -> dict:
    sites = sites or config.SITES
    return {
        "latitude": ",".join(str(s["lat"]) for s in sites),
        "longitude": ",".join(str(s["lon"]) for s in sites),
        "models": model, "hourly": ",".join(requested_vars(model)),
        "run": f"{run:%Y-%m-%dT%H:%M}", "forecast_days": FORECAST_DAYS,
        **config.REQUEST_UNITS,
    }


def summarize_vars(body, variables: list[str]) -> tuple[list[str], list[str], dict]:
    """全地点を通して値のあった変数 / 全 null の変数 / 変数ごとの非 null 時刻数 (地点の最大)。"""
    locs = body if isinstance(body, list) else [body]
    with_values, all_null, nonnull = [], [], {}
    for v in variables:
        n = 0
        for loc in locs:
            vals = (loc.get("hourly") or {}).get(v) if isinstance(loc, dict) else None
            if isinstance(vals, list):
                n = max(n, sum(1 for x in vals if x is not None))
        nonnull[v] = n
        (with_values if n else all_null).append(v)
    return with_values, all_null, nonnull


def candidates(now: datetime, days: int = LOOKBACK_DAYS, models=None, snapshot_dir: Path = SNAPSHOT_DIR,
               backfill_dir: Path = BACKFILL_DIR, min_run_age_hours: float = MIN_RUN_AGE_HOURS) -> list[tuple[datetime, str]]:
    """check_collection が「抜け」とする (スロット, モデル) のうち、補う対象。古い順。
    今のスロット (slot_for(now)) は通常の収集がまだ取れるので除く。補った写し・補えない印があれば除く。"""
    from .check_collection import missing_snapshot_slots   # 循環 import を避ける
    models = models or config.MODELS
    current = slot_for(now)
    out = []
    for slot, model in missing_snapshot_slots(days, now, snapshot_dir):
        if model not in models or slot >= current:
            continue
        run = run_for_slot(slot)
        if run.date() < osr.FIRST_RUN_DATE.get(model, run.date()):
            continue
        if (now - run).total_seconds() < min_run_age_hours * 3600:
            continue
        if status(slot, model, backfill_dir) != "pending":
            continue
        out.append((slot, model))
    return out


def _save_gz(path: Path, obj: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    tmp.replace(path)
    return path


def backfill_one(session: requests.Session, slot: datetime, model: str, sites=None,
                 backfill_dir: Path = BACKFILL_DIR) -> tuple[str, Path]:
    """1 スロット・1 モデルを補う。返り値 ('saved' | 'unavailable', path)。続けられない失敗は BackfillStopped。"""
    sites = sites or config.SITES
    run = run_for_slot(slot)
    params = build_params(model, run, sites)
    t0 = time.time()
    try:
        status_code, body, url = osr.request_with_retry(session, params)
    except RuntimeError as e:   # 再試行を使い切った (429 が続いた場合を含む)
        raise BackfillStopped(f"{model} {slot:%Y-%m-%dT%H}Z: {e}") from e
    elapsed = round(time.time() - t0, 1)
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if status_code == 400:
        reason = body.get("reason") if isinstance(body, dict) else str(body)
        if reason and ("not available" in reason or "modelRunUnavailable" in reason):
            p = unavailable_path(slot, model, backfill_dir)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"slot_utc": slot.isoformat(), "model": model, "run_utc": run.isoformat(),
                                     "source": SOURCE, "fetched_at": fetched_at, "reason": reason, "url": url},
                                    ensure_ascii=False), encoding="utf-8")
            log.warning("run not available: %s %s: %s", model, run.isoformat(), reason)
            return "unavailable", p
        # 変数の拒否など: 次のスロットでも同じになるので止める (印は残さない)
        raise BackfillStopped(f"{model} {slot:%Y-%m-%dT%H}Z: HTTP 400 {reason}")
    req = requested_vars(model)
    with_values, all_null, nonnull = summarize_vars(body, req)
    envelope = {
        "kind": "forecast_backfill",
        "note": "Forecast API の写しの代わりではない。Single Runs の 1 ラン (初期時刻 = スロット時刻) を別物として保存したもの",
        "source": SOURCE,
        "slot_utc": slot.isoformat(), "model": model, "run_utc": run.isoformat(),
        "fetched_at": fetched_at, "elapsed_seconds": elapsed,
        "sites": [s["site_id"] for s in sites], "site_defs": sites,
        "requested_vars": req,
        "not_requested_vars": NOT_REQUESTED.get(model, {}),
        "vars_with_values": with_values,
        "vars_all_null": all_null,
        "nonnull_hours_by_var": nonnull,
        "request": params, "url": url, "status": status_code, "body": body,
    }
    p = _save_gz(backfill_path(slot, model, backfill_dir), envelope)
    log.info("backfilled %s (%.0fs, %d vars with values, %d all-null)", p, elapsed, len(with_values), len(all_null))
    return "saved", p


def backfill(session: requests.Session = None, now: datetime = None, days: int = LOOKBACK_DAYS,
             max_per_run: int = MAX_PER_RUN, models=None, slots=None, snapshot_dir: Path = SNAPSHOT_DIR,
             backfill_dir: Path = BACKFILL_DIR, sleep_seconds: float = osr.SLEEP_SECONDS,
             time_budget_seconds: float = TIME_BUDGET_SECONDS, dry_run: bool = False) -> dict:
    session = session or requests.Session()
    now = now or datetime.now(timezone.utc)
    todo = candidates(now, days, models, snapshot_dir, backfill_dir)
    if slots:
        todo = [(s, m) for s, m in todo if s in slots]
    result = {"now": now.isoformat(timespec="seconds"), "candidates": len(todo), "saved": [], "unavailable": [],
              "stopped": None, "not_started": []}
    if dry_run:
        result["not_started"] = [f"{s:%Y-%m-%dT%H}Z/{m}" for s, m in todo]
        return result
    t_start = time.time()
    done = 0
    for i, (slot, model) in enumerate(todo):
        if done >= max_per_run or time.time() - t_start > time_budget_seconds:
            result["not_started"] = [f"{s:%Y-%m-%dT%H}Z/{m}" for s, m in todo[i:]]
            break
        try:
            kind, p = backfill_one(session, slot, model, backfill_dir=backfill_dir)
        except BackfillStopped as e:
            log.error("stopping: %s", e)
            result["stopped"] = str(e)
            result["not_started"] = [f"{s:%Y-%m-%dT%H}Z/{m}" for s, m in todo[i + 1:]]
            break
        result["saved" if kind == "saved" else "unavailable"].append(str(p))
        done += 1
        if done < max_per_run and i + 1 < len(todo):
            time.sleep(sleep_seconds)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=LOOKBACK_DAYS)
    ap.add_argument("--max", type=int, default=MAX_PER_RUN, help="1 回の実行で補う上限")
    ap.add_argument("--models", nargs="*", default=None)
    ap.add_argument("--slot", action="append", default=None, help="このスロットだけ (UTC, 例 2026-12-03T00)。複数可")
    ap.add_argument("--snapshot-dir", type=Path, default=SNAPSHOT_DIR)
    ap.add_argument("--backfill-dir", type=Path, default=BACKFILL_DIR)
    ap.add_argument("--dry-run", action="store_true", help="対象を表示するだけ (通信しない)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    slots = [datetime.strptime(s, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc) for s in args.slot] if args.slot else None
    result = backfill(days=args.days, max_per_run=args.max, models=args.models, slots=slots,
                      snapshot_dir=args.snapshot_dir, backfill_dir=args.backfill_dir, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if result["stopped"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
