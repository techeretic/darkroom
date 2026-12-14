"""Caption drafts: lint, the draft -> approve flow, never overwriting, import / export, a fake backend, the screen."""

from __future__ import annotations

import io
import json
import threading

import pytest

from darkroom import captions, preview, review
from test_review import _call, setup  # noqa: F401  (fixture)


def test_lint_catches_generated_tells(setup):
    cfg, _ = setup
    assert captions.lint("A gull on its rock at 400mm, ISO 6400 because the light was going.", cfg) == []
    assert "em dash" in captions.lint("The gull — unbothered.", cfg)
    assert any(p.startswith("phrase") for p in captions.lint("A breathtaking view.", cfg))
    assert any(p.startswith("refers to another photo") for p in captions.lint("The same bird again.", cfg))
    cfg["captions"]["banned"] = ["golden hour"]
    assert any("golden hour" in p for p in captions.lint("Golden hour on the hills.", cfg))
    cfg["captions"]["max_chars"] = 10
    assert any(p.startswith("too long") for p in captions.lint("Eleven chars", cfg))


def test_facts_drop_impossible_apertures(setup):
    cfg, con = setup
    con.execute("UPDATE photos SET make='SONY', model='ILCE-1', lens='FE 14mm F1.8 GM', focal=14, fnumber=2048, "
                "exposure=8, iso=250 WHERE id = 1")
    row = con.execute("SELECT * FROM photos WHERE id = 1").fetchone()
    f = captions.facts(row, cfg)
    assert f["camera"] == "Sony α1" and f["shutter"] == "8s" and f["focal_mm"] == 14 and "aperture" not in f


def test_drafts_never_overwrite_and_only_approve_publishes(setup):
    cfg, con = setup
    con.execute("UPDATE photos SET caption = 'Mine.' WHERE id = 1")
    assert captions.save(con, cfg, 1, "A draft.", "test")
    caption = lambda: con.execute("SELECT caption FROM photos WHERE id = 1").fetchone()[0]  # noqa: E731
    assert caption() == "Mine."  # a draft never touches the live caption
    assert not captions.save(con, cfg, 1, "Another.", "test")  # existing draft kept without replace
    assert captions.save(con, cfg, 1, "Another.", "test", replace=True)
    assert captions.approve(con, cfg, 1) == "Another." and caption() == "Another."
    assert not captions.save(con, cfg, 1, "Over it.", "test", replace=True)  # approved is never replaced
    captions.save(con, cfg, 2, "A breathtaking sunset.", "test")
    with pytest.raises(captions.CaptionError):
        captions.approve(con, cfg, 2)  # fails lint
    captions.approve(con, cfg, 2, text="The sun going down over the lake.")
    captions.save(con, cfg, 3, "Draft three.", "test")
    captions.reject(con, 3)
    assert con.execute("SELECT caption FROM photos WHERE id = 3").fetchone()[0] is None
    assert captions.drafts(con, "rejected").keys() == {3}


def test_export_and_import(setup, tmp_path):
    cfg, con = setup
    rows = con.execute("SELECT * FROM photos WHERE id IN (1, 2)").fetchall()
    assert captions.export_pack(cfg, rows, {}, tmp_path / "pack") == 2
    lines = [json.loads(x) for x in (tmp_path / "pack" / "photos.jsonl").read_text().splitlines()]
    assert {x["id"] for x in lines} == {1, 2} and (tmp_path / "pack" / "images" / "1.jpg").is_file()
    import pyvips

    im = pyvips.Image.new_from_file(str(tmp_path / "pack" / "images" / "1.jpg"))
    assert "exif-data" not in im.get_fields()  # metadata stripped
    con.execute("UPDATE photos SET public_id = 'abc123' WHERE id = 2")
    f = tmp_path / "in.jsonl"
    f.write_text('{"id": 1, "caption": "One."}\n{"id": "abc123", "caption": "Two."}\n{"id": 3, "caption": ""}\n')
    assert captions.read_import(con, f) == [(1, "One."), (2, "Two.")]
    f.write_text('{"id": 99, "caption": "x"}\n')
    with pytest.raises(captions.CaptionError):
        captions.read_import(con, f)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_openai_backend_sends_image_and_facts(setup, monkeypatch):
    cfg, con = setup
    cfg["captions"].update(url="http://llm.invalid/v1", model="m")
    monkeypatch.setenv("DARKROOM_CAPTION_API_KEY", "k")
    seen = {}

    def opener(req, timeout):
        seen["url"], seen["auth"] = req.full_url, req.get_header("Authorization")
        seen["body"] = json.loads(req.data)
        return _Resp(json.dumps({"choices": [{"message": {"content": ' "A seal hauled out on the rocks."  '}}]}).encode())

    row = con.execute("SELECT * FROM photos WHERE id = 1").fetchone()
    text = captions.openai_draft(cfg, row, captions.facts(row, cfg), captions.rules(cfg), opener=opener)
    assert text == "A seal hauled out on the rocks."
    assert seen["url"] == "http://llm.invalid/v1/chat/completions" and seen["auth"] == "Bearer k"
    parts = seen["body"]["messages"][1]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "Never invent memories" in seen["body"]["messages"][0]["content"]


def test_screen_edits_and_approves_captions(setup, tmp_path):
    cfg, con = setup
    captions.save(con, cfg, 1, "A seal on the beach.", "test")
    rows = con.execute("SELECT * FROM photos WHERE id IN (1, 2)").fetchall()
    review.save_round(con, "c1", "captions", {}, [1, 2])
    out = tmp_path / "screen"
    preview.build(con, cfg, rows, out, meta={"round": "c1", "preset": "captions"})
    data = {p["id"]: p for p in json.loads((out / "preview.json").read_text())["photos"]}
    assert data[1]["draft"]["text"] == "A seal on the beach." and "draft" not in data[2]
    server = preview.make_server(cfg, out, "127.0.0.1", 0, round_name="c1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert _call(base, "/api/captions")[1]["1"]["draft"]["status"] == "draft"
        assert _call(base, "/api/caption", {"id": 1, "action": "approve", "text": "A breathtaking seal."})[0] == 409
        code, body = _call(base, "/api/caption", {"id": 1, "action": "approve", "text": "A seal asleep on the sand."})
        assert code == 200 and body["caption"] == "A seal asleep on the sand." and body["draft"]["status"] == "approved"
        assert con.execute("SELECT caption FROM photos WHERE id = 1").fetchone()[0] == "A seal asleep on the sand."
        assert _call(base, "/api/caption", {"id": 2, "action": "save", "text": "Sunset over the lake."})[0] == 200
        assert con.execute("SELECT caption FROM photos WHERE id = 2").fetchone()[0] is None  # saved, not published
        assert _call(base, "/api/caption", {"id": 4, "action": "save", "text": "x"})[0] == 400  # not in this round
    finally:
        server.shutdown()
        server.server_close()


def test_extra_fields_max_tokens_and_inline_reasoning(setup):
    cfg, con = setup
    cfg["captions"].update(url="http://llm.invalid/v1", model="m", max_tokens=900, extra={"reasoning_effort": "low"})
    seen = {}

    def opener(req, timeout):
        seen["body"] = json.loads(req.data)
        return _Resp(json.dumps({"choices": [{"message": {"content": "<think>hmm</think>\nRocks at low tide."}}]}).encode())

    row = con.execute("SELECT * FROM photos WHERE id = 1").fetchone()
    assert captions.openai_draft(cfg, row, {}, "rules", opener=opener) == "Rocks at low tide."
    assert seen["body"]["reasoning_effort"] == "low" and seen["body"]["max_tokens"] == 900

    def empty(req, timeout):
        return _Resp(json.dumps({"choices": [{"message": {"content": "<think>only thinking</think>"}}]}).encode())

    with pytest.raises(captions.CaptionError, match="max_tokens"):
        captions.openai_draft(cfg, row, {}, "rules", opener=empty)


def test_cli_draft_to_file_compares_runs_without_touching_drafts(setup, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from darkroom import cli

    cfg, con = setup
    curate_rows = con.execute("SELECT * FROM photos WHERE id IN (1, 2)").fetchall()
    from darkroom import curate

    curate.set_status(con, curate_rows, "picked")
    captions.save(con, cfg, 1, "My draft.", "test")
    seen = []

    def fake(cfg_, row, f, rules, opener=None):
        seen.append((cfg_["captions"]["url"], cfg_["captions"]["model"], cfg_["captions"]["extra"]))
        return f"Caption for {row['id']}."

    monkeypatch.setattr(captions, "openai_draft", fake)
    toml = tmp_path / "darkroom.toml"
    toml.write_text(f'[paths]\nstate = "{tmp_path / "state"}"\n')
    cli.state._con = None
    res = CliRunner().invoke(cli.app, ["-c", str(toml), "captions", "draft", "--out", str(tmp_path / "run.jsonl"),
                                       "--url", "http://x/v1", "--model", "mm", "--extra", '{"reasoning_effort": "low"}'])
    assert res.exit_code == 0, res.output
    lines = [json.loads(x) for x in (tmp_path / "run.jsonl").read_text().splitlines()]
    assert {x["id"] for x in lines} == {1, 2}  # photos with drafts are included in a file run
    assert all(x["model"] == "mm" and x["lint"] == [] for x in lines)
    assert seen[0] == ("http://x/v1", "mm", {"reasoning_effort": "low"})
    assert captions.drafts(con)[1]["text"] == "My draft." and 2 not in captions.drafts(con)  # drafts untouched
    cli.state._con = None


def test_candidates_compare_and_approve_records_source(setup, tmp_path):
    cfg, con = setup
    run = tmp_path / "a.jsonl"
    run.write_text(json.dumps({"id": 1, "caption": "Rocks at low tide.", "model": "model-a", "seconds": 1.2}) + "\n"
                   + json.dumps({"id": 2, "caption": "A gull on a post."}) + "\n")
    for pid, text, source, secs in captions.read_run(con, run):
        captions.add_candidate(con, cfg, pid, source, text, secs)
    captions.add_candidate(con, cfg, 1, "model-b", "Low tide — rocks.")
    cs = captions.candidates(con)
    assert {c["source"] for c in cs[1]} == {"model-a", "model-b"} and cs[2][0]["source"] == "a"
    assert json.loads([c for c in cs[1] if c["source"] == "model-b"][0]["lint"])  # the em dash is flagged
    captions.approve(con, cfg, 1, text="Rocks at low tide.", source="model-a")
    captions.approve(con, cfg, 2, text="A gull standing on a post.", source="a")
    d = captions.drafts(con)
    assert d[1]["source"] == "model-a" and d[2]["source"] == "edit:a"
    captions.approve(con, cfg, 1, text="Low tide — rocks.", source="model-a", force=True)  # text is model-b's
    assert captions.drafts(con)[1]["source"] == "model-b"
    assert con.execute("SELECT caption FROM photos WHERE id = 1").fetchone()[0] == "Rocks at low tide."


def test_screen_serves_candidates_and_takes_a_source(setup, tmp_path):
    cfg, con = setup
    captions.add_candidate(con, cfg, 1, "model-a", "Rocks at low tide.")
    captions.add_candidate(con, cfg, 1, "model-b", "Waves on the rocks.")
    con.commit()
    rows = con.execute("SELECT * FROM photos WHERE id IN (1, 2)").fetchall()
    review.save_round(con, "c2", "captions", {}, [1, 2])
    out = tmp_path / "screen"
    preview.build(con, cfg, rows, out, meta={"round": "c2", "preset": "captions"})
    data = {p["id"]: p for p in json.loads((out / "preview.json").read_text())["photos"]}
    assert [c["source"] for c in data[1]["candidates"]] == ["model-a", "model-b"] and "candidates" not in data[2]
    server = preview.make_server(cfg, out, "127.0.0.1", 0, round_name="c2")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert len(_call(base, "/api/captions")[1]["1"]["candidates"]) == 2
        code, body = _call(base, "/api/caption", {"id": 1, "action": "approve", "text": "Waves on the rocks.",
                                                  "source": "model-b"})
        assert code == 200 and body["draft"]["source"] == "model-b" and body["caption"] == "Waves on the rocks."
        assert _call(base, "/api/caption", {"id": 2, "action": "approve", "text": "x", "source": 5})[0] == 400
    finally:
        server.shutdown()
        server.server_close()


def test_cli_compare_loads_runs_and_open_drafts(setup, tmp_path):
    from typer.testing import CliRunner

    from darkroom import cli

    cfg, con = setup
    captions.save(con, cfg, 1, "My own draft.", "mine")
    con.commit()
    a = tmp_path / "a.jsonl"
    a.write_text(json.dumps({"id": 1, "caption": "Rocks at low tide.", "model": "model-a"}) + "\n")
    toml = tmp_path / "darkroom.toml"
    toml.write_text(f'[paths]\nstate = "{tmp_path / "state"}"\n')
    cli.state._con = None
    res = CliRunner().invoke(cli.app, ["-c", str(toml), "captions", "compare", str(a)])
    assert res.exit_code == 0, res.output
    assert {c["source"] for c in captions.candidates(con)[1]} == {"model-a", "mine"}
    assert CliRunner().invoke(cli.app, ["-c", str(toml), "captions", "compare", str(a), str(a), "--name", "x"]).exit_code != 0
    cli.state._con = None
