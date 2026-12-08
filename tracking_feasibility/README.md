# 実証実験: 競馬中継映像からの馬番・位置の画像認識（自作素材）

調査結果と判定は [REPORT.md](REPORT.md)（v1: リアルタイム中継）、[REPORT_replay.md](REPORT_replay.md)（v2: レース再現動画素材サービス）、[REPORT_g1.md](REPORT_g1.md)（v3: 各馬ラップ・ポジションマップを使う GⅠ 専用素材）を参照。

JRA の映像・音声・グラフィックは一切使っていません。すべて自作の合成素材です。

| ファイル | 内容 |
|---|---|
| `synth_race.py` | 正解付きの合成レース映像を作る（18頭・東京芝1600m相当の簡略コース・10fps・1920x1080・H.264 4Mbps） |
| `analyze.py` | 映像だけを OpenCV + Tesseract OCR で解析し、正解と比べて精度・取りこぼし・処理時間を出す |
| `out/results.json` | 実験結果（数値） |
| `out/contact.jpg` | 合成映像のサンプルフレーム |
| `offline_analyze.py` | v2: 全フレーム・専用分類器・トラックレット単位の馬番確定（実測/推定/データなしを区別） |
| `results_reconstruct.py` | v2: 公式成績と同じ粒度の事実だけから展開を再現し誤差を測る |
| `render_recon.py` | v2: 再現データから MP4 / WebM(アルファ) / ProRes 4444(アルファ) を書き出し、形式と透過を検証 |
| `out/offline_results.json`, `out/results_recon.json`, `out/render/*_check.json` | v2 の結果 |
| `lap_recon.py` | v3: 各馬の200m通過時刻から位置を補間（M1〜M5）し、前回方式（M0）と位置誤差・前後関係・追い抜きを比較 → `out/lap_recon_results.json` |
| `lap_render.py` | v3: 補間結果を独自グラフィックで描画し MP4 / グリーンバックMP4 / 透過WebM / ProRes 4444 / QuickTime Animation / PNG連番 を書き出す |
| `gui_app.py` | v3: 表を貼り付けるだけで書き出せる GUI（http://127.0.0.1:5055） |
| `test_gui.py`, `compat_check.py` | v3: GUI の自動操作試験、書き出しファイルの形式・透過・再生確認 |
| `out/render/previews.jpg` | 書き出した再現動画のプレビュー（上: トラッキング表示解析、下: 公式記録型） |

```bash
pip install opencv-python-headless numpy scipy pytesseract
sudo apt-get install -y tesseract-ocr ffmpeg
python synth_race.py   # out/race.mp4, out/truth.npz（約2分）
python analyze.py      # out/results.json（4コアで約4分。OMP_THREAD_LIMIT=1 必須）
# v2
pip install scikit-learn scikit-image
for s in 8 9 101 102; do python synth_race.py $s races/s$s; done
python offline_analyze.py           # 学習: s101,s102 / 評価: out(s7), s8, s9
python results_reconstruct.py
python render_recon.py results out  # out/render/replay_results.*
python render_recon.py overlay out  # out/render/replay_overlay.*
# v3
pip install flask playwright scipy pillow
python lap_recon.py        # 40レース×3条件の比較（4コアで数分）
python lap_render.py       # 合成サンプル1レースを全形式で書き出し → out/lap_render/
python compat_check.py     # out/lap_render/compat.json
python gui_app.py          # GUI
python test_gui.py         # GUI 自動試験 → out/gui/
```

## 合成素材の前提（実映像との違い）

- **実験A（トラッキング表示あり）**: 画面下部の「位置バー」（先頭からの差を横軸、内外を縦軸に、枠色の丸に馬番を書いたアイコン）と、
  右上のコース図、残り距離テロップを自作した。**JRA の実際のトラッキンググラフィックの意匠・配置・表示項目は未確認**
  （この環境からは jra.jp に直接アクセスできず、報道記事のみ確認）。途中 8 秒間オーバーレイが消える区間を入れた。
- **実験B（表示なし）**: 横からの追走カメラ（寄り・引き）、俯瞰、正面（ゲート・直線）を切り替える。
  ゼッケンは白地に黒の数字。実際の中継より背景・照明・馬体・騎手の姿勢が単純で、モーションブラーや砂埃、雨、
  ゼッケンのしわ・傾きもない。したがって **この実験の数値は実映像での上限（楽観値）** と考えること。
- 合成のレース展開は精度測定用のテストデータであり、実レースの補完や配信に使うものではない。
