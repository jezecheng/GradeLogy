"""Seed ownership, name-based idempotence and non-blocking failure contracts."""
from pathlib import Path
from unittest import mock

import pytest

import app as a
from utilities import kg_seed


@pytest.fixture
def enabled_seed(monkeypatch):
    """Exercise the opt-in importer without changing the production default."""
    monkeypatch.setattr(kg_seed, "_AUTO_SEED_ENABLED", True)


def test_automatic_seeding_is_disabled_by_default_and_initialization_does_not_import(isolated_app):
    assert kg_seed._AUTO_SEED_ENABLED is False
    with mock.patch.object(kg_seed, "_find_owner") as owner, \
            mock.patch.object(kg_seed, "_convert_temp_zips") as convert, \
            mock.patch.object(kg_seed.kg_transfer, "import_graph") as importer:
        for _ in range(2):
            a.initialize_app(isolated_app, start_workers=False)
        with isolated_app.app_context():
            db = a.get_db()
            result = kg_seed.seed_cn_taxonomy_graphs(db, isolated_app.config["STORAGE_DIR"])
            assert db.execute("SELECT COUNT(*) FROM knowledge_graphs").fetchone()[0] == 0
    assert result["skipped"] is True
    assert result["imported"] == 0 and result["owner_id"] is None
    assert result["errors"] == []
    assert "_AUTO_SEED_ENABLED=False" in result["reason"]
    owner.assert_not_called()
    convert.assert_not_called()
    importer.assert_not_called()


def test_seed_prefers_active_admin_then_active_teacher(isolated_app):
    with isolated_app.app_context():
        db = a.get_db()
        assert kg_seed._find_owner(db) == 1
        db.execute("UPDATE users SET active=0 WHERE id=1")
        db.execute("INSERT INTO users(id,username,password_hash,display_name,role,active) "
                   "VALUES(2,'teacher','x','合成老师','teacher',1)")
        assert kg_seed._find_owner(db) == 2
        db.execute("UPDATE users SET active=0 WHERE id=2")
        assert kg_seed._find_owner(db) is None


def test_one_seed_named_graph_skips_all_packages(isolated_app, enabled_seed):
    with isolated_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO knowledge_graphs(subject,name,created_by) VALUES('数学','数学-CN-Math-Taxonomy',1)")
        with mock.patch.object(kg_seed, "_convert_temp_zips") as convert:
            result = kg_seed.seed_cn_taxonomy_graphs(db, isolated_app.config["STORAGE_DIR"])
        assert result["skipped"] is True
        assert result["imported"] == 0
        assert "已存在" in result["reason"]
        convert.assert_not_called()


def test_seed_without_owner_defers_without_conversion(isolated_app, enabled_seed):
    with isolated_app.app_context():
        db = a.get_db()
        db.execute("UPDATE users SET active=0")
        with mock.patch.object(kg_seed, "_convert_temp_zips") as convert:
            result = kg_seed.seed_cn_taxonomy_graphs(db, isolated_app.config["STORAGE_DIR"])
        assert result["skipped"] is True
        assert result["owner_id"] is None
        assert "未找到" in result["reason"]
        convert.assert_not_called()


def test_seed_missing_snapshot_does_not_raise(isolated_app, tmp_path, enabled_seed):
    with isolated_app.app_context(), mock.patch.object(kg_seed, "_TOPICS_PATH", str(tmp_path / "missing.json")):
        result = kg_seed.seed_cn_taxonomy_graphs(a.get_db(), isolated_app.config["STORAGE_DIR"])
    assert result["skipped"] is True
    assert result["errors"]


def test_seed_imports_all_packages_and_cleans_temporary_zip_directory(isolated_app, tmp_path, enabled_seed):
    packages = tmp_path / "seed-packages"
    packages.mkdir()
    paths = [str(packages / "数学-CN-Math-Taxonomy.zip"), str(packages / "物理-CN-Math-Taxonomy.zip")]
    for path in paths:
        Path(path).touch()
    with isolated_app.app_context(), mock.patch.object(kg_seed, "_convert_temp_zips", return_value=(paths, "test")), \
            mock.patch.object(kg_seed.kg_transfer, "import_graph", return_value=10) as importer:
        result = kg_seed.seed_cn_taxonomy_graphs(a.get_db(), isolated_app.config["STORAGE_DIR"])
    assert result["skipped"] is False
    assert result["imported"] == 2
    assert [call.kwargs["name"] for call in importer.call_args_list] == ["数学-CN-Math-Taxonomy", "物理-CN-Math-Taxonomy"]
    assert not packages.exists()


def test_seed_one_failed_package_does_not_abort_remaining_imports(isolated_app, tmp_path, enabled_seed):
    packages = tmp_path / "partial-seed"
    packages.mkdir()
    paths = [str(packages / "数学-CN-Math-Taxonomy.zip"), str(packages / "物理-CN-Math-Taxonomy.zip")]
    with isolated_app.app_context(), mock.patch.object(kg_seed, "_convert_temp_zips", return_value=(paths, "test")), \
            mock.patch.object(kg_seed.kg_transfer, "import_graph", side_effect=[kg_seed.kg_transfer.KGTransferError("invalid"), 10]):
        result = kg_seed.seed_cn_taxonomy_graphs(a.get_db(), isolated_app.config["STORAGE_DIR"])
    assert result["imported"] == 1
    assert len(result["errors"]) == 1
    assert result["skipped"] is False
