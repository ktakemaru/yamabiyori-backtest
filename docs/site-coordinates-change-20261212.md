# 検証地点の座標を本体にそろえた (2026-12-12)

## なぜ直したか

`backtest/config.py` の `SITES` の座標は、Phase 1 (2026-09) のときに入れたままでした。本体 (ヤマビヨリ) は 2026-11-18 に 14 座の座標を国土地理院の山頂の点に直しました (本体 commit b1171e1)。でも、バックテストにはその直しが入っていませんでした。

いちばん大きいのは唐松岳です。バックテストの「唐松岳」の点 (36.7595, 137.7503) は、唐松岳の山頂から北へ約 8 km の、**白馬岳の山頂のすぐ近く**にありました。つまり 2025-09 から 2026-12-11 までの「唐松岳」の予報の記録は、**白馬岳付近の予報**です。比べている実況は、ずっと**アメダス白馬 (48141)** のままです (実況の側は変えていません)。

利用者の決定 (2026-12-12): 座標を本体と同じに直し、直した日を記録する。古い分は「白馬岳付近の記録」として残す。赤岳・安達太良山も合わせてそろえる。

### 古い座標と新しい座標

新しい座標は、本体 main 8695400 (2026-12-12) の `mountain_weather_core.MOUNTAINS` の値です。

| site_id | 地点 | 古い座標 (〜2026-12-11) | 新しい座標 (2026-12-12〜) | 本体の id | ずれ |
|---|---|---|---|---|---|
| karamatsu | 唐松岳 | 36.7595, 137.7503 | 36.68723, 137.75469 | m039 | 約 8.0 km (古い点は白馬岳の山頂の近く) |
| akadake | 八ヶ岳(赤岳) | 35.9722, 138.3672 | 35.97080, 138.37007 | m002 | 約 300 m |
| adatara | 安達太良山 | 37.6256, 140.2864 | 37.62112, 140.28789 | m073 | 約 510 m |
| fuji | 富士山(剣ヶ峰) | 35.3606, 138.7274 | 変えていない | m012 | なし |
| nikko_shirane | 日光白根山 | 36.7983, 139.3742 | 変えていない | m056 | なし |

- 切り替えの記録は `config.SITE_COORD_HISTORY` にあります。その日に使っていた座標は `config.site_coords_on(site_id, day)` で引けます。
- 切り替えた日 (`switched_on`) には、仮に 2026-12-12 を入れてあります。**PR を main に入れた日 (JST) に合わせて、利用者が直してください。** 毎時の収集 (GitHub Actions) は main のコードで動くので、新しい座標で取り始めるのは main に入った後の最初の回からです。
- 注意: バックテストの古い唐松岳の点は、**本体の古い点 (36.7514, 137.7622) とも違います**。確信度の写しの古いもの (下) は、本体の古い点で取っています。

## 1. 記録の見分け方 (保存の種類ごと)

どの種類でも、**取ったときの座標はファイルの中に残っています**。日付から座標を推しはかるより、ファイルの中の座標を正としてください。補いの写しや、あとから取り直したものは、予報の対象の日が古くても新しい座標になるためです。

| 保存の種類 | 置き場所 | 取ったときの座標が残るか | 残る場所 | 取る処理 | 毎時の収集で動くか |
|---|---|---|---|---|---|
| 予報の写し (系統2) | `data/snapshots/forecast/<UTC日>/<HH>Z_<model>.json.gz` | 残る | `site_defs[].lat/lon`、`request.latitude/longitude`、`body[].latitude/longitude` (マス) | `collect_forecast_snapshot.py` | 動く (スロットごとの新しいファイル。あれば取らない) |
| 補いの写し (Single Runs) | `data/snapshots/forecast_backfill/<UTC日>/<HH>Z_<model>.json.gz` | 残る | 同上 | `backfill_forecast_snapshot.py` | 動く (直近 7 日の抜けを補う。**切り替えより前のスロットも、新しい座標で補われることがある**) |
| アンサンブル全メンバー (系統3a) | `data/snapshots/ensemble/<ラン日>/<HH>Z_ecmwf_ifs025_members.json.gz` | 残る | 同上 | `collect_ensemble.py` | 動く (ランごとの新しいファイル) |
| 確信度の写し (系統3b) | `data/snapshots/plugin_confidence/<ラン日>/<HH>Z.json.gz` | 残る | `sites[].mountain.lat/lon`、`sites[].ensemble_request` | `plugin_confidence_snapshot.py` | 動く。**座標は `config.SITES` ではなく本体 `MOUNTAINS` のもの**。2026-11-18 00Z の回から新しい座標 (それより前は本体の古い点 36.7514, 137.7622 など)。`SITE_COORD_HISTORY` には従わない |
| Previous Runs (Track A) | `data/raw/previous_runs/<model>/<site_id>/YYYY-MM.json.gz` | 残る | `site.lat/lon`、`request`、`body.latitude/longitude/elevation` | `fetch_previous_runs.py` (`openmeteo_previous_runs.py`) | 動かない (手で流したときだけ) |
| Previous Runs の Parquet | `data/parquet/forecast_long.parquet` | マスだけ残る | 列 `grid_lat`・`grid_lon`・`grid_elevation_m` | `fetch_previous_runs.py` (パース) | 動かない |
| Single Runs (Track B) | `data/raw/single_runs/<model>/<run>.json.gz` | 残る | `site_defs`、`request`、`body[]` | `fetch_single_runs.py` | 動かない |
| Single Runs の Parquet | `data/parquet/single_runs_long.parquet` | **ほぼ残らない** | 列 `grid_elevation_m` だけ (緯度・経度の列が無い) | `parse_single_runs.py` | 動かない |
| Historical Forecast (冬 R1) | `data/raw/historical_forecast/<model>/<始め>_<終わり>.json.gz` | 残る | `site_defs`、`request`、`body[]` | `winter_r1.py` | 動かない |
| Historical Forecast (R12) | `data/raw/historical_forecast_r12/<model>/<始め>_<終わり>.json.gz` | 残る | 同上 | `r12_msm_retrain.py` | 動かない |
| アメダス | `data/obs/amedas/` | 関係なし (観測所の番号で持つ。変えていない) | — | `collect_amedas.py` | 動く |

### 混ざる・上書きされるおそれ

- **毎時の収集で動くもの**は、どれも「時刻 (スロット・ラン) ごとの新しいファイル」で、あれば取らない作りです。1 つのファイルに古い座標と新しい座標が混ざること、上書きされることはありません。**コードは直していません。**
  - ただし補いの写しは、切り替えの日の後に、切り替えより前のスロットを新しい座標で補うことがあります (直近 7 日)。ファイルは分かれているので混ざりません。座標は `site_defs` で見てください。
- **手で流したときだけ動くもの** (直していません。流す前の注意):
  - Previous Runs: 月ごとのファイルは、完全なものがあれば取りません (上書きしない)。でも、まだ無い月 (2026-10 以降) を今流すと、**同じ `karamatsu/` のフォルダに、新しい座標の月が古い座標の月と並びます**。`forecast_long.parquet` では `site_id` が同じになり、見分けられるのは `grid_lat/grid_lon` だけです。ECMWF の唐松岳・赤岳・安達太良山はマスが同じなので (下の 2)、**見分けられません** (気温は点の標高の分だけ違うことがあります)。流すときは `--raw-dir` で別の置き場にしてください。
  - Single Runs: `--raw-dir` を変えずに新しい期間を流すと、同じフォルダに新しい座標のランが並びます。`single_runs_long.parquet` には緯度・経度の列が無いので、**見分けられません**。
  - `winter_r1.py`・`r12_msm_retrain.py` の取得: 期間のファイルがあれば取りません。評価のときは、ファイルの中の値を `sites` (site_id) で読み、ファイルの座標は見ません。今の `SITES` (新しい座標) とファイル (古い座標) が食い違っていても、何も言いません。

## 2. 予報のマスが変わるか (Open-Meteo、2026-12-12 に確かめた)

Forecast API (`jma_msm`・`ecmwf_ifs025`) と Ensemble API (`ecmwf_ifs025`) に、古い座標と新しい座標をまとめて問い合わせました (合わせて 3 回。値の比べにもう 1 回)。

| 地点 | モデル | 古い座標のマス | 新しい座標のマス | 同じマスか | 返ってきた標高 (古い → 新しい) |
|---|---|---|---|---|---|
| 唐松岳 | MSM (Forecast) | 36.75, 137.75 | 36.70, 137.75 | **違う** | 2550 → 2660 m |
| 唐松岳 | ECMWF (Forecast) | 36.75, 137.75 | 36.75, 137.75 | 同じ | 2550 → 2660 m |
| 唐松岳 | ECMWF (Ensemble) | 36.75, 137.75 | 36.75, 137.75 | 同じ | 2550 → 2660 m |
| 赤岳 | MSM (Forecast) | 36.00, 138.375 | 36.00, 138.375 | 同じ | 2599 → 2862 m |
| 赤岳 | ECMWF (Forecast) | 36.00, 138.25 | 36.00, 138.25 | 同じ | 2599 → 2862 m |
| 赤岳 | ECMWF (Ensemble) | 36.00, 138.25 | 36.00, 138.25 | 同じ | 2599 → 2862 m |
| 安達太良山 | MSM (Forecast) | 37.70, 140.25 | 37.65, 140.25 | **違う** | 1624 → 1658 m |
| 安達太良山 | ECMWF (Forecast) | 37.75, 140.25 | 37.75, 140.25 | 同じ | 1624 → 1658 m |
| 安達太良山 | ECMWF (Ensemble) | 37.75, 140.25 | 37.75, 140.25 | 同じ | 1624 → 1658 m |

- **返ってきた「標高」はマスの標高ではありません。** 同じ ECMWF のマスでも、問い合わせた点ごとに違う値が返ります (唐松岳のマスで 2550・2660、本体の古い点では 2388)。これは問い合わせた点の地形の標高で、Open-Meteo は気温をこの標高に合わせて直します。
- 同じマスになった ECMWF の 3 地点で、1 日分の値を比べました: `cloud_cover`・`cloud_cover_low`・`relative_humidity_2m`・`precipitation`・`cloudcover_700hPa` は古い座標と新しい座標で**まったく同じ**でした。`temperature_2m` だけが違いました (最大の差: 唐松岳 0.7℃、赤岳 1.7℃、安達太良山 0.2℃)。
- 見込みでは「赤岳・安達太良山は同じマス」でしたが、**安達太良山は MSM で別のマス**でした。
- Previous Runs・Single Runs・Historical Forecast の API は問い合わせていません。同じモデルの格子を使うので同じになると考えられますが、確かめてはいません。

## 3. 古い「唐松岳」の記録について

- 2026-12-11 までの `karamatsu` の予報の記録 (確信度の写しを除く) は、**白馬岳の山頂付近 (36.7595, 137.7503) の予報**です。比べる相手は**アメダス白馬 (703 m)** です。
- ECMWF (0.25°) は、唐松岳の山頂と同じマスです。雲量・湿度・降水は同じで、気温だけ点の標高 (2550 m と 2660 m) の分だけ違います。気圧面の値から山頂の標高へ内挿するもの (`summit_interp`) は、`elevation_m` (2696 m、変えていない) を使うので変わりません。
- MSM は、唐松岳の山頂と**別のマス** (北へ 1 マス) です。MSM の「唐松岳」の数字は、白馬岳のマスの値です。

## 4. 切り替えの日をまたぐ評価・集計のプログラム (直していない。使うときの注意)

| プログラム | 読むもの・期間 | 座標の切り替えを知る手段 | 注意 |
|---|---|---|---|
| `confidence_by_hash.py` | 確信度の写しの全部 (`rglob`) | ファイルの `sites[].mountain` | 本体の座標の切り替え (2026-11-18) をもうまたいでいる。本体の版 (hash) 別の集計なので、版と座標の切り替えが重なる |
| `r12_msm_retrain.py` の `usage()` | 予報の写し (MSM) の全部 | 読んでいない | d3-4 の行を引く時間を数えるだけで、値は使わない。座標の影響は小さい |
| `check_collection.py` | 写しの全部 | 読んでいない | 抜けを数えるだけ。影響なし |
| `tracka_eval.py`・`precip_threshold.py`・`quicklook.py` (`forecast_long.parquet` を読むもの) | Parquet の全部 | `grid_lat/grid_lon` (ECMWF では見分けられない) | 今の Parquet は 2025-09〜2026-09 の古い座標だけ。**Previous Runs を同じ置き場で足して作り直すと混ざる** |
| `trackb_eval.py`・`cloud_calibration_table.py`・`quantile_map.py`・`r11_lead_mismatch.py`・`mos_export.py` (`single_runs_long.parquet` を読むもの) | Parquet の全部 | 無い | 今は 2026-06〜09 の古い座標だけ。**同じ置き場で足すと見分けられない** |
| `r11_lead_mismatch.py` | Single Runs の Parquet + `SITES` の lat/lon (日の出の時刻) | — | 直したあとに流すと、古い座標の記録に、新しい座標の日の出を使う (唐松岳で南へ約 8 km。差は数十秒ほどの見込み) |
| `winter_r1.py`・`r12_msm_levels.py` (`winter_r1.load_site_hourly`)・`r12_msm_retrain.py` | Historical Forecast の生ファイル (2026-01-14〜02-28・06-11〜09-17 / 06-11〜09-18) | 無い (`sites` の site_id だけ見る) | ファイルは古い座標のまま。直したあとに流し直しても、取り直しはしない (ファイルがあるため)。結果は前と同じはず |
| `mos_export.py` | `single_runs_long.parquet`、`SITES` の名前・標高・観測所 | — | 書き出す表に座標は入らない。ただし表の `source_sha256` に `backtest/config.py` の sha256 が入るので、書き出し直すと、数字が同じでもその値は変わる |

`config.site_coords_on()` は、どのプログラムからもまだ呼んでいません (部品だけ)。

## 5. これまでの結論のうち、古い「唐松岳」の記録を使っているもの (書き換えていない)

どれも 2026-12-11 までの古い座標の記録です。唐松岳の MSM の値は白馬岳のマスの値です。

- R1 (山頂雲量 → 晴れの確率の較正表): `cloud_calibration_table.py`・`docs/cloud-calibration-table.*`・`mos_tables/r1-summit-cloud-sunny.json` (本体に載っている表)。麓 4 地点の 1 つとして karamatsu/白馬 を使う。
- R1 の冬の暫定検証: `winter_r1.py`・`docs/r1-winter-provisional.md`・`docs/r1-winter-provisional-tables.txt`
- R12 (MSM 7 面での学習し直し・移植): `r12_msm_retrain.py`・`docs/r12-msm-retrain.md`・`docs/r12-msm-transplant.md`・`docs/r12-*-tables.txt`・`docs/r12-msm-effective-ci.txt`・`mos_tables/r1-summit-cloud-sunny-msm7*.json`
- R12 の気圧面の違い・スコアへの影響: `docs/r12-msm-levels.txt`・`docs/r12-score-effect.txt`・`docs/r12-plugin-*.md`
- R11 (リードの数え方): `docs/r11-lead-mismatch.txt`
- R8 の本体への影響: `docs/r8-plugin-effect-2026-09-18-cache.txt`・`docs/r8-plugin-refs-after.txt`
- Track A (季節): `docs/track-a-season-tables.txt`
- Track B: `docs/track-b-findings.md`・`docs/track-b-tables.txt`
- 分位点マッピング: `docs/quantile-map-tables.txt`
- 降水の閾値: `docs/precip-threshold-tables.txt`
- まとめ: `docs/product-recommendations.md`

## 6. 遡って取り直せるもの・遡れないもの

| 種類 | 遡って取り直せるか | 唐松岳だけの通信の回数の見込み |
|---|---|---|
| Previous Runs (Track A) | できる (今の 2025-09〜2026-09 の範囲。Open-Meteo が持っている間) | 2 モデル × 13 か月 = 約 26 回 |
| Single Runs (Track B) | できる (ECMWF は 2026-04-02〜、MSM は 2026-05-13〜) | 今と同じ 00Z の 98 ラン × 2 モデル = 約 196 回 (地点を唐松岳だけにすれば 1 回は軽い) |
| Historical Forecast (冬 R1・R12) | できる | 冬 R1: 6 区間 × 2 モデル = 約 12 回、R12: 4 区間 = 約 4 回 |
| 予報の写し (系統2) | **できない** (Forecast API は「今」しか返さない)。Single Runs で「別物」としては補える | — |
| アンサンブル全メンバー (系統3a) | **できない** (Ensemble API は過去 3〜4 日分だけ) | — |
| 確信度の写し (系統3b) | **できない** (アンサンブルと同じ) | — |

取り直すときは、今の置き場に書かずに、別の置き場にしてください (例: `data/raw/previous_runs_coords20261212/`、`data/raw/single_runs_coords20261212/`。`--raw-dir` で指定できる)。今の置き場のファイルは変えないでください。
