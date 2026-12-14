# Student LaTeX Workbench deployment

The production and branch Compose files start a separate `latex-worker` service.
It runs as UID 1000, with no network, a read-only root filesystem, bounded CPU,
memory, process count, temporary storage, and only two shared mounts:

- `latex_compile_queue/` for immutable source bundles and bounded worker results;
- `latex_package_cache/` mounted read-only to the worker.

The currently pinned worker image is TeX Live 2026. The web application rejects
other TeX Live versions until a matching versioned worker image is deployed.
The compiler disables shell escape and the worker applies file, time, memory,
PDF-size, and page-count limits.

## Enabling additional CTAN packages

Package names are resolved dynamically from an operator-pinned, versioned JSON
catalog; they are not compiled from a static application allowlist. New packages
must be synchronized from a controlled HTTPS mirror before students can request
them. The sync command verifies the catalog SHA256, package archive sizes and
hashes, dependency closure, and archive paths. The compile worker itself never
contacts CTAN and never runs `tlmgr`.

Catalogs may declare named profiles, for example
`{"profiles":{"base":{"packages":[]},"school":{"packages":["babel"]}}}`.
The selected profile roots are resolved together with packages typed by the
student; an unknown profile is rejected. Legacy catalogs without `profiles`
expose only the empty `base` profile.

Example (run from the repository root with the actual approved mirror and the
catalog SHA256 supplied by the administrator):

```sh
.venv/bin/python scripts/sync_latex_package_cache.py \
  --mirror https://ctan-mirror.example.edu/ \
  --texlive-version 2026 \
  --index-sha256 <pinned-catalog-sha256> \
  --data-dir ./data \
  --engine xelatex \
  --package microtype \
  --package babel
```

The catalog is written under `data/latex_package_indexes/`; verified archives
are stored under `data/latex_package_cache/archives/`. On first compile of a
resolved package set, the application builds a content-addressed, read-only
package layer. Project-local `.sty`/`.cls` files stay in the owner-private
compile bundle and do not mutate shared package layers.
Use `--package-profile <id>` when synchronizing a named catalog profile so its
profile-root packages and the student-selected package set share a populated
archive cache.

Run `docker compose up -d --build` after deploying the worker changes. The
worker waits for the application health check, shares only the queue and package
cache directories, and is not attached to the application network.

## Recovering host disk space

After an interrupted first-time worker build, inspect `docker system df` and
run `bash scripts/cleanup_stale_gradelogy_images.sh` on the host for a dry run.
Use `--apply` to remove only unused branch images not referenced by any
container. The optional `--prune-build-cache` and
`--prune-old-unused-images` flags affect the shared Docker cache/images for all
projects on the host; enable them only when that broader cleanup is intended.
The script never removes containers, volumes, or `/data` contents.
