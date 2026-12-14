"""Phase 10F application registration and versioned package-cache wiring."""

from flask import Flask
from pathlib import Path
import pytest

import app as application
from utilities.student_latex_compile_contracts import DEFAULT_TEXLIVE_VERSION


def test_application_registers_owner_scoped_compile_and_local_file_routes():
    paths = {rule.rule for rule in application.app.url_map.iter_rules()}
    assert "/student/tex-workbench/projects/<project_id>/compile" in paths
    assert "/student/tex-workbench/jobs/<job_id>" in paths
    assert "/student/tex-workbench/jobs/<job_id>/pdf" in paths
    assert "/student/tex-workbench/projects/<project_id>/local-files" in paths
    assert "/student/tex-workbench/projects/<project_id>/local-files/<file_name>" in paths


def test_package_index_provider_defaults_to_pinned_base_and_reads_operator_index(tmp_path):
    flask_app = Flask(__name__)
    flask_app.config.update(
        DATA_DIR=str(tmp_path),
        GRADELOGY_SETTINGS={"DATA_DIR": str(tmp_path)},
    )
    with flask_app.app_context():
        empty = application._student_latex_package_index(DEFAULT_TEXLIVE_VERSION)
        assert empty == {
            "schema_version": 1,
            "texlive_version": DEFAULT_TEXLIVE_VERSION,
            "packages": {},
        }
        with pytest.raises(ValueError, match="supports TeX Live"):
            application._student_latex_package_index("2025")

        index_dir = tmp_path / "latex_package_indexes"
        index_dir.mkdir()
        index = {"schema_version": 1, "texlive_version": "2026", "packages": {}}
        (index_dir / "2026.json").write_text('{"schema_version":1,"texlive_version":"2026","packages":{}}')
        assert application._student_latex_package_index("2026") == index


def test_package_resolver_builds_an_empty_readonly_layer_for_the_pinned_worker(tmp_path):
    flask_app = Flask(__name__)
    flask_app.config.update(
        DATA_DIR=str(tmp_path),
        GRADELOGY_SETTINGS={"DATA_DIR": str(tmp_path)},
    )
    index = {"schema_version": 1, "texlive_version": "2026", "packages": {}}
    with flask_app.app_context():
        lock = application._student_latex_resolve_package_layer(
            index,
            engine="xelatex",
            texlive_version="2026",
            package_profile="base",
            packages=[],
            local_files=[],
        )
    layer = tmp_path / "latex_package_cache" / "2026" / lock["layer_id"]
    assert layer.is_dir()
    assert (layer / "ls-R").is_file()
    assert not (layer.stat().st_mode & 0o222)


def test_compose_worker_is_offline_nonroot_and_has_only_queue_and_cache_mounts():
    for compose_name in ("docker-compose.yml", "docker-compose.branch.yml"):
        compose = (Path(application.BASE_DIR) / compose_name).read_text(encoding="utf-8")
        worker = compose.split("  latex-worker:\n", 1)[1]
        assert "network_mode: none" in worker
        assert "user: \"1000:1000\"" in worker
        assert "read_only: true" in worker
        assert "cap_drop: [ALL]" in worker
        assert "cap_add: [SETUID, SETGID]" in worker
        assert "no-new-privileges:true" in worker
        assert "CAP_DAC_OVERRIDE" not in worker
        assert "LATEX_COMPILE_UID" in worker
        assert "latex_compile_queue:/data/latex_compile_queue:rw" in worker
        assert "latex_package_cache:/data/latex_package_cache:ro" in worker

    dockerfile = (Path(application.BASE_DIR) / "deploy/latex-worker.Dockerfile").read_text(encoding="utf-8")
    assert "danteev/texlive:2026-E" in dockerfile
    assert "apt-get" not in dockerfile
    assert "Python 3 and poppler-utils" in dockerfile
    assert 'ENTRYPOINT ["python3", "-m", "services.latex_worker.runtime"]' in dockerfile
    host_policy = (Path(application.BASE_DIR) / "deploy/latex-worker-host-security.md").read_text(encoding="utf-8")
    assert "fails closed" in host_policy
    assert "seccomp=unconfined" in host_policy
    assert "Landlock" in host_policy
