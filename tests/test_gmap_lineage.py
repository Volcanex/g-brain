"""Repo-list merge in gmap and the edges /api/lineage builds."""


def test_merge_manifest_wins_and_dedupes():
    from g_brain.gmap import merge_repo_list, manifest_owner
    manifest = [
        {"id": "brain", "url": "https://github.com/Volcanex/g-brain"},
        {"id": "brain-dup", "url": "https://github.com/volcanex/G-Brain.git"},
        {"id": "nourl", "url": ""},
    ]
    owned = [
        {"full_name": "Volcanex/g-brain", "name": "g-brain", "archived": False,
         "pushed_at": "2026-12-01T00:00:00Z", "default_branch": "main"},
        {"full_name": "Volcanex/old", "name": "old", "archived": True,
         "pushed_at": "2020-01-01T00:00:00Z", "default_branch": "master"},
    ]
    assert manifest_owner(manifest) == "Volcanex"
    merged = merge_repo_list(manifest, owned)
    assert [(f, i) for f, i, _ in merged] == [("Volcanex/g-brain", "brain"), ("Volcanex/old", "old")]
    assert merged[0][2] == {"in_manifest": True, "archived": False,
                            "pushed_at": "2026-12-01T00:00:00Z", "default_branch": "main"}
    assert merged[1][2]["in_manifest"] is False and merged[1][2]["archived"] is True


def test_lineage_edges(tmp_path):
    from g_brain.api import lineage_graph
    (tmp_path / "g-loom.toml").write_text(
        '[project]\nversion = "0.5.12"\n[tool.gcore]\nkind = "library"\ninstance = "gp-core"\n')
    (tmp_path / "g-design.toml").write_text('[tool.gcore]\nkind = "library"\n')
    (tmp_path / "app.toml").write_text(
        '[project]\nversion = "1.0"\n[tool.gcore]\nkind = "app"\ninstance = "gp-core"\n'
        'libs = ["g-loom@v0.5.12", "nowhere@1"]\ndesign = "g-system@1.9.0"\nstarter = "g-seed@2.0.0"\n')
    (tmp_path / "legacy.toml").write_text('[tool.g-core]\nkind = "site"\n')
    (tmp_path / "plain.toml").write_text('[project]\nname = "x"\n')

    g = lineage_graph(tmp_path)
    nodes = {n["id"]: n for n in g["nodes"]}
    assert "repo-plain" not in nodes
    assert nodes["repo-legacy"]["kind"] == "site"
    app = nodes["repo-app"]
    assert (app["kind"], app["instance"], app["version"]) == ("app", "gp-core", "1.0")
    assert app["libs"] == ["g-loom@v0.5.12", "nowhere@1"]
    assert nodes["repo-g-loom"]["version"] == "0.5.12"

    links = {(l["rel"], l["target"]): l for l in g["links"] if l["source"] == "repo-app"}
    assert links[("uses", "repo-g-loom")]["pin"] == "v0.5.12"
    assert ("uses", "src-nowhere@1") in links
    assert links[("design", "repo-g-design")]["pin"] == "1.9.0"
    assert ("starter", "src-g-seed@2.0.0") in links
    assert not any(l["rel"] == "instance" for l in g["links"])
