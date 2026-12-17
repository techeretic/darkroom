"""Tags: the vocabulary, rule and vision suggestions, the suggest -> approve flow, the CLI and the screen."""

from __future__ import annotations

import json
import threading

import pytest

from darkroom import manifest, preview, review, tags
from test_captions import _Resp
from test_review import _call, setup  # noqa: F401  (fixture)


def _scenes(con, pid, scenes):
    con.execute("UPDATE analysis SET scenes = ? WHERE photo_id = ?", (json.dumps(scenes), pid))


def _row(con, pid):
    return con.execute("SELECT * FROM photos WHERE id = ?", (pid,)).fetchone()


def _analysis(con, pid):
    return con.execute("SELECT * FROM analysis WHERE photo_id = ?", (pid,)).fetchone()


def test_clean_accepts_slugs_labels_hashes_and_adds_implied(setup):
    cfg, _ = setup
    assert tags.clean(cfg, ["#Waterfalls", "Birds", "macro"]) == ["animals", "birds", "macro", "water", "waterfalls"]
    with pytest.raises(tags.TagError, match="unknown tag"):
        tags.clean(cfg, ["sunsets"])
    cfg["tags"]["vocabulary"] = {"cats": "Cats"}
    assert tags.clean(cfg, ["cats"]) == ["cats"]  # implies to tags outside the vocabulary are dropped


def test_rules_use_lens_animals_and_confident_scenes(setup):
    cfg, con = setup
    con.execute("UPDATE photos SET lens = 'FE 90mm F2.8 Macro G OSS' WHERE id = 2")
    _scenes(con, 2, [{"name": "lake", "score": 0.8}, {"name": "sunset", "score": 0.1}])
    strong, weak = tags.rule_tags(cfg, _row(con, 2), _analysis(con, 2))
    assert strong == ["macro"] and weak == ["water", "lakes-rivers"]
    con.execute("UPDATE analysis SET species = ? WHERE photo_id = 1",
                (json.dumps([{"name": "egret", "group": "bird", "in_focus": True}]),))
    strong, _ = tags.rule_tags(cfg, _row(con, 1), _analysis(con, 1))
    assert strong == ["animals", "birds"]
    assert tags.rule_tags(cfg, _row(con, 3), None) == ([], [])
    assert tags.is_macro_lens("FE 90mm F2.8 Macro G OSS") and tags.is_macro_lens("Laowa 100mm Macro")
    assert not tags.is_macro_lens("FE 70-200mm F4 Macro G OSS II")  # a close-focusing zoom is not a macro lens


def test_parse_reply_keeps_only_the_vocabulary(setup):
    cfg, _ = setup
    assert tags.parse_reply(cfg, '<think>x</think>{"tags": ["coast", "Sunset & sunrise", "boats"]}') == [
        "water", "coast", "sunset-sunrise"]
    assert tags.parse_reply(cfg, '["forest"]') == ["forest"]
    assert tags.parse_reply(cfg, "snow, mountains") == ["mountains", "snow"]


def test_vision_keeps_strong_rules_and_sends_the_list(setup):
    cfg, con = setup
    cfg["captions"].update(url="http://llm.invalid/v1", model="m")  # [tags] falls back to the caption backend
    con.execute("UPDATE photos SET lens = 'Laowa 100mm Macro' WHERE id = 2")
    seen = {}

    def opener(req, timeout):
        seen["url"], seen["body"] = req.full_url, json.loads(req.data)
        return _Resp(json.dumps({"choices": [{"message": {"content": '{"tags": ["flowers"]}'}}]}).encode())

    out, source = tags.suggest(cfg, _row(con, 2), _analysis(con, 2), vision=True, opener=opener)
    assert out == ["macro", "flowers"] and source == "vision+rules"
    assert seen["url"] == "http://llm.invalid/v1/chat/completions" and seen["body"]["model"] == "m"
    assert "- waterfalls:" in seen["body"]["messages"][0]["content"]
    cfg["captions"].update(url="", model="")
    with pytest.raises(tags.TagError, match="url and model"):
        tags.vision_tags(cfg, _row(con, 2))


def test_suggestions_never_publish_until_approved(setup):
    cfg, con = setup
    published = lambda: con.execute("SELECT tags FROM photos WHERE id = 1").fetchone()[0]  # noqa: E731
    assert tags.save(con, 1, ["coast", "water"], "rules")
    assert published() is None
    assert not tags.save(con, 1, ["snow"], "rules")  # kept without replace
    assert tags.approve(con, cfg, 1) == ["water", "coast"] and json.loads(published()) == ["water", "coast"]
    assert not tags.save(con, 1, ["snow"], "rules", replace=True)  # approved is never replaced
    assert tags.approve(con, cfg, 1, ["Birds"]) == ["animals", "birds"]  # an edit
    assert tags.drafts(con)[1]["source"] == "edit"
    tags.save(con, 2, ["forest"], "rules")
    tags.reject(con, 2)
    assert con.execute("SELECT tags FROM photos WHERE id = 2").fetchone()[0] is None
    tags.approve(con, cfg, 2, [])
    assert con.execute("SELECT tags FROM photos WHERE id = 2").fetchone()[0] is None


def test_manifest_publishes_approved_tags(setup):
    cfg, con = setup
    tags.approve(con, cfg, 1, ["coast"])
    con.execute("UPDATE photos SET status = 'picked', public_id = 'abc', build = ? WHERE id = 1",
                (json.dumps({"hash": "h", "width": 300, "height": 200, "widths": [480], "formats": ["avif"],
                             "wallpapers": {}, "og": "og.jpg", "lqip": "", "color": "#000000",
                             "original": {"file": "original.jpg", "bytes": 1}}),))
    entry = manifest.photo_entry(con.execute("SELECT * FROM photos WHERE id = 1").fetchone(), cfg)
    assert entry["tags"] == ["water", "coast"]
    assert tags.counts(con, cfg)["coast"] == 1


def test_cli_suggest_rules_only_then_approve(setup, tmp_path):
    from typer.testing import CliRunner

    from darkroom import cli, curate

    cfg, con = setup
    curate.set_status(con, con.execute("SELECT * FROM photos WHERE id IN (1, 2)").fetchall(), "picked")
    _scenes(con, 2, [{"name": "lake", "score": 0.9}])
    con.commit()
    toml = tmp_path / "darkroom.toml"
    toml.write_text(f'[paths]\nstate = "{tmp_path / "state"}"\n')
    cli.state._con = None
    r = CliRunner()
    res = r.invoke(cli.app, ["-c", str(toml), "tags", "suggest", "--rules-only"])
    assert res.exit_code == 0, res.output
    d = tags.drafts(con)
    assert json.loads(d[1]["tags"]) == ["animals"] and json.loads(d[2]["tags"]) == ["water", "lakes-rivers"]
    assert r.invoke(cli.app, ["-c", str(toml), "tags", "approve", "--all"]).exit_code == 0
    assert json.loads(con.execute("SELECT tags FROM photos WHERE id = 2").fetchone()[0]) == ["water", "lakes-rivers"]
    res = r.invoke(cli.app, ["-c", str(toml), "tags", "set", "1", "Birds, snow"])
    assert res.exit_code == 0 and "animals, birds, snow" in res.output
    assert r.invoke(cli.app, ["-c", str(toml), "tags", "set", "1", "nope"]).exit_code != 0
    assert "Ocean & coast" in r.invoke(cli.app, ["-c", str(toml), "tags", "vocab"]).output
    cli.state._con = None


def test_screen_serves_and_approves_tags(setup, tmp_path):
    cfg, con = setup
    tags.save(con, 1, ["coast", "water"], "rules")
    rows = con.execute("SELECT * FROM photos WHERE id IN (1, 2)").fetchall()
    review.save_round(con, "t1", "tags", {}, [1, 2])
    out = tmp_path / "screen"
    preview.build(con, cfg, rows, out, meta={"round": "t1", "preset": "tags"})
    server = preview.make_server(cfg, out, "127.0.0.1", 0, round_name="t1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        code, body = _call(base, "/api/tags")
        assert code == 200 and body["vocabulary"]["coast"] == "Ocean & coast"
        assert body["photos"]["1"]["suggested"] == ["coast", "water"] and body["photos"]["2"]["suggested"] is None
        code, body = _call(base, "/api/tag", {"id": 1, "action": "approve", "tags": ["coast", "birds"]})
        assert code == 200 and body["tags"] == ["animals", "birds", "water", "coast"] and body["suggested"] is None
        assert _call(base, "/api/tag", {"id": 2, "action": "approve", "tags": ["nope"]})[0] == 409
        assert _call(base, "/api/tag", {"id": 2, "action": "approve", "tags": "coast"})[0] == 400
        assert _call(base, "/api/tag", {"id": 4, "action": "approve", "tags": []})[0] == 400  # not in this round
        assert _call(base, "/api/tag", {"id": 2, "action": "reject"})[0] == 409  # nothing open
    finally:
        server.shutdown()
        server.server_close()
