# Underkeep 建置入口

網站原始碼在上一層儲存庫，輸出是同層的 `../dist/`。GitHub Pages 在儲存庫根目錄執行 `npm ci` 和 `python3 -B -X utf8 UnderkeepGameArchiveBuilder/builder/archive.py --minify`，只上傳 `dist/`。本機的 `preview.bat` 使用 Node.js 記憶體預覽。

- 共用核心、`builder/archive.py` 與兩個 CMD 啟動檔由 `ArchiveBuilderCore/tools/sync.py` 同步。站點特例放在 [builder/game](builder/game/__init__.py)。
- 本機和 Pages 都由 `BuildPlan` 以 `--archive` 讀取 [Node.js 渲染器](builder/tools/build.mjs) 的輸出，驗證後再發布。壓縮版將專案鎖定的 esbuild 傳給 [Core 編譯器](builder/core/execution/esbuild.cjs)。修改工具或編譯選項時，一併核對 `sources()` 的建置簽章和 `compile()` 的逐檔快取鍵。
- `reusable_changes()` 限定可增量處理的來源。新增跨檔依賴時檢查渲染器的 `unchanged()`，尤其是語系選單、合併腳本及帶版本的資源網址。不確定時沿用完整渲染，再用獨立輸出比對原本的 Node.js 建置。
- 在本目錄執行 `.\建置網站.cmd` 和 `.\建置網站.cmd --test-only`。涉及網址或瀏覽器行為時加入 `--browser`。比較普通版和壓縮版時分別指定獨立的外部 `--output`，維持正式前綴 `/UnderkeepGameArchive/`。

本站擷取、轉換與維護工具放在 `builder/tools/`，單元、整合與瀏覽器測試放在 `builder/tests/`。
