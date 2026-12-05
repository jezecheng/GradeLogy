# GradeLogy exam-processing helpers

This tracked toolkit exposes the paper-agnostic mechanical helpers used during the Gemini 3.8 Flash exam-packaging work. It contains no source PDFs, generated answers, crops, session IDs, credentials, paper-specific crop boxes, or provider price defaults.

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
