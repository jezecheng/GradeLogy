"""Offline conversion contracts, including the actual vendored snapshot."""
import json
from pathlib import Path
import zipfile

import pytest

from utilities import cn_taxonomy_import as taxonomy
from utilities import kg_transfer
import app as a


def topic(key, name, **values):
    return {"id": key, "name": name, **values}


def test_conversion_preserves_prerequisite_direction_and_deduplicates_edges():
    data = taxonomy.build_graph_data(
        [topic("cnm_1", "基础"), topic("cnm_2", "应用")],
        [{"prerequisiteId": "cnm_1", "topicId": "cnm_2", "strength": "hard", "reason": "先基础后应用"},
         {"prerequisiteId": "cnm_1", "topicId": "cnm_2", "strength": "soft"},
         {"prerequisiteId": "cnp_1", "topicId": "cnm_2"}], "数学", "数学",
    )
    assert len(data["edges"]) == 1
    edge = data["edges"][0]
    assert (edge["src_id"], edge["dst_id"], edge["relation"]) == (1, 2, "prerequisite")
    assert edge["confidence"] == 1.0
    assert edge["evidence"] == "先基础后应用"
    assert data["materials"] == []
    assert all(n["source_materials"] == "" for n in data["nodes"])


def test_duplicate_fullwidth_names_receive_unique_normalized_values():
    data = taxonomy.build_graph_data(
        [topic("cnm_1", " ＡＢＣ　123 "), topic("cnm_2", "abc123")], [], "数学", "数学",
    )
    assert [n["normalized"] for n in data["nodes"]] == ["abc123", "abc123#2"]


@pytest.mark.parametrize("standards,expected", [
    ([], 0.8), ([{"confidence": "partial"}], 0.6),
    ([{"confidence": "partial"}, {"confidence": "exact"}], 1.0),
])
def test_node_confidence_uses_best_standard(standards, expected):
    assert taxonomy._standards_confidence({"standards": standards}) == expected


def test_definition_and_category_retain_teaching_context():
    data = taxonomy.build_graph_data([topic(
        "cnm_1", "概念", domain="代数", grade="七", semester="上", chapter="方程",
        description="概念定义", mastery_criteria=["会列方程"],
        diagnostic_question={"question": "如何列式？", "answer": "按条件列式"},
    )], [], "数学", "数学")
    node = data["nodes"][0]
    assert node["category"] == "代数 · 七年级 · 上学期 · 方程"
    assert "掌握标准：会列方程" in node["definition"]
    assert "诊断题：如何列式？（答案：按条件列式）" in node["definition"]


def test_prefix_selection_and_override_create_only_requested_package(tmp_path):
    topics = tmp_path / "topics.json"
    deps = tmp_path / "dependencies.json"
    topics.write_text(json.dumps([topic("cnm_1", "数"), topic("cnp_1", "力")]))
    deps.write_text("[]")
    paths = taxonomy.convert(str(topics), str(deps), str(tmp_path / "packages"),
                             source_version="test-version", only_prefixes={"cnm"},
                             prefix_overrides={"cnm": "合成数学"})
    assert [Path(p).name for p in paths] == ["合成数学-CN-Math-Taxonomy.zip"]
    with zipfile.ZipFile(paths[0]) as bundle:
        assert set(bundle.namelist()) == {"data.json", "manifest.json", "metadata.json", "README.md"}
        manifest = json.loads(bundle.read("manifest.json"))
        metadata = json.loads(bundle.read("metadata.json"))
        assert (manifest["format"], manifest["version"], manifest["scope"]) == ("gradelogy-kg", 2, "graph")
        assert manifest["counts"]["kg_nodes"] == 1
        assert metadata["source"]["data_version"] == "test-version"
        assert metadata["source"]["license"] == "CC BY-NC 4.0"


def test_converted_package_imports_and_remaps_ids(isolated_app, tmp_path):
    data = taxonomy.build_graph_data([topic("cnm_1", "基础"), topic("cnm_2", "应用")],
                                    [{"prerequisiteId": "cnm_1", "topicId": "cnm_2"}], "数学", "数学")
    package = tmp_path / "graph.zip"
    taxonomy.write_zip(str(package), data, "test-version")
    with isolated_app.app_context():
        db = a.get_db()
        db.execute("INSERT INTO knowledge_graphs(id,subject,name,created_by) VALUES(99,'测试','已有图',1)")
        db.execute("INSERT INTO kg_nodes(id,graph_id,name,normalized) VALUES(99,99,'已有节点','已有节点')")
        result = kg_transfer.import_graph(db, str(package), isolated_app.config["STORAGE_DIR"], 1, name="导入图")
        gid = result["graph_id"]
        nodes = db.execute("SELECT id,name FROM kg_nodes WHERE graph_id=?", (gid,)).fetchall()
        edge = db.execute("SELECT src_id,dst_id FROM kg_edges WHERE graph_id=?", (gid,)).fetchone()
        by_name = {n["name"]: n["id"] for n in nodes}
        assert gid != 99
        assert tuple(edge) == (by_name["基础"], by_name["应用"])
        assert set(by_name.values()).isdisjoint({1, 2, 99})


def test_vendored_snapshot_counts_and_subjects_match_metadata(tmp_path):
    snapshot = Path(__file__).resolve().parents[1] / "third_party" / "cn-math-taxonomy"
    info = json.loads((snapshot / "SNAPSHOT.json").read_text())
    topics = json.loads((snapshot / "topics.json").read_text())
    deps = json.loads((snapshot / "dependencies.json").read_text())
    assert len(topics) == info["topics_count"] == 4234
    assert len(deps) == info["deps_count"] == 6671
    paths = taxonomy.convert(str(snapshot / "topics.json"), str(snapshot / "dependencies.json"),
                             str(tmp_path / "snapshot-packages"), source_version=info["version"])
    counts = {}
    for path in paths:
        with zipfile.ZipFile(path) as bundle:
            data = json.loads(bundle.read("data.json"))
            manifest = json.loads(bundle.read("manifest.json"))
            ids = {n["id"] for n in data["nodes"]}
            assert len({n["normalized"] for n in data["nodes"]}) == len(ids)
            assert all(e["src_id"] in ids and e["dst_id"] in ids for e in data["edges"])
            counts[data["graph"]["subject"]] = (manifest["counts"]["kg_nodes"], manifest["counts"]["kg_edges"])
    assert set(counts) == {"数学", "语文", "英语", "物理", "化学", "生物", "历史", "地理", "道德与法治", "科学", "思想政治"}
    assert sum(n for n, _ in counts.values()) == 4234
    assert sum(e for _, e in counts.values()) == 6661


def test_cli_rejects_invalid_prefix_override(capsys):
    with pytest.raises(SystemExit) as error:
        taxonomy.main(["--topics", "missing.json", "--deps", "missing.json",
                       "--output", "unused", "--prefix-override", "cnm"])
    assert error.value.code == 2
    assert "前缀=中文名" in capsys.readouterr().err
