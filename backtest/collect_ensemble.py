"""系統3: Open-Meteo Ensemble API (ecmwf_ifs025, 50 メンバー + コントロール) の全メンバー生値を日次で蓄積する。

背景 (docs/api-findings.md §11): アンサンブルは Previous Runs / Single Runs に無く、Ensemble API 自体も
過去 3〜4 日分しか返さない (リード別アーカイブ無し)。したがって確信度 (スプレッド) の検証データは
今から貯めるしかない。スプレッド等の統計はここでは計算せず、生値をそのまま保存する (後で何を評価するか
決められるように)。

保存単位は「ラン」: メタデータ API (`.../data/ecmwf_ifs025_ensemble/static/meta.json`) の
`last_run_initialisation_time` が RUN_HOURS (既定 00Z のみ = 日次) のランで、まだ保存していなければ取る。
Forecast API と違いラン単位で保存するので、ファイルからリード時間が厳密に決まる。
    data/snapshots/ensemble/<ラン日 UTC>/<HH>Z_ecmwf_ifs025_members.json.gz

代わりのラン (--fallback-latest。2026-12-11 追加。docs/api-findings.md §11.6): 定期実行が 00Z の窓 (公開の約 11Z〜次の 06Z の
公開の約 15Z) に当たらない日が続いたため、最新ランが 00Z でなく、そのランの初期時刻の日付 (UTC) の分がまだ 1 つも
保存されていなければ、そのラン (06/12/18Z) を「代わり」として保存する (1 日 1 つまで。中身に "fallback": true)。
00Z はこれまでどおり先に取る。引数なしの動きは変えない。2026-12-20 本人の決定: 確信度の較正では、00Z が無い日は代わりも
数えてよい (代わりの日は印を付けて区別する。backtest/calibration_days.py)。

メタデータの取得 (2026-12-20 案1): 時間切れ 60 秒、取れなければ 30 秒・60 秒を空けて計 3 回。それでもだめならその回の
この段を止め、data/snapshots/collect_stops/<年-月>.jsonl に記録する (ほかの段はワークフローの continue-on-error で続く)。

内容: 5 地点 (config.SITES。2026-12-12 に唐松岳・赤岳・安達太良山を本体 MOUNTAINS の座標にそろえた。それより前の唐松岳は
白馬岳の近くの点だったが、0.25° 格子では新しい点と同じセル。docs/site-coordinates-change-20261212.md) × VARS × 51 列 × 3 時間刻み (temporal_resolution=native;
ECMWF ENS の時間解像度は 144h まで 3h、以降 6h を Open-Meteo が補間) × 16 日。1 ファイル ≈ 0.65MB (gz)。
precipitation は native では 3 時間積算 (hourly は 3 等分して 0.1mm 丸め) なので、本体の「毎時 0.1mm 以上」
判定を厳密に再現するには plugin_confidence_snapshot.py が保存する hourly 生値を使う。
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
from .collect_forecast_snapshot import META_SETTLE_SECONDS, META_URL

log = logging.getLogger(__name__)

ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
MODEL = "ecmwf_ifs025"
META_MODEL = "ecmwf_ifs025_ensemble"      # メタデータ API 上の名前 (api-findings §11.1)
SNAPSHOT_DIR = config.DATA_DIR / "snapshots" / "ensemble"
RUN_HOURS = [0]                           # 既定は 00Z のみ (日次)。--run-hours 0,12 で増やせる
FORECAST_DAYS = 16
LEVELS_HPA = [925, 850, 700, 600]         # Ensemble API で値が入る面のうち山頂内挿に使う範囲 (900/800/1000 は不要 or null)
LEVEL_VARS = [f"{k}_{lv}hPa" for lv in LEVELS_HPA for k in ("cloud_cover", "relative_humidity", "temperature", "geopotential_height")]
HOURLY_VARS = ["precipitation", "cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "temperature_2m"] + LEVEL_VARS


def run_from_meta(meta: dict) -> datetime | None:
    t = meta.get("last_run_initialisation_time") if isinstance(meta, dict) else None
    return datetime.fromtimestamp(t, timezone.utc) if isinstance(t, (int, float)) else None


def snapshot_path(run: datetime, snapshot_dir: Path = SNAPSHOT_DIR) -> Path:
    return snapshot_dir / f"{run:%Y-%m-%d}" / f"{run:%H}Z_{MODEL}_members.json.gz"


def saved_run_hours(run: datetime, snapshot_dir: Path, path_fn) -> list[int]:
    """run と同じ日 (UTC) について、path_fn(ラン, snapshot_dir) の形のファイルがある初期時刻 (時) の一覧。"""
    day = run.replace(hour=0, minute=0, second=0, microsecond=0)
    return [h for h in range(24) if path_fn(day.replace(hour=h), snapshot_dir).exists()]


FALLBACK_NOTE = "latest run was not in run_hours and nothing was saved yet for its UTC day (fallback; use in evaluation undecided)"


def build_params(sites=None) -> dict:
    sites = sites or config.SITES
    return {
        "latitude": ",".join(str(s["lat"]) for s in sites),
        "longitude": ",".join(str(s["lon"]) for s in sites),
        "models": MODEL, "hourly": ",".join(HOURLY_VARS), "forecast_days": FORECAST_DAYS,
        "temporal_resolution": "native", **config.REQUEST_UNITS,
    }


META_TIMEOUT_SECONDS = 60      # メタデータの取得の時間切れ (2026-12-20 案1。もとは 30。12/17 11:04Z に Read timed out (30) で ensemble の段が止まった)
META_RETRY_WAITS = (30, 60)    # 取れなかったら、この秒数を空けて取り直す (計 3 回。2026-12-20 案1)
_sleep = time.sleep            # テストで差し替える


def fetch_meta(session: requests.Session) -> dict:
    """メタデータ (meta.json)。時間切れ・HTTP エラー・JSON でない応答は、META_RETRY_WAITS の間を空けて取り直す。
    それでも取れなければ {"error": True, ..., "attempts": 回数} を返す (呼ぶ側がその段を止め、record_stop で記録する)。"""
    res = {}
    for i in range(len(META_RETRY_WAITS) + 1):
        try:
            r = session.get(META_URL.format(model=META_MODEL), timeout=META_TIMEOUT_SECONDS)
            if r.status_code == 200:
                return r.json()
            res = {"error": True, "status": r.status_code, "body": r.text[:200]}
        except (requests.RequestException, ValueError) as e:
            res = {"error": True, "reason": str(e)}
        if i < len(META_RETRY_WAITS):
            log.warning("metadata unavailable (%s); retry in %ds (%d/%d)", res, META_RETRY_WAITS[i], i + 1, len(META_RETRY_WAITS))
            _sleep(META_RETRY_WAITS[i])
    return {**res, "attempts": len(META_RETRY_WAITS) + 1}


def stop_dir_for(snapshot_dir: Path) -> Path:
    """段を止めた記録の置き場 (data/snapshots/collect_stops。ワークフローの git add data/snapshots でコミットされる)。"""
    return Path(snapshot_dir).parent / "collect_stops"


def record_stop(step: str, meta: dict, now: datetime, stop_dir: Path) -> Path:
    """メタデータが取れずにその回の段 (ensemble・confidence) を止めたことを、月ごとの JSON Lines に 1 行残す。
    ほかの段 (アメダス・スナップショット・補い) はワークフローの continue-on-error で続く。"""
    stop_dir.mkdir(parents=True, exist_ok=True)
    p = stop_dir / f"{now:%Y-%m}.jsonl"
    rec = {"at": now.astimezone(timezone.utc).isoformat(timespec="seconds"), "step": step, "why": "metadata unavailable",
           "attempts": meta.get("attempts"), "detail": {k: v for k, v in meta.items() if k in ("status", "reason", "body")}}
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return p


RATE_LIMIT_WAIT_SECONDS = 65   # 無料枠の分当たり上限 (600 call) は固定 1 分窓なので、429 なら次の窓まで待つ
RATE_LIMIT_MAX_WAITS = 3


def get_with_rate_limit_retry(session: requests.Session, url: str, params: dict, timeout: int):
    """HTTP 429 (Minutely API request limit exceeded) なら RATE_LIMIT_WAIT_SECONDS 待って再試行。
    members リクエスト 1 本が重み 641 call (api-findings §11.5) で分当たり 600 を超えるため、直後のリクエストは 429 になる。"""
    for i in range(RATE_LIMIT_MAX_WAITS + 1):
        r = session.get(url, params=params, timeout=timeout)
        if r.status_code != 429 or i == RATE_LIMIT_MAX_WAITS:
            return r
        log.info("HTTP 429 (rate limit); waiting %ds (%d/%d)", RATE_LIMIT_WAIT_SECONDS, i + 1, RATE_LIMIT_MAX_WAITS)
        time.sleep(RATE_LIMIT_WAIT_SECONDS)
    return r


def save_gz(path: Path, obj: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    tmp.replace(path)
    return path


def load_gz(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def take_snapshot(session: requests.Session, run: datetime, meta_before: dict, sites=None,
                  snapshot_dir: Path = SNAPSHOT_DIR, fallback: bool = False) -> Path:
    sites = sites or config.SITES
    params = build_params(sites)
    r = get_with_rate_limit_retry(session, ENSEMBLE_URL, params, timeout=300)
    try:
        body = r.json()
    except ValueError:
        raise RuntimeError(f"ensemble API: HTTP {r.status_code} non-JSON {r.text[:200]}")
    if r.status_code != 200 or (isinstance(body, dict) and body.get("error")):
        raise RuntimeError(f"ensemble API: HTTP {r.status_code} {body}")
    meta_after = fetch_meta(session)
    envelope = {
        "run_utc": run.isoformat(), "model": MODEL,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sites": [s["site_id"] for s in sites], "site_defs": sites,
        "request": params, "url": r.url, "status": r.status_code,
        "meta_before": meta_before, "meta_after": meta_after, "body": body,
    }
    if fallback:
        envelope["fallback"] = True
        envelope["fallback_note"] = FALLBACK_NOTE
    if run_from_meta(meta_after) != run:
        log.warning("run changed during fetch (before=%s after=%s)", run, run_from_meta(meta_after))
        envelope["run_ambiguous"] = True
    return save_gz(snapshot_path(run, snapshot_dir), envelope)


def fallback_skip_reason(run: datetime, snapshot_dir: Path, confidence_dir: Path) -> str | None:
    """代わりのランとして取ってよいか。よければ None、だめなら action の名前。
    その日 (UTC) のメンバーがもう 1 つでもある → skip_fallback_day_done。
    その日の確信度の写しが別のランである (メンバーだけ失敗した日) → skip_fallback_unpaired (対にならないため)。"""
    if saved_run_hours(run, snapshot_dir, snapshot_path):
        return "skip_fallback_day_done"
    from .plugin_confidence_snapshot import snapshot_path as confidence_path   # 循環 import を避ける
    if any(h != run.hour for h in saved_run_hours(run, confidence_dir, confidence_path)):
        return "skip_fallback_unpaired"
    return None


def collect(session: requests.Session = None, run_hours=None, snapshot_dir: Path = SNAPSHOT_DIR,
            now: datetime = None, fallback_latest: bool = False, confidence_dir: Path = None) -> dict:
    """メタデータの最新ランが run_hours のランで未保存なら取る。返り値 {run_utc, action, path}。
    fallback_latest=True のときは、最新ランが run_hours に無くても、その日 (UTC) の分が未保存なら代わりとして取る
    (action は saved_fallback)。"""
    session = session or requests.Session()
    run_hours = run_hours or RUN_HOURS
    now = now or datetime.now(timezone.utc)
    meta = fetch_meta(session)
    run = run_from_meta(meta)
    if run is None:
        p = record_stop("ensemble", meta, now, stop_dir_for(snapshot_dir))
        raise RuntimeError(f"metadata unavailable: {meta} (stopped the ensemble step; recorded in {p})")
    fallback = False
    if run.hour not in run_hours:
        if not fallback_latest:
            log.info("latest run %s not in run_hours %s; nothing to do", run.isoformat(), run_hours)
            return {"run_utc": run.isoformat(), "action": "skip_run_hour", "path": None}
        if confidence_dir is None:
            confidence_dir = config.DATA_DIR / "snapshots" / "plugin_confidence"
        reason = fallback_skip_reason(run, snapshot_dir, confidence_dir)
        if reason:
            log.info("latest run %s not in run_hours %s; fallback not taken (%s)", run.isoformat(), run_hours, reason)
            return {"run_utc": run.isoformat(), "action": reason, "path": None}
        log.info("latest run %s not in run_hours %s; nothing saved for its day -> fallback", run.isoformat(), run_hours)
        fallback = True
    path = snapshot_path(run, snapshot_dir)
    if path.exists():
        log.info("skip (exists) %s", path)
        return {"run_utc": run.isoformat(), "action": "skip_exists", "path": str(path)}
    mod = meta.get("last_run_modification_time")
    if isinstance(mod, (int, float)):
        wait = (datetime.fromtimestamp(mod, timezone.utc) + timedelta(seconds=META_SETTLE_SECONDS) - now).total_seconds()
        if wait > 0:
            log.info("run %s modified recently; waiting %.0fs", run.isoformat(), wait)
            time.sleep(min(wait, META_SETTLE_SECONDS))
            meta = fetch_meta(session)
            if run_from_meta(meta) != run:
                return {"run_utc": run.isoformat(), "action": "skip_run_changed_while_waiting", "path": None}
    p = take_snapshot(session, run, meta, snapshot_dir=snapshot_dir, fallback=fallback)
    log.info("saved %s", p)
    return {"run_utc": run.isoformat(), "action": "saved_fallback" if fallback else "saved", "path": str(p)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot-dir", type=Path, default=SNAPSHOT_DIR)
    ap.add_argument("--run-hours", default=",".join(str(h) for h in RUN_HOURS), help="保存対象のラン初期時刻 (UTC, カンマ区切り)")
    ap.add_argument("--fallback-latest", action="store_true",
                    help="最新ランが --run-hours に無くても、その日 (UTC) の分が未保存なら代わりとして保存する (1 日 1 つまで)")
    ap.add_argument("--confidence-dir", type=Path, default=None,
                    help="代わりのランを対にするために見る確信度の置き場 (既定 data/snapshots/plugin_confidence)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    result = collect(run_hours=[int(h) for h in args.run_hours.split(",")], snapshot_dir=args.snapshot_dir,
                     fallback_latest=args.fallback_latest, confidence_dir=args.confidence_dir)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
