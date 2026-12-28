# Underkeep 建置入口

網站原始碼在上一層儲存庫，輸出是同層的 `../dist/`。GitHub Pages 在儲存庫根目錄執行 `node UnderkeepGameArchiveBuilder/builder/tools/build.mjs --minify`，只上傳 `dist/`。本機的 `preview.bat` 使用 Node.js 記憶體預覽。這兩條路徑都可獨立運作。

- 共用核心、`builder/archive.py` 與兩個 CMD 啟動檔由 `ArchiveBuilderCore/tools/sync.py` 同步。站點特例放在 [builder/game](builder/game/__init__.py)。
- 兩種入口共用 [Node.js 渲染器](builder/tools/build.mjs)。共用入口用 `--archive` 讀取渲染結果，由 `BuildPlan` 驗證後再發布。增加資料或工具相依項目時，一併更新 `sources()` 的快取簽章。
- `reusable_changes()` 限定可增量處理的來源。新增跨檔依賴時檢查渲染器的 `unchanged()`，尤其是語系選單、合併腳本及帶版本的資源網址。不確定時沿用完整渲染，再用獨立輸出比對原本的 Node.js 建置。
- 在本目錄執行 `.\建置網站.cmd` 和 `.\建置網站.cmd --test-only`。涉及網址或瀏覽器行為時加入 `--browser`。比較普通版和壓縮版時分別指定獨立的外部 `--output`，維持正式前綴 `/UnderkeepGameArchive/`。

本站擷取、轉換與維護工具放在 `builder/tools/`，單元、整合與瀏覽器測試放在 `builder/tests/`。
