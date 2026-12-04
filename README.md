# LaTeX web editor

A small split-view editor for a single LaTeX file, with source editing in
CodeMirror and a readable preview rendered in the browser with
KaTeX. A tiny local server reads and writes the `.tex` file and keeps
timestamped backups. No build step and no dependencies beyond Python 3's
standard library; the page loads CodeMirror and KaTeX from cdnjs.

The preview is **not** a LaTeX compiler. It understands a common subset of
LaTeX well enough to read a paper while editing it. Use `pdflatex` (see
`build_pdf.sh`) for the real output.

## Features

- The source sits above the preview in portrait windows or at widths up to 760 px,
  and to its left otherwise. Drag the divider to resize the panes. The browser
  remembers a separate split for each layout.
- Click a preview block to jump to its source,
  and the preview follows the cursor (toggle **Follow**).
- Section outline drop-down for quick navigation.
- Zoom the preview from 50% to 200% with **− / +** or Ctrl/⌘ + mouse wheel. With the preview focused, use Ctrl/⌘ + **=**, **−**, or **0**. Click the percentage to reset to 100%. The browser remembers your zoom level.
- Auto-save 1.5 s after typing stops (or ⌘S / Ctrl+S). Saves are atomic.
- Conflict detection: if the file changes on disk while you have unsaved edits,
  you choose between the disk version and yours. If you have no unsaved edits,
  the new disk version is loaded automatically.
- Timestamped backups in `backups/` at start-up and at most every 10 minutes while saving.
- Preview refreshes on demand (**Render** button or ⌘Enter / Ctrl+Enter), so long
  documents stay responsive.
- Automatic numbering of sections, equations, figures, tables and references;
  `\ref`, `\eqref` and `\cite` are resolved.
- Optional continuous line numbers and wider line spacing in the preview
  (similar to `lineno` and double spacing in review manuscripts).
- Word count (body text, excluding the bibliography and math).
- **Review mode**: compare the file with a baseline version, step through each
  change, keep it or restore the original text.
- Light and dark themes follow the system setting.

## Quick start

```bash
git clone https://github.com/SiuKam/latex-web-editor.git
cd latex-web-editor
python3 serve.py
```

Open <http://127.0.0.1:8765/>. This edits `example/manuscript.tex`.

To edit your own file:

```bash
python3 serve.py path/to/paper.tex
```

For a Simplified Chinese interface, run `python3 serve.py path/to/paper.tex --lang zh`
or set `LANG_UI=zh`. The default is English (`en`). The language setting affects
editor controls and messages. Manuscript rendering and English word counting stay the same.

Figures referenced with `\includegraphics{figs/plot}` are loaded relative to
the `.tex` file's folder. Because browsers cannot show PDF figures inline, the
preview looks for a file with the same name and a `.png` extension when no
extension is given. An explicit local `.pdf` reference also uses its sibling
PNG when available.

Stop the server with Ctrl+C.

For BibTeX manuscripts, the preview reads the compiled `.bbl` alongside the
`.tex` file (for example, `paper.bbl` for `paper.tex`). If your build writes it
elsewhere, pass `--bbl build/paper.bbl` to `serve.py` or `hub.py add`.
The preview numbers citations in compiled order, displays the references at
`\bibliography{...}`, and refreshes when the file is rebuilt. Manuscripts with
their own `\bibitem` entries use those entries.

## Multiple projects (hub)

Register each manuscript once, then start one background server for all of them.
These examples use PowerShell and accept paths relative to the current directory.

```powershell
python hub.py add tcc ./TCC/main.tex --title 'TCC manuscript' --extra-css '#paper.dbl .main-text{line-height:2}'
python hub.py add split ./SplitPaper/manuscript.tex --lang zh --title 'SplitPaper manuscript (CBM)' --image-dir ./SplitPaper/figures --body-marker '\bodyspacing'
python hub.py list
python hub.py start
python hub.py status
```

Open <http://127.0.0.1:8790/latexeditor/> for the index or use
`/latexeditor/tcc/` and `/latexeditor/split/` directly. Use
`python hub.py stop` to stop the background server. For a foreground session,
run `python hub.py serve`. Both launch commands accept `--port`, `--host`
and `--prefix`. Use `hub.py serve --lang zh` or `hub.py start --lang zh` for a Chinese
index. Each project uses the language supplied to `hub.py add`. Both default to English.
To mount the hub on Tailscale Serve, run

```sh
tailscale serve --https=443 --set-path /latexeditor http://127.0.0.1:8790
```

The hub accepts both the full mount path and requests with the prefix stripped.
The proxy must preserve the browser's Host for same-origin saves.
Choose project names distinct from the first prefix segment so the two URL forms are unambiguous.

The registry defaults to `%USERPROFILE%\.latex-web-editor\projects.json`
(`~/.latex-web-editor/projects.json` on POSIX). Override it with `--registry FILE`
or `LATEX_EDITOR_REGISTRY`. The PID file and log live in the default directory.
`add` sets or replaces an entry. `python hub.py remove split` unregisters it
and leaves its files on disk. Registry changes take effect on the next request.

Each JSON key is a project name matching `[a-z0-9-]+`. Each value is an object
with the following fields. File and directory paths in JSON are absolute.

| Field | Meaning |
|---|---|
| `tex` | Required manuscript file. Each project has its own save target. |
| `bbl` | Optional path to the compiled BibTeX bibliography. |
| `title` | Browser tab, toolbar and index label. The editor otherwise displays the filename. |
| `lang` | Project editor language (`en` or `zh`, default `en`). |
| `image_dir` | Additional static file directory searched after the manuscript folder. |
| `backup_dir` | Hub backups default to `<tex folder>/.work/backups`. |
| `review_baseline`, `review_state` | Baseline TeX and kept-change JSON. State defaults to `<baseline stem>.review_state.json` beside the baseline. |
| `body_start_markers` | List of standalone source lines such as `["\\bodyspacing"]`. Following paragraphs receive body spacing up to the bibliography. Without markers, body spacing begins at the first sectioning command. Abstracts and keywords retain their own wide-spacing behavior. |
| `extra_css` | Literal CSS appended to this editor page. Default wide-spacing line height is 1.725. |
| `allowed_hosts` | Optional list of Host values (including port when applicable) accepted for POST requests. Origin must still match Host. |

## Configuration

Command-line options override environment variables.

| Option | Environment variable | Default | Meaning |
|---|---|---|---|
| `TEX` (positional) | `TEX_FILE` | `example/manuscript.tex` | The file to edit. |
| `--lang` | `LANG_UI` | `en` | Editor language, English (`en`) or Simplified Chinese (`zh`). |
| `--port` | `PORT` | `8765` | Port. The server always listens on `127.0.0.1` only. |
| `--backups` | `BACKUP_DIR` | `<tex folder>/backups` | Where backups go. |
| `--baseline` | `REVIEW_BASELINE` | none | Baseline file for review mode. |
| `--bbl` | `BBL_FILE` | `<tex folder>/<tex stem>.bbl` | Compiled bibliography for the preview. |
| `--state` | `REVIEW_STATE` | `<baseline>.review_state.json` next to the baseline | Records which changes you kept. |

Example:

```bash
PORT=9000 python3 serve.py ~/papers/draft/main.tex --baseline ~/papers/draft/main_v1.tex
```

## Review mode

Review mode shows what changed since a baseline (for example, the version you
sent to a co-author, before their edits came back).

1. Save the old version as a separate file and start the server with
   `--baseline old.tex`. Try it with the example:

   ```bash
   python3 serve.py --baseline example/baseline.tex
   ```

2. Click **Review changes**. Insertions are highlighted in green, deletions in
   red with strike-through, both in the source and in the preview.
3. Use **Prev** / **Next** (Alt+Shift+↑ / ↓) to step through the changes.
   - **Keep** marks the change as reviewed. The list is stored in the state
     JSON file and survives restarts. It resets if the baseline file changes.
   - **Restore original** replaces the change with the baseline text and saves.
4. Untick **Show deletions in preview** to read the new text without the
   struck-out parts.

Changes are matched block by block (paragraphs, equations, tables, sections)
and then word by word inside a block, so moved or heavily rewritten paragraphs
show up as one deletion plus one insertion.

## Supported LaTeX subset

Everything between `\begin{document}` and `\end{document}` is previewed;
the preamble is ignored. Comments (`%`) are stripped.

- **Structure**: `\section`, `\subsection`, `\subsubsection`, `\paragraph`
  (starred forms unnumbered), `\appendix` (A, B, … numbering),
  `\counterwithin{figure|table}{section}`, `\label`.
- **Front matter**: `\title`, `\author[...]`, `\affiliation` / `\address`
  (elsarticle key-value form included), `\corref`, `\cortext`, `\ead`,
  `\fntext`, and the `abstract`, `keyword` (`\sep`) and `highlights` environments.
- **Text**: `\textbf`, `\emph`, `\textit`, `\underline`, `\texttt`, `\textrm`,
  `\textsubscript`, `\textsuperscript`, `\text`, `\mbox`, `\footnote`, `\url`,
  `\href`, `~`, `--`, `---`, TeX quotes, common escapes (`\%`, `\&`, `\_`, …),
  `\ldots`, `\LaTeX`, `\TeX`, `\textdegree`; spacing and font-size commands are ignored.
- **Math** (KaTeX): `$…$`, `$$…$$`, `\(…\)`, `\[…\]`, and the `equation`,
  `align`, `gather` environments (starred forms unnumbered).
- **Floats**: `figure` with `\includegraphics[width=0.5\linewidth]{…}` and
  `\caption`; `table` with `tabular` / `tabular*`, `booktabs` rules,
  `\hline`, `\cmidrule`, `\multicolumn`, `\multirow`, and `\tablenote`.
- **Lists**: `itemize`, `enumerate`.
- **References**: `\ref`, `\eqref`, `\autoref`, `\cite`, `\citet`, `\citep`
  with `thebibliography` / `\bibitem` (numbered in order of appearance in the list).
  BibTeX `.bib` files are not read.

Unknown commands are shown in red so you can spot them.

## Building a PDF

`build_pdf.sh` runs `pdflatex` three times in a separate build folder and leaves
the source folder untouched (sub-folders such as `figs/` are symlinked in):

```bash
bash build_pdf.sh path/to/paper.tex            # output in path/to/build/
bash build_pdf.sh path/to/paper.tex /tmp/out   # custom build folder
```

It needs a TeX distribution with `pdflatex` on `PATH`.

## Files

```
editor.html            the editor page (HTML + CSS + JavaScript, one file)
ui_strings.json        English and Simplified Chinese interface strings
serve.py               local server (Python 3 standard library)
hub.py                 multi-project registry and server controls
build_pdf.sh           optional pdflatex helper
example/manuscript.tex demo document
example/baseline.tex   older version of the demo, for review mode
```

## Security notes

- Both modes bind to `127.0.0.1` by default and refuse cross-origin saves.
- Anyone with access to the server can read files in the manuscript folders
  and configured image directories, and edit registered manuscripts. Choose
  these directories and proxy access permissions accordingly.

## License

MIT, see [LICENSE](LICENSE).
