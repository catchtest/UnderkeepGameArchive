# Underkeep遊戲圖鑑

《Underkeep》的多語攻略與圖鑑，收錄互動地圖、任務流程與遊戲資料。包含 Čeština、Deutsch、English、Español、Français、日本語 (非公式)、Polski、Русский、繁體中文 (非官方) 與简体中文 (非官方)。

[Underkeep遊戲圖鑑](https://catchtest.github.io/UnderkeepGameArchive/)

遊戲資料版本為 [1.0.8](https://store.steampowered.com/news/app/2411200/view/777597495540711765)。除遊戲內建的七種語言外，繁中與日文採用 1.08 版民間翻譯，簡中採用《Underkeep 正式版汉化补丁》v1.8。

## 網站內容

- **互動地圖**　按地區查找出入口、敵人、事件、戰利品和商店，也可用圖層篩選標記。點選謎題的虛線框內可查看目標與解法。
- **主線、支線與結局攻略**　以流程圖整理主要任務、支線選擇及四種結局的觸發條件。任務圖鑑另列出接取條件、完成步驟和獎勵。
- **角色與敵人圖鑑**　查閱種族加成、職業技能、特性與狀態效果，以及敵人的攻擊方式、出沒地點和掉落物。
- **裝備、合成與商店**　按類別搜尋物品，查看裝備條件、道具取得地點、合成材料與商店庫存。

## 本機預覽

在 Windows 雙擊 [preview.bat](https://github.com/catchtest/UnderkeepGameArchive/blob/main/preview.bat)，預覽就緒後會自動開啟瀏覽器。也可以在專案目錄執行下列指令，再開啟 [127.0.0.1:8004](http://127.0.0.1:8004/)。預覽需要 Node.js 22 以上版本。

```sh
node tools/build.mjs --serve
```

按 `Ctrl+C` 結束預覽。從根網址進入時，網站會優先使用先前在頁尾選擇的語系，其次依瀏覽器的語言順序選用支援的版本，找不到時顯示英文。也可以直接前往 `/zh-TW/`、`/ja/` 或 `/zh-CN/` 開啟指定語系。

自動判斷中文版本時，台灣、香港、澳門使用繁體中文，中國大陸、馬來西亞、新加坡使用簡體中文。若瀏覽器偏好的語言已有對應版本，例如 `en-MY` 對應英文，就直接使用該語言。

## 建置與語系

發佈用的靜態檔案輸出至 `dist/`。執行 `node tools/build.mjs` 可產生一般版本。若要產生與 GitHub Pages 相同的壓縮版本，先執行 `npm ci`，再執行 `node tools/build.mjs --minify`。

繁中、簡中與日文各使用一個標題字型。若標題、圖鑑名稱或地圖地名的用字變動，建置會提示重建字型。安裝 `tools/font-requirements.txt` 中的 Python 套件，將 Google Fonts 的 Noto Serif TC、SC、JP 原始可變字型 TTF 放在同一個目錄，再執行 `python tools/prepare_fonts.py --cjk-only <TTF目錄>`。

## 民間翻譯來源

- **繁體中文**　[bbfox0703](https://steamcommunity.com/id/comidiot/recommended/2411200) 的非官方繁體中文翻譯。
- **日本語**　[bbfox0703](https://steamcommunity.com/id/comidiot/recommended/2411200) 的非官方日文翻譯。
- **簡體中文**　[星鸣s](https://www.bilibili.com/video/BV1tS4n6CET2/) 的非官方簡體中文翻譯。

遊戲資料、美術與文字的著作權屬原權利人。
