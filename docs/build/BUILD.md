# Build the user manuals / 构建用户手册

On Windows, run `docs\build\build_manual.bat` to create three PDFs and
keep the merged Markdown files in the directory above the repository.
Use `--merge-only` to generate only the merged Markdown.

在 Windows 上运行 `docs\build\build_manual.bat`，在仓库上一级生成三份 PDF，
并保留合并后的 Markdown。只需合并文档时，加 `--merge-only`。

The three Markdown editions share the adjacent `figures/` directory. Keep it with the files. PDF builds use these PNGs directly. Prepare figures once, up to 1120 px on the long edge and 128 colors.

分发合并版 Markdown 时请附带同级的 `figures/` 目录。插图入库时统一保存为长边不超过 1120 像素、最多 128 色的索引 PNG。编译 PDF 直接使用这些文件。

To build only PDFs, as the release workflow does, run this from the repository root.
仅构建 PDF 时，在仓库根目录运行与发布流程相同的命令。

```sh
python -m pip install "PyMuPDF>=1.24.3,<2"
python docs/build/build_manual.py --pdf-dir release
```

The English manual uses `_en`. Both Chinese editions come from `docs/zh/`. Mark controls with `<span title="保存">**Save**</span>`. The `_zh` PDF adds transparent comments to matching English labels. Hover or open the comment in a compatible viewer. The `_zh-cn` edition prints the Chinese label. Keep filenames, commands and field names in backticks.

英文版使用 `_en`。两种中文版本共用 `docs/zh/`。控件名写作 `<span title="保存">**Save**</span>`。`_zh` 在英文控件名上添加中文批注。阅读器可能需要点击或打开批注列表，跨行标签可能匹配不到。`_zh-cn` 直接显示中文名。文件名、命令和字段名使用行内代码。

Git archives omit the chapter sources, figures and build tools through `.gitattributes`. Use a full checkout to build the manuals. The release workflow checks out the repository before publishing the three PDFs.

源码归档按 `.gitattributes` 排除手册分章、插图及构建工具。自行构建手册请克隆仓库。发布流程检出完整仓库，单独提供三份 PDF。

The filenames use the cover date and language, for example
`AnnotationReviewer_UserDocumentation_20261124_en.pdf` and
`AnnotationReviewer_UserDocumentation_20261124_zh.md`.
Same-name Markdown and PDF files are replaced after the new files are written.
PDF intermediates are created under the PDF output directory and cleaned up after the build.
Use `--md-dir` to keep all three merged Markdown files there or in a different directory.
Use `--docs` and `--output` to merge a single language.

文件名包含封面日期和语言代码。新文件写完后替换同名 Markdown 和 PDF。
PDF 中间文件暂存在 PDF 输出目录下，构建结束后清理。
可以用 `--md-dir` 指定合并稿的保留目录，也可以用 `--docs` 和 `--output` 单独合并一种语言。

PDF builds require Python 3.10+, Pandoc, PowerShell, and XeLaTeX or Tectonic.
On Windows, the builder can use a [portable Tectonic](https://github.com/tectonic-typesetting/tectonic/releases)
extracted as `docs/build/.tools/tectonic.exe` when no TeX compiler is on PATH.
Use `--engine` to select a compiler by path. On Linux, install the TeX Live Chinese,
LaTeX extra, and recommended font packages. The templates load TeX Gyre Termes and
Heros, Noto Serif SC and Sans SC, JetBrains Mono, and DejaVu Sans from `fonts/`.
Use the same compiler and Pandoc versions to compare pagination across machines.

PDF 构建依赖 Python 3.10+、Pandoc、PowerShell 和 XeLaTeX 或 Tectonic。
Windows 的 PATH 中找不到 TeX 编译器时，可以把
[便携版 Tectonic](https://github.com/tectonic-typesetting/tectonic/releases) 解压为
`docs/build/.tools/tectonic.exe`。也可用 `--engine` 指定编译器路径。
Linux 还需安装 TeX Live 中文、LaTeX extra 和推荐字体包。
本地和云端模板都从 `fonts/` 加载同一套字体。对比分页时也应使用相同版本的编译器和 Pandoc。

Edit the numbered Markdown chapters in `docs/en` and `docs/zh`.
正文请编辑 `docs/en` 和 `docs/zh` 中的编号分章。

## Parts, chapters and appendices / 分篇、分章与附录

Use the same section numbers in both languages. Each file has its own level-one chapter heading. Use consecutive filenames from `00_` for the introduction and chapters, followed by `A_` and `B_` for the appendices. In the introduction, place a bold part title on its own line, then a blank line and a bulleted list of chapter links. The first link starts the part. Keep examples in the corresponding section as `> **Example · title**`. Keep shared figures in `docs/figures/`. Start filenames and captions with the chapter and figure number, e.g. `Fig_8-1_selection.png` and `*Fig 8-1 Select an area.*`. Italicize the entire caption. Use the same sequence in both languages.

中英文分章使用相同的节号。每个文件的章名为一级标题。引言及正文章节从 `00_` 连续编号，附录使用 `A_` 和 `B_`。引言目录中的篇名单独一行加粗，空一行后列出本篇的章节链接。首个链接决定分篇起点。示例以 `> **示例｜标题**` 放在相应操作之后。中英文共用的截图存放于 `docs/figures/`，文件名与图注均以章号和章内顺序号开头，如 `Fig_8-1_selection.png` 和 `*Fig 8-1 选择区域。*`。整条图注使用斜体。两种语言编号一致，图注说明操作及可观察到的变化。

The merged book places chapters one level under their parts. Pandoc maps these levels to `\part` and `\chapter`. The PDF shows the part name above its first chapter and in the bookmarks.

合并时，篇为一级标题，章为二级标题，节依次下移一级。PDF 在各篇第一章上方、目录和书签中显示篇名。修改目录后运行 `python -m pytest tests/test_manual_merge.py tests/test_manual_builder_links.py`，再编译两种语言的 PDF。
