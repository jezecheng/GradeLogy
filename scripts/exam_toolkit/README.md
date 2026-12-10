# GradeLogy exam-processing helpers

This toolkit exposes paper-agnostic mechanical helpers for offline exam packaging. It contains no source PDFs, generated answers, crops, session IDs, credentials, paper-specific crop boxes, or provider price defaults.

## Requirements

- Run from a GradeLogy checkout with its normal Python dependencies installed (`pypdfium2`, Pillow, NumPy, Flask/application dependencies).
- For reference drawings with Chinese labels, install a CJK font and either use a supported system font path or set `GRADELOGY_CJK_FONT` to its local path.
- The batch wrapper `scripts/build_exam_batch.py` and all GradeLogy validators are existing tracked project tools and are reused as-is.

## Typical single-paper workflow

1. Use the current exam-processing prompt in `docs/prompts/` and the user's current upload. Confirm the model actually receives PDF/images before visual reasoning. The toolkit itself does not identify questions or choose crop regions.
2. Create a new task directory such as `outputs/exam-packages/<private-task>` (the packager expects paths under the project root). Keep PDFs, model outputs, token records, and generated ZIPs there; never put them in this source directory or stage them for Git.
3. Preserve and inspect the original PDF, render pages, and inventory embedded image objects:

   ```bash
   .venv/bin/python scripts/exam_toolkit/process_physics.py \
     outputs/exam-packages/<private-task> \
     --ingest /path/to/current-upload.pdf
   ```

   The output contains `processing/exam.pdf`, `source-info.json`, rendered pages, native text, and extracted embedded images. Extracted images are an inventory only; they are not asserted to be complete question figures.

4. After the online model has inspected the current upload and produced `processing/paper-data.json`, add current-paper-only crop/drawing configuration. Read every generated crop and drawing before packaging.
5. Build and validate one single-paper ZIP:

   ```bash
   .venv/bin/python scripts/exam_toolkit/process_physics.py \
     outputs/exam-packages/<private-task> [--session <completed-OpenCode-session-id>]
   ```

   `--session` is an optional OpenCode-only completed-session counter collector. It does not accept or infer Trae session IDs. If no supported usage data or task-local `pricing-snapshot.json` is supplied, usage/fees remain absent or unknown; no Gemini or other provider rate is silently applied. Record Trae/Volcano usage separately only if that platform exposes it.

6. Assemble already-built single-paper ZIPs with the existing batch command, which preserves each inner ZIP's bytes:

   ```bash
   .venv/bin/python scripts/build_exam_batch.py \
     --output outputs/exam-packages/<private-task>/collection.zip \
     --title "<batch title>" one-paper.zip another-paper.zip
   ```

## Safety and portability notes

- This toolkit performs PDF inspection/rasterization, task-data assembly, reference-image rendering, package validation, and ZIP building. It is not an OCR/answer-generation model and must not replace visual inspection.
- All crop coordinates and keys must be newly determined from the current paper. No historical crop preset is bundled.
- Do not commit files beneath task-output directories merely to share the tools. Commit only this source directory and the existing tracked generic batch builder.
- The optional usage collector calls the local `opencode` CLI; a Trae/Volcano session is not an OpenCode session. Never copy API tokens into command lines, task files, logs, or Git.
- `draw_answer(kind="circuit")` is a fixed circuit template. Use normalized overlays for diagrams with a different topology; inspect the resulting PNG before packaging.

## DOCX workflow

- `--ingest source.docx` preserves `processing/originals/exam.docx`, inventories ordered paragraphs/tables and image/OLE relationships in `docx-info.json`, and writes `docx-text.txt` with explicit formula/object placeholders. These placeholders are not complete question text.
- Existing Microsoft Word on macOS is the default conversion backend. It opens only a uniquely named task copy read-only, exports PDF, closes that copy and does not quit Word or change preferences. `--docx-converter soffice --soffice /path/to/soffice` selects an explicitly configured alternative. Do not bypass Office or macOS Automation dialogs.
- DOCX ingestion writes one derived `exam.pdf` and PDF native text/object information, but does **not** eagerly rasterize all pages or extract hundreds of formula previews. `source-info.json.sha256` describes the derived PDF; `original_source` describes the unchanged DOCX.
- PDF text extracted from legacy MathType formulas can contain incorrect character mappings even when the displayed PDF is correct. Inspect the actual PDF/page images for formulas; never solve from garbled text or empty placeholders.
- Render only required pages using the existing page renderer:

  ```bash
  .venv/bin/python scripts/exam_toolkit/process_physics.py outputs/exam-packages/<paper> \
    --render-page 1 --render-page 2
  ```

- Figure entries still require `id`, `filename`, `keys` and normalized top-left `bbox=[x,y,width,height]`. Use either `page` for a PDF page crop, or `asset="docx/media/imageN.png"` for a native raster crop. For native assets, bbox is relative to that **asset**, not the PDF page. A full complete question-figure asset may use `[0,0,1,1]`; a full scanned page may not be used to bypass question-region cropping.
- Account for Word `srcRect` display crops, outside captions, labels and grouped shapes. When native media is not complete, use the derived PDF for positioning and a real region crop. Read every actual output before approving the figure and its target keys.
- `answer_drawings` reuse the existing renderer. Its supported primitives are line, arrow, ellipse, cross and text, with `points` normalized to the final crop/canvas. Do not invent unsupported `arc` primitives or use a fixed circuit template for a different topology.
- Set `package_filename` to a ZIP basename such as `宝山数学一模.zip` for the named task. The single package includes the unchanged original DOCX, the separately hashed derived PDF, question JSON, required figures/drawings and source/crop provenance. Existing system-bank validators and schema are unchanged.
- Online paper agents may modify only their task JSON, crop/drawing configuration, generated images and reports. They must not modify this toolkit, write auxiliary scripts, use local code to solve a paper, or import the database.
- Keep paper contexts separate; do not attach all `docx/media` files or every MathType preview. Use a small number of relevant pages/question blocks and keep each context below the image request limit.
- No additional dependency is required when Word, Pillow and PDFium are available. If later installation is necessary, prefer task-scoped mainland-China mirrors rather than overwriting unrelated global pip/Homebrew settings.
