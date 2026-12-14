from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "scripts/cleanup_stale_gradelogy_images.sh").read_text(encoding="utf-8")
DOCKERIGNORE = (ROOT / ".dockerignore").read_text(encoding="utf-8")


def test_cleanup_defaults_to_dry_run_and_protects_container_referenced_images():
    assert "APPLY=0" in SCRIPT
    assert "if [[ \"$APPLY\" -ne 1 ]]" in SCRIPT
    assert "docker container ls --all --quiet" in SCRIPT
    assert "CONTAINER_IDS[\"$image_id\"]" in SCRIPT
    assert "KEEP (referenced by a container)" in SCRIPT
    assert "docker image rm \"$image_id\"" in SCRIPT


def test_cleanup_never_removes_containers_or_volumes_and_global_prunes_are_opt_in():
    assert "docker container rm" not in SCRIPT
    assert "docker volume prune" not in SCRIPT
    assert "docker system prune" not in SCRIPT
    assert "--prune-build-cache" in SCRIPT
    assert "--prune-old-unused-images" in SCRIPT
    assert "docker builder prune --force --filter 'until=168h'" in SCRIPT
    assert "docker image prune --all --force --filter 'until=168h'" in SCRIPT


def test_large_local_artifact_and_question_folders_are_excluded_from_image_context():
    assert "Papers/" in DOCKERIGNORE.splitlines()
    assert "outputs/" in DOCKERIGNORE.splitlines()
    assert "data-branch/" in DOCKERIGNORE.splitlines()
