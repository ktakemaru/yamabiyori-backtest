"""確信度の較正に使える日を数える (2026-12-20 本人の決定 案4)。

確信度の較正では、00Z のランが無い日は、その日 (UTC) の 06/12/18Z の代わり (--fallback-latest で保存したもの) も数えてよい。
代わりの日は印を付けて区別する (00Z と同じものとは扱わない)。ここでは日ごとに
  - 00Z の日: その日の 00Z の確信度の写し (data/snapshots/plugin_confidence/<日>/00Z.json.gz) がある
  - 代わりの日: 00Z は無く、ほかの時刻の写しがある
を数え、「00Z の日」「代わりの日」「合計」を出す。メンバー (data/snapshots/ensemble) が同じランで揃っている日も添える
(スプレッドを見直すときに要る)。較正の計算そのものはまだ無い (年明けの作業)。

    python -m backtest.calibration_days              # 全期間
    python -m backtest.calibration_days --since 2026-09-18 --target 90
"""
import argparse
import json
import re
from datetime import date
from pathlib import Path

from . import config

CONF_DIR = config.DATA_DIR / "snapshots" / "plugin_confidence"
ENS_DIR = config.DATA_DIR / "snapshots" / "ensemble"
TARGET_DAYS = 90          # 較正に向けて貯める日数の目安 (2026-12 時点の計画)
_CONF_RE = re.compile(r"^(\d{2})Z\.json\.gz$")
_ENS_RE = re.compile(r"^(\d{2})Z_.*members\.json\.gz$")


def _hours(day_dir: Path, pattern) -> set[int]:
    return {int(m.group(1)) for p in day_dir.iterdir() if (m := pattern.match(p.name))} if day_dir.is_dir() else set()


def count_days(conf_dir: Path = CONF_DIR, ens_dir: Path = ENS_DIR, since: date | None = None) -> dict:
    """日ごとの区分と数。区分は "00Z" / "fallback"(代わり)。paired は同じ時刻のメンバーもある日。"""
    days = {}
    for d in sorted(p for p in Path(conf_dir).iterdir() if p.is_dir()) if Path(conf_dir).is_dir() else []:
        try:
            day = date.fromisoformat(d.name)
        except ValueError:
            continue
        if since and day < since:
            continue
        hours = _hours(d, _CONF_RE)
        if not hours:
            continue
        hour = 0 if 0 in hours else min(hours)
        kind = "00Z" if hour == 0 else "fallback"
        paired = hour in _hours(Path(ens_dir) / d.name, _ENS_RE)
        days[d.name] = {"kind": kind, "hour": hour, "paired": paired}
    n00 = sum(1 for v in days.values() if v["kind"] == "00Z")
    nfb = sum(1 for v in days.values() if v["kind"] == "fallback")
    return {"days": days, "00Z": n00, "fallback": nfb, "total": n00 + nfb,
            "paired_00Z": sum(1 for v in days.values() if v["kind"] == "00Z" and v["paired"]),
            "paired_fallback": sum(1 for v in days.values() if v["kind"] == "fallback" and v["paired"])}


def report(res: dict, target: int = TARGET_DAYS) -> str:
    lines = [f"確信度の較正に使える日: 00Z の日 {res['00Z']} ・ 代わりの日 {res['fallback']} (印つき) ・ 合計 {res['total']} / 目安 {target} 日",
             f"  同じランのメンバーもある日: 00Z {res['paired_00Z']} ・ 代わり {res['paired_fallback']}"]
    fb = [f"{d}({v['hour']:02d}Z)" for d, v in res["days"].items() if v["kind"] == "fallback"]
    if fb:
        lines.append("  代わりの日: " + ", ".join(fb))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", type=date.fromisoformat, default=None, help="この日 (UTC) から数える")
    ap.add_argument("--target", type=int, default=TARGET_DAYS, help="目安の日数 (既定 90)")
    ap.add_argument("--json", action="store_true", help="JSON で出す")
    args = ap.parse_args(argv)
    res = count_days(since=args.since)
    print(json.dumps(res, ensure_ascii=False, indent=1) if args.json else report(res, args.target))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
