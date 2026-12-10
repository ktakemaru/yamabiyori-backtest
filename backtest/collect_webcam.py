"""気象庁の火山監視カメラの画像を、日中だけ・毎時 1 枚ずつ貯める(下ごしらえ。2026-12-11。まだ定期の収集 collect.yml には入れていない)。

カメラのページ `https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php?VC=<番号>` には、直近 1 時間ほどの画像(2 分おき)の
一覧 `file_array[n]="../camera/<フォルダ>/<YYYYMMDDhhmmss>.jpg"` がある(ファイル名は撮影時刻。日本時間)。いちばん新しい 1 枚を取る。
同じカメラ・同じ時(日本時間の 1 時間)の画像をもう持っていれば取らない。1 台が失敗しても、ほかのカメラは続ける。

    python -m backtest.collect_webcam                          # 既定の保存先 data/obs/webcam/
    python -m backtest.collect_webcam --dest C:/temp/webcam     # 保存先を変える
    python -m backtest.collect_webcam --any-hour                # 日中(6〜17 時)以外でも取る(試し用)

保存: <保存先>/<カメラの番号>/<日本時間の日付>/<撮影時刻>.jpg と、同じフォルダの index.jsonl(1 枚 1 行: カメラの番号・名前・
撮影時刻・取得時刻・URL・大きさ・sha256)。縮小はしない(標準ライブラリだけでは JPEG を縮小できない)。
出典: 気象庁ホームページ(公共データ利用規約 第 1.0 版。https://www.jma.go.jp/jma/kishou/info/coment.html)。
"""
import argparse
import hashlib
import json
import logging
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import config

log = logging.getLogger(__name__)

JST = timezone(timedelta(hours=9))
BASE = "https://www.data.jma.go.jp/vois/data/obs/volcam"
OBS_DIR = config.DATA_DIR / "obs" / "webcam"
HEADERS = {"User-Agent": "yamabiyori-backtest collector (personal research; 3 cameras, 1 image/hour each)"}
SLEEP_SECONDS = 1.5
DAY_HOURS = (6, 17)                 # 日本時間。この時(両端を含む)だけ取る
MAX_IMAGE_BYTES = 5 * 1024 * 1024
CAMERAS = [   # 番号は volcam.php?VC= の値(2026-12-11 にページで確かめた)
    {"id": "30201", "name": "日光白根山 歌ヶ浜", "mountain": "日光白根山"},
    {"id": "21401", "name": "安達太良山 若宮", "mountain": "安達太良山"},
    {"id": "21402", "name": "安達太良山 鉄山", "mountain": "安達太良山"},
]
FRAME_RE = re.compile(r'"\.\./camera/([0-9A-Za-z_]+)/(\d{14})\.jpg"')


def page_url(camera_id: str) -> str:
    return f"{BASE}/volcam.php?VC={camera_id}"


def image_url(folder: str, stamp: str) -> str:
    return f"{BASE}/../camera/{folder}/{stamp}.jpg".replace("/volcam/../", "/")


def parse_frames(html: str) -> list:
    """ページの画像の一覧 → [(フォルダ, 撮影時刻の 14 桁)](新しい順。重なりなし)。"""
    seen = {}
    for folder, stamp in FRAME_RE.findall(html):
        seen[(folder, stamp)] = None
    return sorted(seen, key=lambda x: x[1], reverse=True)


def taken_at(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=JST)


def day_dir(dest: Path, camera_id: str, stamp: str) -> Path:
    return dest / camera_id / f"{taken_at(stamp):%Y-%m-%d}"


def have_hour(dest: Path, camera_id: str, stamp: str) -> bool:
    """同じカメラ・同じ時(日本時間)の画像をもう持っているか。"""
    d = day_dir(dest, camera_id, stamp)
    return d.is_dir() and any(p.name[:10] == stamp[:10] for p in d.glob("*.jpg"))


def is_daytime(now: datetime) -> bool:
    return DAY_HOURS[0] <= now.astimezone(JST).hour <= DAY_HOURS[1]


def check_image(data: bytes):
    """→ None か、使わない理由。"""
    if not data.startswith(b"\xff\xd8"):
        return "JPEG ではない"
    if len(data) > MAX_IMAGE_BYTES:
        return "大きすぎる"
    return None


def collect_camera(session, cam: dict, dest: Path, now: datetime) -> dict:
    """1 台。→ {"camera", "action", ...}(action: saved / skip_have_hour / failed)。例外は外に出さない。"""
    out = {"camera": cam["id"], "name": cam["name"]}
    try:
        r = session.get(page_url(cam["id"]), headers=HEADERS, timeout=30)
        r.raise_for_status()
        r.encoding = r.encoding or "utf-8"
        frames = parse_frames(r.text)
        if not frames:
            return {**out, "action": "failed", "reason": "ページに画像の一覧が無い"}
        folder, stamp = frames[0]
        out.update(taken_at=taken_at(stamp).isoformat(), frames_on_page=len(frames))
        if have_hour(dest, cam["id"], stamp):
            return {**out, "action": "skip_have_hour"}
        time.sleep(SLEEP_SECONDS)
        url = image_url(folder, stamp)
        r = session.get(url, headers=HEADERS, timeout=60)
        r.raise_for_status()
        why = check_image(r.content)
        if why:
            return {**out, "action": "failed", "reason": why, "url": url}
        d = day_dir(dest, cam["id"], stamp)
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f"{stamp}.jpg.tmp"
        tmp.write_bytes(r.content)
        tmp.replace(d / f"{stamp}.jpg")
        row = {"camera": cam["id"], "name": cam["name"], "taken_at": taken_at(stamp).isoformat(),
               "fetched_at": now.astimezone(JST).isoformat(timespec="seconds"), "url": url,
               "bytes": len(r.content), "sha256": hashlib.sha256(r.content).hexdigest()}
        with open(d / "index.jsonl", "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return {**out, "action": "saved", "bytes": len(r.content), "url": url}
    except requests.RequestException as e:
        return {**out, "action": "failed", "reason": f"{type(e).__name__}: {e}"}


def collect(dest: Path = OBS_DIR, cameras=None, session=None, now=None, any_hour=False) -> list:
    now = now or datetime.now(JST)
    if not any_hour and not is_daytime(now):
        return [{"action": "skip_not_daytime", "now": now.astimezone(JST).isoformat(timespec="minutes")}]
    session = session or requests.Session()
    results = []
    for i, cam in enumerate(cameras or CAMERAS):
        if i:
            time.sleep(SLEEP_SECONDS)
        res = collect_camera(session, cam, Path(dest), now)
        log.info("%s", res)
        results.append(res)
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="気象庁の火山監視カメラの画像を、日中だけ毎時 1 枚貯める(下ごしらえ)")
    ap.add_argument("--dest", type=Path, default=OBS_DIR, help=f"保存先(既定 {OBS_DIR})")
    ap.add_argument("--any-hour", action="store_true", help="日中(日本時間 6〜17 時)以外でも取る")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    results = collect(a.dest, any_hour=a.any_hour)
    print(json.dumps(results, ensure_ascii=False, indent=1))
    failed = [r for r in results if r["action"] == "failed"]
    return 1 if failed and len(failed) == len(results) else 0


if __name__ == "__main__":
    sys.exit(main())
