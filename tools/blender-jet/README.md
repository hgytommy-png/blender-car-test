# tools/blender-jet — Blender headless GY-1 玩家機建模

用與 `tools/blender-car` 同一條管線（iPhone → AI 寫 Blender Python 腳本 → GitHub Actions headless Blender → `.glb`＋渲染圖）
重建遊戲的玩家機 GY-1。本目錄只負責建模與產出；遊戲端整合在 `src/assets/models/jet-glb.js` 與 `src/assets/glb/gy1.glb`。

## 管線

```
tools/blender-jet/build_jet.py  ──(GitHub Actions: blender --background --python)──▶ tools/blender-jet/out/
.github/workflows/blender-jet.yml                                                    ├─ gy1.glb      玩家機模型（分件節點＋PBR 材質＋內嵌細節貼圖）
                                                                                     ├─ gy1.blend    完整 .blend（含攝影棚，可再編輯）
                                                                                     ├─ jet_hero.png 前 3/4 渲染
                                                                                     ├─ jet_rear.png 後 3/4 渲染
                                                                                     ├─ jet_top.png  俯視渲染
                                                                                     ├─ tex/         細節貼圖 PNG（albedo／normal／ORM，已內嵌進 GLB）
                                                                                     └─ stats.json   三角面／分件／材質／貼圖統計
```

- 觸發：push（`tools/blender-jet/**` 或 workflow）或手動 `Actions → Blender Jet Build → Run workflow`。
- Runner：`ubuntu-latest`；沿用和 `Blender Car Build` 相同的 Blender 4.5.18 LTS 快取。
- 渲染：Cycles CPU（36 samples + OpenImageDenoise，960×600）。
- 產物上傳為 artifact（`blender-jet-output`）並自動 commit 回 `tools/blender-jet/out/`。
- 遊戲實際載入的是複製到 `src/assets/glb/gy1.glb` 的同一顆 GLB（FreeMilk 預覽只服務專案檔案）。

## 節點契約（與 `src/assets/models/jet.js` 相同分件介面）

- 根節點 `gy1`；子節點名稱固定：
  `fuselage`、`wingL/R`、`elevonL/R`、`aileronL/R`、`finL/R`、`rudderL/R`、`canardL/R`、
  `nozzle`、`canopy`、`gearN/L/R`、`doorNL/NR/ML/MR`、`detail`（共 23 個網格節點）。
- 每個分件的原點＝活動樞軸（飛機座標：x 右、y 上、z 後；機鼻 z≈−3.05、噴嘴 z=1.88..2.44）：
  - 升降副翼／副翼：x=±1.55／±2.57，y=−0.10，z=0.98（繞 X 軸）。
  - 方向舵：垂尾外傾 22° 的鉸鏈線上（繞展向軸）。
  - 噴嘴：原點 z=1.88（花瓣沿 +Z 展開 0.56 m，縮放沿徑向／軸向）。
  - 起落架：前輪 (0, −0.18, −1.20)、主輪 (±0.33, −0.22, 0.85)；艙門鉸鏈在機腹兩側。
- 座標：腳本內用遊戲座標，輸出時 `gb(x, y, z) = (x, −z, y)` 轉 Blender（Z 上、機鼻 +Y），glTF 匯出後即為 Y 上、機頭 −Z（與原程序化 GY-1 相同）。
- 外觀：金屬淺灰機體（clearcoat PBR）＋橘色翼尖／垂尾尖識別帶、深色不透明座艙罩、12 花瓣噴嘴、可收放起落架與艙門、
  翼下掛架＋飛彈、翼尖滑軌＋飛彈、空速管、IRST 光電球、天線與紅綠白航行燈。

## 細節貼圖（PBR）

腳本以 NumPy 程序化產生可平鋪的蒙皮細節（`--tex 512`，預設 512²；每張覆蓋 `TEX_TILE_M = 1.2 m`）：

- **Albedo**（逐材質家族著色：paint／orange／panel／metal／dark／nozzle／tire）：面板色差、縫隙與百葉髒污、
  鉚釘環、刮痕（塗裝刮痕露出底層金屬色）。
- **Normal Map**（共用，切線空間 OpenGL／glTF +Y）：面板縫與檢修蓋凹槽、百葉通風口與 5 道葉片、鉚釘凸點、
  細微刮痕、油罐效應低頻起伏與細顆粒。由高度場取梯度正規化產生。
- **ORM**（R＝AO、G＝roughness、B＝metallic；paint／metal／dark／nozzle／rubber 五組）：縫隙與鉚釘周圍加深遮蔽、
  粗糙度隨髒污與面板變化、刮痕提高金屬度。
- UV：所有分件以絕對遊戲座標做立方投影（除以 1.2 m），貼圖在 glTF 以 REPEAT 平鋪；匯出開啟 `export_tangents`。
- 節點：Principled BSDF 的 Base Color／Normal／Roughness／Metallic 分別接上貼圖，AO 經 `glTF Material Output`
  節點群組輸出 occlusionTexture。艙罩與航行燈維持無貼圖材質。

## 遊戲端整合

- `src/assets/models/jet-glb.js`：`loadJetGlb(scene)` 以 `SceneLoader.ImportMeshAsync` 載入 `src/assets/glb/gy1.glb`，
  把 glTF 載入器的 `__root__`（左右手轉換）歸零讓 `gy1` 座標系等於遊戲座標，回傳 `{ root, parts, meshes, tris, dispose }`。
  `setJetControls(jet, o)` 沿用 `jet.js` 的 `JET_CTRL` 公式，改成寫入四元數驅動舵面／噴嘴／起落架。
- `src/game/game.js` 只改玩家機建立：`buildPlayerModel()` 改為 `async` 並 `await loadJetGlb(scene)`；
  1024 圖集與 `buildCockpitInterior` 保留給 1P 座艙內裝，其餘（敵機、機場、地形、HUD、物理、檢視台）未動。
- 資產檢視台 `tools/asset-viewer.html` 仍使用原本的程序化 GY-1，不在本次替換範圍。

## 本機執行

```bash
blender --background --factory-startup --python tools/blender-jet/build_jet.py -- --out tools/blender-jet/out
# 不渲染（只出 GLB 與 stats）：
blender --background --factory-startup --python tools/blender-jet/build_jet.py -- --out tools/blender-jet/out --no-render
```
