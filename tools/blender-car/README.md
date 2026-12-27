# tools/blender-car — Blender headless 汽車建模測試

iPhone → AI 寫 Blender Python 腳本 → GitHub Actions 以 headless Blender 執行 → 產生 `.glb` 與渲染圖。
本測試環境與正式遊戲無關（不修改遊戲、不替換既有程序化模型），只是驗證這條資產管線與一台程序化跑車。

## 管線

```
tools/blender-car/build_car.py  ──(GitHub Actions: blender --background --python)──▶ tools/blender-car/out/
.github/workflows/blender-car.yml                                                    ├─ car.glb      車輛模型（PBR 材質、無外部貼圖）
                                                                                     ├─ car.blend    完整 .blend（含攝影棚，可再編輯）
                                                                                     ├─ car_hero.png 前 3/4 渲染
                                                                                     ├─ car_rear.png 後 3/4 渲染
                                                                                     ├─ car_side.png 車側渲染
                                                                                     └─ stats.json   三角面／尺寸／材質統計
```

- 觸發：push（`tools/blender-car/**` 或 workflow）或手動 `Actions → Blender Car Build → Run workflow`。
- Runner：`ubuntu-latest`；首次執行下載官方 Blender 4.5.18 LTS Linux 版（約 360 MB，會快取），之後直接跑。
- 渲染：Cycles CPU（40 samples + OpenImageDenoise，960×600）；不需要顯示器或 GPU。
- 產物同時上傳為 Actions artifact（`blender-car-output`）並自動 commit 回 `tools/blender-car/out/`。
- 全程不使用外部模型／貼圖：車身、座艙、輪圈、卡鉗、燈具、擾流都是腳本內的程序化幾何。

## 汽車規格（腳本預設）

- 雙門電動跑車風格，長 4.50 m × 寬 1.97 m × 高 1.24 m，軸距 2.75 m。
- 金屬藍車漆（clearcoat PBR，`--paint "#1b3f8c"` 可換色）、深色不透明玻璃罩（車頂同車色）、
  貫穿式尾燈／薄型頭燈（HDR 發光材質）、後視鏡、鴨尾、後擴散器、輪拱與腰線飾條。
- 四輪共用一份網格（輪胎、10 輻輪圈、碟盤、紅色卡鉗、鍍鉻螺帽）；輪拱以布林運算切出。
- 座標：Blender Z 向上、車頭朝 +Y，匯出 glTF 後自動轉為 Y 向上、車頭朝 −Z（Babylon 預設前方）。

## iPhone 驗收方式

1. 在 GitHub Actions 的執行頁面下載 `blender-car-output` artifact（zip，內含 `car.glb` 與三張渲染圖）。
2. 或直接看 `tools/blender-car/out/` 內的渲染圖（GitHub 可預覽 PNG）。
3. 想轉動模型：把 `car.glb` 下載到「檔案」App，在正式遊戲的資產檢視台（`tools/asset-viewer.html`）用「GLB 檔案匯入」載入即可檢視材質與各通道（不需要改遊戲）。

## 本機執行

```bash
blender --background --factory-startup --python tools/blender-car/build_car.py -- --out tools/blender-car/out
# 換色 / 不渲染：
blender --background --factory-startup --python tools/blender-car/build_car.py -- --out tools/blender-car/out --paint "#8a1c1c" --no-render
```
