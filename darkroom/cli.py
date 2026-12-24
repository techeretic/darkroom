"""darkroom command line."""

from __future__ import annotations

import json
import time
from fnmatch import fnmatch
from collections import Counter
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeRemainingColumn
from rich.table import Table

from . import config as config_mod
from . import curate, db, lightroom, manifest, push as push_mod, render, scan as scan_mod
from .util import human_bytes

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  help="Index, cull, render and publish photos from a NAS to Cloudflare R2.")
console = Console()
err = Console(stderr=True)


class State:
    cfg: config_mod.Config
    _con = None

    @property
    def con(self):
        if self._con is None:
            self._con = db.connect(self.cfg.db_path)
        return self._con


state = State()


def fail(msg: str) -> None:
    err.print(f"[red]error:[/red] {msg}")
    raise typer.Exit(1)


def _progress() -> Progress:
    return Progress(TextColumn("{task.description}"), BarColumn(), MofNCompleteColumn(),
                    TimeRemainingColumn(), console=console, transient=True)


@app.callback()
def main(config: Annotated[Optional[Path], typer.Option("--config", "-c", help="darkroom.toml path")] = None):
    try:
        state.cfg = config_mod.load(config)
    except config_mod.ConfigError as e:
        fail(str(e))


@app.command()
def init(path: Annotated[Path, typer.Argument()] = Path("~/.config/darkroom/darkroom.toml").expanduser()):
    """Write a starter config."""
    if path.exists():
        fail(f"{path} already exists")
    example = Path(__file__).resolve().parent.parent / "darkroom.example.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(example.read_text() if example.exists() else "[sources]\nroots = []\n")
    console.print(f"wrote {path}")


@app.command()
def scan(no_lightroom: Annotated[bool, typer.Option("--no-lightroom")] = False,
         force_lightroom: Annotated[bool, typer.Option("--force-lightroom", help="Re-read catalogs even if unchanged")] = False):
    """Index the source folders (read-only) and import Lightroom picks/ratings."""
    with _progress() as prog:
        task = prog.add_task("reading metadata", total=None)
        try:
            stats = scan_mod.scan(state.con, state.cfg, lambda d, t: prog.update(task, completed=d, total=t))
        except scan_mod.ScanError as e:
            fail(str(e))
    console.print(f"{stats['files']} files: {stats['new']} new, {stats['changed']} changed, "
                  f"{stats['unchanged']} unchanged, {stats['missing']} missing")
    if stats["gps"]:
        console.print(f"{stats['gps']} source files carry GPS (always stripped on build)")
    catalogs = state.cfg.catalogs
    if catalogs and not no_lightroom:
        with console.status(f"reading {len(catalogs)} Lightroom catalog(s)"):
            lr = lightroom.import_catalogs(state.con, catalogs, force=force_lightroom)
        for cat, e in lr.get("errors", []):
            err.print(f"[yellow]skipped Lightroom catalog[/yellow] {cat}: {e}")
        if lr["skipped"]:
            console.print("Lightroom catalogs unchanged since last scan")
        else:
            console.print(f"Lightroom: {lr['matched']} matched, {lr['picks']} flagged picks, {lr['rated']} rated")


@app.command()
def albums(year: Annotated[Optional[str], typer.Option(help="Only this year")] = None):
    """Albums with file, pick and build counts."""
    q = ("SELECT album, album_title, year, count(*) n, sum(status='picked') picked, "
         "sum(status='picked' AND build IS NOT NULL) built, sum(lr_pick=1) lrp, "
         "group_concat(DISTINCT folder) folders FROM photos WHERE missing = 0 "
         + ("AND year = ? " if year else "") + "GROUP BY album ORDER BY year DESC, album")
    t = Table("album", "title", "files", "picked", "built", "LR picks", "folders")
    for r in state.con.execute(q, (year,) if year else ()):
        t.add_row(r["album"], r["album_title"], str(r["n"]), str(r["picked"] or ""), str(r["built"] or ""),
                  str(r["lrp"] or ""), r["folders"])
    console.print(t)


PatternsArg = Annotated[Optional[list[str]], typer.Argument(help="Path globs (relative to the root) or public ids")]
AlbumOpt = Annotated[Optional[str], typer.Option("--album", "-a", help="Album slug or glob")]
LrPickOpt = Annotated[bool, typer.Option("--lr-pick", help="Flagged as pick in Lightroom")]
LrRatingOpt = Annotated[Optional[int], typer.Option("--lr-rating", help="At least this many stars")]
LrCollOpt = Annotated[Optional[str], typer.Option("--lr-collection")]
LrKwOpt = Annotated[Optional[str], typer.Option("--lr-keyword")]
CatOpt = Annotated[Optional[str], typer.Option("--category", help="people | animals | people+animals | scene")]
PeopleOpt = Annotated[Optional[str], typer.Option("--people", help="none | any | background | subject | hidden (no visible face; needs analyze --faces)")]
SpeciesOpt = Annotated[Optional[str], typer.Option("--species", help="Species or group, e.g. eagle, bird, insect")]
SceneOpt = Annotated[Optional[str], typer.Option("--scene", help="Scene tag, e.g. sunset, night sky")]
DryOpt = Annotated[bool, typer.Option("--dry-run", "-n")]
BestOpt = Annotated[bool, typer.Option("--best-of-group", help="Only the suggested keeper of each burst / near-duplicate group")]
MinScoreOpt = Annotated[Optional[float], typer.Option("--min-score", help="Aesthetic score at least this (most photos are 4.5-6.5)")]


@app.command("ls")
def list_photos(
    patterns: Annotated[Optional[list[str]], typer.Argument(help="Path globs or public ids")] = None,
    album: Annotated[Optional[str], typer.Option("--album", "-a")] = None,
    status: Annotated[Optional[str], typer.Option("--status", "-s", help="new | picked | rejected")] = None,
    category: CatOpt = None, people: PeopleOpt = None, species: SpeciesOpt = None, scene: SceneOpt = None,
    best_of_group: BestOpt = False, min_score: MinScoreOpt = None,
    sort: Annotated[str, typer.Option("--sort", help="taken | score (best first) | score-asc")] = "taken",
    limit: Annotated[int, typer.Option("--limit", "-n")] = 50,
    sheet: Annotated[Optional[Path], typer.Option("--sheet", help="Also write a contact sheet JPEG of the listed photos")] = None,
):
    """List photos, with what analysis found in them and their aesthetic score."""
    from . import aesthetic

    if sort not in ("taken", "score", "score-asc"):
        fail("--sort must be taken, score or score-asc")
    rows = _selection(patterns, album, category=category, people=people, species=species, scene=scene,
                      status=status, best_of_group=best_of_group, min_score=min_score, require_filter=False)
    scores = aesthetic.scores(state.con)
    if sort.startswith("score"):
        rows = sorted(rows, key=lambda r: scores.get(r["id"], 0.0), reverse=sort == "score")
    found = curate.analysis_by_photo(state.con)
    t = Table("id", "status", "path", "taken", "LR", "score", "content", "species / scene")
    for r in rows[:limit]:
        lr = ("P" if r["lr_pick"] == 1 else "") + ("★" * (r["lr_rating"] or 0))
        a = found.get(r["id"])
        content, detail = "", ""
        if a:
            content = a["category"] + (f" · {a['people']}p" if a["people"] else "")
            sp = json.loads(a["species"] or "[]")
            sc = json.loads(a["scenes"] or "[]")
            detail = ", ".join(f"{s['name']}×{s['count']}" if s["count"] > 1 else s["name"] for s in sp[:3]) \
                or (sc[0]["name"] if sc else "")
        score = f"{scores[r['id']]:.2f}" if r["id"] in scores else ""
        t.add_row(r["public_id"] or "", r["status"], r["path"], (r["taken"] or "")[:10], lr, score, content, detail)
    console.print(t)
    if len(rows) > limit:
        console.print(f"… {len(rows) - limit} more (use --limit)")
    if sheet and rows:
        from .sheet import contact_sheet

        items = [(Path(r["root"]) / r["path"], f"{Path(r['path']).name}\nscore {scores.get(r['id'], 0):.2f}")
                 for r in rows[:limit]]
        console.print(f"wrote {contact_sheet(items, sheet)}")


def _selection(patterns, album, lr_pick=False, lr_rating=None, lr_collection=None, lr_keyword=None,
               category=None, people=None, species=None, scene=None, status=None, best_of_group=False,
               min_score=None, require_filter=True):
    try:
        if best_of_group:
            with _progress() as p:
                task = p.add_task("reading layouts (first run only)", total=None)
                return curate.select(state.con, tuple(patterns or ()), album=album, status=status, lr_pick=lr_pick,
                                     lr_rating=lr_rating, lr_collection=lr_collection, lr_keyword=lr_keyword,
                                     category=category, people=people, species=species, scene=scene,
                                     best_of_group=True, min_score=min_score, cfg=state.cfg,
                                     on_layout=lambda k, n: p.update(task, completed=k, total=n),
                                     require_filter=require_filter)
        return curate.select(state.con, tuple(patterns or ()), album=album, status=status, lr_pick=lr_pick,
                             lr_rating=lr_rating, lr_collection=lr_collection, lr_keyword=lr_keyword,
                             category=category, people=people, species=species, scene=scene,
                             min_score=min_score, require_filter=require_filter)
    except curate.SelectError as e:
        fail(str(e))




def _apply(status: str, verb: str, rows, dry_run: bool):
    if not rows:
        fail("nothing matched")
    if dry_run:
        for r in rows[:20]:
            console.print(f"  {r['path']}")
        console.print(f"would mark {len(rows)} photo(s) as {status}")
        return
    n = curate.set_status(state.con, rows, status)
    console.print(f"{verb}: {n} changed ({len(rows)} matched)")


@app.command()
def pick(patterns: PatternsArg = None, album: AlbumOpt = None, lr_pick: LrPickOpt = False,
         lr_rating: LrRatingOpt = None, lr_collection: LrCollOpt = None, lr_keyword: LrKwOpt = None,
         category: CatOpt = None, people: PeopleOpt = None, species: SpeciesOpt = None, scene: SceneOpt = None,
         best_of_group: BestOpt = False, min_score: MinScoreOpt = None,
         allow_people: Annotated[bool, typer.Option("--allow-people", help="Also pick photos whose subject is a person")] = False,
         dry_run: DryOpt = False):
    """Mark photos for publishing (gives each a permanent public id).

    Photos where a person is the in-focus subject are held back unless --allow-people is given.
    """
    rows = _selection(patterns, album, lr_pick, lr_rating, lr_collection, lr_keyword, category, people, species, scene,
                      best_of_group=best_of_group, min_score=min_score)
    if not allow_people and rows:
        held, ok, unknown = curate.people_subjects(state.con, rows)
        if held:
            console.print(f"[yellow]held back {len(held)} photo(s) with a person as the subject[/yellow] "
                          "(review them, then pick with --allow-people)")
        if unknown:
            console.print(f"[yellow]{len(unknown)} photo(s) not analysed yet, so not checked for people[/yellow] "
                          "(run `darkroom analyze`)")
        rows = ok + unknown
    _apply("picked", "picked", rows, dry_run)


@app.command()
def reject(patterns: PatternsArg = None, album: AlbumOpt = None, lr_pick: LrPickOpt = False,
           lr_rating: LrRatingOpt = None, lr_collection: LrCollOpt = None, lr_keyword: LrKwOpt = None,
           category: CatOpt = None, people: PeopleOpt = None, species: SpeciesOpt = None, scene: SceneOpt = None,
           dry_run: DryOpt = False):
    """Mark photos as never to publish."""
    _apply("rejected", "rejected", _selection(patterns, album, lr_pick, lr_rating, lr_collection, lr_keyword,
                                              category, people, species, scene), dry_run)


@app.command()
def unpick(patterns: PatternsArg = None, album: AlbumOpt = None, category: CatOpt = None, people: PeopleOpt = None,
           species: SpeciesOpt = None, scene: SceneOpt = None, dry_run: DryOpt = False):
    """Return photos to undecided. Their public id is kept in case they come back."""
    _apply("new", "reset", _selection(patterns, album, category=category, people=people, species=species,
                                      scene=scene), dry_run)


@app.command("set")
def set_fields(
    photo: Annotated[str, typer.Argument(help="Public id or exact relative path")],
    title: Annotated[Optional[str], typer.Option()] = None,
    caption: Annotated[Optional[str], typer.Option()] = None,
    alt: Annotated[Optional[str], typer.Option(help="Alt text for screen readers")] = None,
    tags: Annotated[Optional[str], typer.Option(help="Comma-separated")] = None,
    focus: Annotated[Optional[str], typer.Option(help="Focal point x,y in 0..1 for wallpaper/og crops")] = None,
    clear_focus: Annotated[bool, typer.Option("--clear-focus")] = False,
):
    """Set title, caption, alt text, tags or crop focal point."""
    row = state.con.execute("SELECT * FROM photos WHERE public_id = ? OR path = ?", (photo, photo)).fetchone()
    if row is None:
        fail(f"no photo {photo!r}")
    fxy = None
    if focus:
        try:
            fx, fy = (float(v) for v in focus.split(","))
            fxy = (fx, fy)
        except ValueError:
            fail("--focus takes x,y such as 0.3,0.6")
    try:
        curate.annotate(state.con, row, title=title, caption=caption, alt=alt,
                        tags=[t.strip() for t in tags.split(",") if t.strip()] if tags is not None else None,
                        focus=fxy, clear_focus=clear_focus)
    except curate.SelectError as e:
        fail(str(e))
    console.print(f"updated {row['public_id'] or row['path']}")


@app.command()
def build(
    patterns: PatternsArg = None,
    album: AlbumOpt = None,
    jobs: Annotated[Optional[int], typer.Option("--jobs", "-j")] = None,
    force: Annotated[bool, typer.Option("--force", help="Re-render even if up to date")] = False,
):
    """Render picked photos: web sizes, wallpapers, og card, scrubbed original."""
    rows = curate.select(state.con, tuple(patterns or ()), album=album, status="picked", require_filter=False)
    if not rows:
        fail("no picked photos match; use `darkroom pick` first")
    with _progress() as prog:
        todo = [r for r in rows if force or render.needs_build(r, state.cfg, state.cfg.out_dir)]
        task = prog.add_task("rendering", total=len(todo))
        stats = render.build_rows(state.con, state.cfg, todo, jobs=jobs or state.cfg["render"]["jobs"],
                                  force=force, on_done=lambda r, e: prog.advance(task))
    console.print(f"built {stats['built']}, up to date {len(rows) - len(todo)}, "
                  f"{human_bytes(stats['bytes'])} written to {state.cfg.out_dir}")
    for path, e in stats["errors"]:
        err.print(f"[red]failed[/red] {path}: {e}")
    if stats["errors"]:
        raise typer.Exit(1)


@app.command()
def preview(
    patterns: PatternsArg = None, album: AlbumOpt = None, category: CatOpt = None, people: PeopleOpt = None,
    species: SpeciesOpt = None, scene: SceneOpt = None, best_of_group: BestOpt = False,
    min_score: MinScoreOpt = None,
    status: Annotated[Optional[str], typer.Option(help="Only photos with this status: new | picked | rejected")] = None,
    allow_people: Annotated[bool, typer.Option("--allow-people", help="Include photos whose subject is a person")] = False,
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Gallery folder (default: <state>/preview)")] = None,
    jobs: Annotated[Optional[int], typer.Option("--jobs", "-j")] = None,
    serve: Annotated[bool, typer.Option("--serve", help="Serve the gallery after building, with keep / skip")] = False,
    no_build: Annotated[bool, typer.Option("--no-build", help="Serve the existing gallery without rebuilding")] = False,
    repeats: Annotated[bool, typer.Option("--repeats", help="Review repeats among picked photos: similar shots of one scene, side by side")] = False,
    host: Annotated[str, typer.Option(help="Address to listen on; keep it private (localhost or a LAN address)")] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8790,
):
    """Render candidates exactly as they would be published into a private gallery; nothing is uploaded or picked.

    With --serve, K / X / U in the viewer mark photos picked / rejected / undecided.
    """
    from . import preview as pv

    folder = (out or pv.preview_dir(state.cfg)).expanduser()
    if repeats and no_build:
        fail("--repeats builds a gallery; leave out --no-build")
    if not no_build:
        groups = None
        if repeats:
            from . import similar

            picked = state.con.execute("SELECT * FROM photos WHERE status = 'picked' AND missing = 0").fetchall()
            groups = similar.find_repeats(state.con, state.cfg, picked)
            want = {m for g in groups for m in g.members}
            rows = [r for r in picked if r["id"] in want]
            console.print(f"{len(groups)} group(s) of repeats, {len(rows)} photos")
        else:
            rows = _selection(patterns, album, category=category, people=people, species=species, scene=scene,
                              status=status, best_of_group=best_of_group, min_score=min_score)
        if not allow_people and rows:
            held, ok, unknown = curate.people_subjects(state.con, rows)
            if held:
                console.print(f"[yellow]left out {len(held)} photo(s) with a person as the subject[/yellow]")
            if unknown:
                console.print(f"[yellow]left out {len(unknown)} photo(s) not analysed yet[/yellow] (run `darkroom analyze`)")
            rows = ok
        if not rows:
            fail("nothing matched")
        with _progress() as prog:
            task = prog.add_task("rendering preview", total=len(rows))
            stats = pv.build(state.con, state.cfg, rows, folder, jobs=jobs or state.cfg["render"]["jobs"],
                             on_done=lambda: prog.advance(task), groups=groups)
        console.print(f"{stats['photos']} photos, {human_bytes(stats['bytes'])} in {folder}")
        for path, e in stats["errors"]:
            err.print(f"[red]failed[/red] {path}: {e}")
    if serve or no_build:
        try:
            server = pv.make_server(state.cfg, folder, host, port)
        except (FileNotFoundError, OSError) as e:
            fail(str(e))
        console.print(f"serving http://{host}:{port}/  (Ctrl-C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


@app.command()
def review(
    patterns: PatternsArg = None,
    preset: Annotated[Optional[str], typer.Option("--preset", "-p", help="A named selection: best | animals | "
                                                  "landscapes | no-people, or one from [review.presets]")] = None,
    round_name: Annotated[Optional[str], typer.Option("--round", "-r", help="Name of the round (default: the preset "
                                                      "and today's date). An existing round is re-opened")] = None,
    album: AlbumOpt = None, category: CatOpt = None, people: PeopleOpt = None, species: SpeciesOpt = None,
    scene: SceneOpt = None, best_of_group: BestOpt = False, min_score: MinScoreOpt = None,
    include_decided: Annotated[bool, typer.Option("--include-decided", help="Also show photos already kept or "
                                                  "skipped (default: only undecided ones)")] = False,
    allow_people: Annotated[bool, typer.Option("--allow-people", help="Include photos whose subject is a person")] = False,
    no_analyze: Annotated[bool, typer.Option("--no-analyze", help="Don't run missing analysis first")] = False,
    serve: Annotated[bool, typer.Option("--serve/--no-serve", help="Open the review screen when ready")] = True,
    allow_publish: Annotated[bool, typer.Option("--allow-publish", help="Show a Publish button: renders your "
                                                "keeps, shows what would change, and uploads only after you confirm")] = False,
    list_: Annotated[bool, typer.Option("--list", help="List review rounds and their progress")] = False,
    max_photos: Annotated[int, typer.Option("--max-photos", min=1, help="At most this many photos in a new round, "
                                            "best scores first (each one is rendered in full)")] = 300,
    jobs: Annotated[Optional[int], typer.Option("--jobs", "-j")] = None,
    host: Annotated[str, typer.Option(help="Address to listen on; keep it private (localhost or a LAN address)")] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8790,
):
    """Analyse, select, render and open a review screen in one step.

    \b
    darkroom review --preset animals          # a new round of undecided animal photos
    darkroom review --round animals-2026-12-14 # re-open a round, decisions intact
    darkroom review --list
    """
    from . import preview as pv
    from . import review as rv

    con, cfg = state.con, state.cfg
    if list_:
        t = Table("round", "preset", "photos", "kept", "skipped", "undecided", "created")
        for r in rv.list_rounds(con):
            t.add_row(r["name"], r["preset"] or "", str(r["n"]), str(r["kept"] or 0), str(r["skipped"] or 0),
                      str(r["open"] or 0), r["created"][:16].replace("T", " "))
        console.print(t)
        return
    try:
        known = rv.presets(cfg)
    except rv.ReviewError as e:
        fail(str(e))
    filters = {k: v for k, v in dict(album=album, category=category, people=people, species=species, scene=scene,
                                     best_of_group=best_of_group or None, min_score=min_score).items() if v is not None}
    existing = None
    if round_name and not (preset or filters or patterns):
        try:
            existing = rv.get_round(con, rv.slug(round_name))
        except rv.ReviewError as e:
            fail(str(e))
    if existing:
        rnd, rows = existing
        name = rnd["name"]
        console.print(f"re-opening round [bold]{name}[/bold]: {len(rows)} photos")
    else:
        if preset:
            if preset not in known and preset not in ("captions", "tags"):
                fail(f"unknown preset {preset!r}; choose from {', '.join(known)}")
            filters = {**known.get(preset, {}), **filters}
        if not (filters or patterns):
            fail("say what to review: --preset NAME, filters such as --category animals, or a round with --round")
        name = rv.slug(round_name or f"{preset or 'review'}-{db.now()[:10]}")
        if con.execute("SELECT 1 FROM photos LIMIT 1").fetchone() is None:
            console.print("the index is empty: scanning the sources first")
            scan(no_lightroom=False, force_lightroom=False)
        if rv.needs_analysis(filters) and not no_analyze:
            base = curate.select(con, tuple(patterns or ()), album=filters.get("album"),
                                 status=None if include_decided else "new", require_filter=False)
            _catch_up(base, faces=filters.get("people") in ("hidden", "background"))
        rows = _selection(patterns, filters.get("album"), category=filters.get("category"),
                          people=filters.get("people"), species=filters.get("species"), scene=filters.get("scene"),
                          status=None if include_decided else "new", best_of_group=bool(filters.get("best_of_group")),
                          min_score=filters.get("min_score"), lr_pick=bool(filters.get("lr_pick")),
                          lr_rating=filters.get("lr_rating"), lr_collection=filters.get("lr_collection"),
                          lr_keyword=filters.get("lr_keyword"), require_filter=False)
        if not allow_people and rows:
            held, ok, unknown = curate.people_subjects(con, rows)
            if held:
                console.print(f"[yellow]left out {len(held)} photo(s) with a person as the subject[/yellow]")
            if unknown:
                console.print(f"[yellow]left out {len(unknown)} photo(s) not analysed yet[/yellow]")
            rows = ok
        if not rows:
            fail("nothing new to review with these filters" + ("" if include_decided else
                 " (photos already kept or skipped are left out; --include-decided shows them)"))
        rows, over = rv.cap(con, rows, max_photos)
        if over:
            console.print(f"[yellow]{over} more matched; kept the {max_photos} best-scoring[/yellow] "
                          "(raise --max-photos, or run another round after this one)")
        rv.save_round(con, name, preset, filters, [r["id"] for r in rows])
        _, rows = rv.get_round(con, name)
        console.print(f"round [bold]{name}[/bold]: {len(rows)} photos")
    groups = None
    used = json.loads(existing[0]["filters"]) if existing else filters
    if used.get("best_of_group"):  # the groups are already cached by the selection; only adds a reason line
        from . import similar

        try:
            groups = similar.membership(similar.find_groups(con, cfg))
        except Exception:  # groups only add a reason line; never block a review on them
            groups = None
    folder = rv.review_dir(cfg) / name
    meta = {"round": name, "preset": existing[0]["preset"] if existing else preset, "publish": allow_publish,
            "help": rv.PRESET_HELP.get(existing[0]["preset"] if existing else preset or "", "")}
    with _progress() as prog:
        task = prog.add_task("rendering", total=len(rows))
        stats = pv.build(con, cfg, rows, folder, jobs=jobs or cfg["render"]["jobs"],
                         on_done=lambda: prog.advance(task), extra=rv.explain(con, cfg, rows, groups), meta=meta)
    console.print(f"{stats['photos']} photos, {human_bytes(stats['bytes'])} in {folder}")
    for path, e in stats["errors"]:
        err.print(f"[red]failed[/red] {path}: {e}")
    if not serve:
        console.print(f"open it later with: darkroom review --round {name}")
        return
    publisher = rv.Publisher(cfg, jobs=jobs) if allow_publish else None
    try:
        server = pv.make_server(cfg, folder, host, port, round_name=name, publisher=publisher)
    except (FileNotFoundError, OSError) as e:
        fail(str(e))
    console.print(f"review [bold]{name}[/bold] at http://{host}:{port}/  (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _catch_up(rows, faces: bool) -> None:
    """Analyse what the selection needs and hasn't had yet. Without the analysis extra, say so and go on."""
    try:
        from . import analyze as an
    except ImportError:
        console.print("[yellow]analysis extra not installed: reviewing with what is already analysed[/yellow]")
        return
    todo = an.pending(state.con, rows)
    if todo:
        console.print(f"analysing {len(todo)} photo(s) first")
        with _progress() as prog:
            task = prog.add_task("analysing", total=len(todo))
            try:
                stats = an.analyze_rows(state.con, state.cfg, todo, on_batch=lambda n: prog.advance(task, n))
            except an.AnalyzeError as e:
                fail(str(e))
        for path, e in stats["errors"]:
            err.print(f"[red]failed[/red] {path}: {e}")
    if faces:
        ids = {r["id"] for r in rows}
        check = [r for r in an.face_candidates(state.con) if r["id"] in ids]
        if check:
            console.print(f"face-checking {len(check)} photo(s) with people in the background")
            with _progress() as prog:
                task = prog.add_task("face check", total=len(check))
                try:
                    an.check_faces(state.con, state.cfg, check, on_photo=lambda: prog.advance(task))
                except an.AnalyzeError as e:
                    fail(str(e))


@app.command("manifest")
def write_manifest(out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Folder for photos.json/albums.json")] = None):
    """Write photos.json and albums.json for the site."""
    photos, albums_ = manifest.build(state.con, state.cfg)
    errors = manifest.validate(photos, albums_)
    if errors:
        for e in errors[:20]:
            err.print(f"[red]invalid[/red] {e}")
        raise typer.Exit(1)
    pp, ap = manifest.write(photos, albums_, out or state.cfg.manifest_dir)
    console.print(f"{len(photos)} photos in {len(albums_)} albums → {pp}, {ap}")
    stale = state.con.execute(
        "SELECT count(*) FROM photos WHERE status='picked' AND missing=0 AND build IS NULL").fetchone()[0]
    if stale:
        console.print(f"[yellow]{stale} picked photo(s) not built yet are left out; run `darkroom build`[/yellow]")


@app.command()
def push(yes: Annotated[bool, typer.Option("--yes", "-y", help="Actually upload (default is a dry run)")] = False,
         prune: Annotated[bool, typer.Option("--prune", help="Afterwards, delete remote images the manifest no "
                                                           "longer uses (old renders, unpicked photos)")] = False,
         refresh_headers: Annotated[bool, typer.Option("--refresh-headers", help="Also fix download file names "
                                                     "on objects already uploaded (after a title change)")] = False,
         keep_unknown: Annotated[Optional[bool], typer.Option("--keep-unknown/--remove-unknown", help="Keep, or drop, "
                                                     "published photos this database doesn't know, such as ones "
                                                     "added by another tool (default: \\[r2] keep_unknown, on)")] = None,
         jobs: Annotated[Optional[int], typer.Option("--jobs", "-j", help="Files to upload at once "
                                                                         "(default: \\[r2] upload_jobs)")] = None):
    """Upload missing rendered files and the manifest to R2. Dry run unless --yes.

    With --prune, objects under the image prefix that the new manifest doesn't reference are deleted after
    the upload, so the published manifest never points at a missing file.

    Photos in the bucket that this database has never heard of are kept: they stay in the manifest, and
    --prune leaves their files alone. --remove-unknown turns that off for one run.
    """
    bucket = state.cfg["r2"]["bucket"]
    try:
        s3 = push_mod.client(state.cfg)
    except push_mod.PushError as e:
        if yes:
            fail(str(e))
        console.print(f"[yellow]{e}[/yellow]\n(dry run without R2 access: counting every object as missing)")
        s3 = None
    try:
        prep = push_mod.prepare(state.con, state.cfg, s3, prune=prune, keep_unknown=keep_unknown)
    except push_mod.PushError as e:
        fail(str(e))
    objs, todo, old, remote = prep.objs, prep.todo, prep.old, prep.remote
    sm = prep.summary()
    console.print(f"{sm['photos']} photos → {sm['objects']} objects; {sm['upload']} to upload "
                  f"({human_bytes(sm['upload_bytes'])}) to r2://{bucket} ({state.cfg['r2']['cdn']})")
    if sm["kept_unknown"] or sm["kept_unknown_files"]:
        console.print(f"keeping {sm['kept_unknown']} published photo(s) this database doesn't know"
                      + (f", and {sm['kept_unknown_files']} file(s) --prune would otherwise delete" if prune else ""))
    if prune:
        console.print(f"{sm['delete']} remote object(s) no longer used will be deleted ({human_bytes(sm['delete_bytes'])})")
    if not yes:
        for o in todo[:8]:
            console.print(f"  {o.key}  [dim]{o.headers.get('ContentDisposition', '')}[/dim]")
        for k in old[:8]:
            console.print(f"  [red]delete[/red] {k}")
        if refresh_headers:
            console.print("--refresh-headers: download names are checked against the bucket during the real run")
        console.print("dry run: pass --yes to upload" + (" and delete" if old else ""))
        return
    with _progress() as prog:
        up = prog.add_task("uploading", total=len(todo))
        rm = prog.add_task("deleting old objects", total=len(old), visible=bool(old))
        try:
            push_mod.execute(state.con, state.cfg, s3, prep, jobs=jobs,
                             on_upload=lambda o: prog.advance(up), on_delete=lambda k: prog.advance(rm, k))
        except push_mod.PushError as e:
            fail(str(e))
        except Exception as e:  # nothing past the failure is published: the manifest goes last
            fail(f"upload failed, manifest not updated: {e}")
    console.print(f"uploaded {len(todo)} objects ({human_bytes(sm['upload_bytes'])})")
    if old:
        console.print(f"deleted {len(old)} old object(s)")
    if refresh_headers:
        downloads = sum(1 for o in objs if o.path is not None and o.key in remote
                        and o.headers.get("ContentDisposition", "inline") != "inline")
        with _progress() as prog:
            task = prog.add_task("checking download names", total=downloads)
            n = push_mod.refresh_headers(s3, bucket, objs, remote, jobs=jobs or state.cfg["r2"]["upload_jobs"],
                                         on_done=lambda k: prog.advance(task))
        console.print(f"download names fixed on {n} of {downloads} object(s)")


@app.command()
def verify():
    """Scan every rendered file for private metadata (GPS, serials, edit history)."""
    out = state.cfg.out_dir
    if not out.exists():
        fail(f"nothing rendered yet in {out}")
    with console.status("checking rendered files"):
        leaks = render.privacy_leaks(out)
    if leaks:
        for line in leaks[:50]:
            err.print(f"[red]leak[/red] {line}")
        raise typer.Exit(1)
    console.print("no private metadata found in rendered files")


@app.command()
def status():
    """Counts per stage."""
    con = state.con
    c = Counter({r[0]: r[1] for r in con.execute(
        "SELECT status, count(*) FROM photos WHERE missing = 0 GROUP BY status")})
    built = con.execute("SELECT count(*) FROM photos WHERE status='picked' AND build IS NOT NULL").fetchone()[0]
    pushed = con.execute("SELECT count(*) FROM photos WHERE status='picked' AND pushed_hash IS NOT NULL "
                         "AND pushed_hash = json_extract(build, '$.hash')").fetchone()[0]
    missing = con.execute("SELECT count(*) FROM photos WHERE missing = 1").fetchone()[0]
    out_bytes = sum(json.loads(r[0])["bytes"] for r in con.execute(
        "SELECT build FROM photos WHERE status='picked' AND build IS NOT NULL"))
    t = Table("stage", "count")
    for label, n in [("indexed", sum(c.values())), ("undecided", c["new"]), ("picked", c["picked"]),
                     ("rejected", c["rejected"]), ("built", built), ("pushed (current)", pushed),
                     ("missing from NAS", missing)]:
        t.add_row(label, str(n))
    analysed = con.execute("SELECT count(*) FROM analysis a JOIN photos p ON p.id = a.photo_id WHERE p.missing = 0").fetchone()[0]
    t.add_row("analysed", str(analysed))
    console.print(t)
    risky = con.execute("SELECT count(*) FROM photos p JOIN analysis a ON a.photo_id = p.id "
                        "WHERE p.status = 'picked' AND a.people_role = 'subject'").fetchone()[0]
    if risky:
        console.print(f"[yellow]{risky} picked photo(s) have a person as the subject[/yellow] "
                      "(darkroom ls -s picked --people subject)")
    console.print(f"rendered size of picks: {human_bytes(out_bytes)}  ·  db {state.cfg.db_path}  ·  out {state.cfg.out_dir}")


@app.command()
def analyze(
    patterns: PatternsArg = None,
    album: AlbumOpt = None,
    status_: Annotated[Optional[str], typer.Option("--status", "-s", help="Only new | picked | rejected")] = None,
    device: Annotated[Optional[str], typer.Option(help="cuda, cuda:1 or cpu")] = None,
    batch: Annotated[Optional[int], typer.Option("--batch", "-b")] = None,
    limit: Annotated[Optional[int], typer.Option("--limit", "-n", help="At most this many photos")] = None,
    force: Annotated[bool, typer.Option("--force", help="Re-analyse even if up to date")] = False,
    faces: Annotated[bool, typer.Option("--faces", help="Face-check every photo without a person as subject (YuNet, CPU)")] = False,
    rescore: Annotated[bool, typer.Option("--rescore", help="Re-apply subject/background rules to stored detections")] = False,
):
    """Find people (in focus or not), animals and their species, and scene types. Needs the GPU extra."""
    try:
        from . import analyze as an
    except ImportError:
        fail("analysis needs the extra dependencies: uv sync --extra analyze")
    if device:
        state.cfg["analyze"]["device"] = device
    if batch:
        state.cfg["analyze"]["batch"] = batch
    rows = curate.select(state.con, tuple(patterns or ()), album=album, status=status_, require_filter=False)
    if rescore:
        console.print(f"re-scored: {an.rescore(state.con, state.cfg)} photo(s) changed category")
        return
    todo = an.pending(state.con, rows, force)
    if faces:
        _run_faces(an, {r["id"] for r in rows}, todo)
        return
    if limit is not None:
        todo = todo[:limit]
    if not todo:
        console.print(f"all {len(rows)} matching photos are already analysed")
        return
    console.print(f"analysing {len(todo)} photo(s) ({len(rows) - len(todo)} already done) on "
                  f"{state.cfg['analyze']['device']}")
    with _progress() as prog:
        task = prog.add_task("loading models", total=len(todo))
        try:
            stats = an.analyze_rows(state.con, state.cfg, todo,
                                    on_batch=lambda n: prog.update(task, advance=n, description="analysing"))
        except an.AnalyzeError as e:
            fail(str(e))
    console.print(f"analysed {stats['analyzed']}")
    for path, e in stats["errors"]:
        err.print(f"[red]failed[/red] {path}: {e}")
    if stats["errors"]:
        raise typer.Exit(1)


@app.command()
def groups(
    album: AlbumOpt = None,
    set_name: Annotated[Optional[str], typer.Option("--set", help="Only groups in this staging set: animals | no-people | background-people")] = None,
    min_size: Annotated[int, typer.Option("--min-size", help="Only groups with at least this many photos")] = 2,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Groups to list (0 = summary only)")] = 30,
    sheets: Annotated[Optional[Path], typer.Option("--sheets", help="Write a contact sheet per listed group into this folder")] = None,
):
    """Bursts and near-duplicates, with a suggested keeper for each. Suggests only; nothing changes."""
    from . import aesthetic, similar, stage

    if set_name and set_name not in stage.SETS:
        fail(f"--set must be one of {', '.join(stage.SETS)}")
    con = state.con
    with _progress() as p:
        task = p.add_task("reading layouts (first run only)", total=None)
        gs = similar.find_groups(con, state.cfg, album=album, on_layout=lambda k, n: p.update(task, completed=k, total=n))
    scores = aesthetic.scores(con)
    found = curate.analysis_by_photo(con)
    photos = {r["id"]: r for r in con.execute("SELECT * FROM photos WHERE missing = 0")}
    set_of = {i: stage.classify(a) if a["people_role"] != "subject" else None for i, a in found.items()}
    member = similar.membership(gs)

    # how far collapsing the groups gets each staging set
    t = Table("set", "photos", "in a group", "groups", "after collapsing", "saved")
    for label in (*stage.SETS, "all"):
        ids = [i for i, r in photos.items() if (not album or fnmatch(r["album"], album))
               and (label == "all" or set_of.get(i) == label)]
        grouped = [i for i in ids if i in member]
        n_groups = len({member[i].id for i in grouped})
        after = len(ids) - len(grouped) + n_groups
        t.add_row(label, str(len(ids)), str(len(grouped)), str(n_groups), str(after),
                  f"{100 * (len(ids) - after) / len(ids):.0f}%" if ids else "")
    console.print(t)

    shown = [g for g in gs if len(g.members) >= min_size and (not set_name or set_of.get(g.keeper) == set_name)]
    shown.sort(key=lambda g: (-len(g.members), g.album))
    if limit:
        t = Table("group", "album", "photos", "why", "suggested keeper", "score", "others")
        for g in shown[:limit]:
            k = photos[g.keeper]
            others = [Path(photos[m]["path"]).name for m in g.members if m != g.keeper]
            t.add_row(g.id, g.album, str(len(g.members)), ", ".join(sorted(g.reasons)), Path(k["path"]).name,
                      f"{scores.get(g.keeper, 0):.2f}", ", ".join(others[:3]) + (f" +{len(others) - 3}" if len(others) > 3 else ""))
        console.print(t)
        if len(shown) > limit:
            console.print(f"… {len(shown) - limit} more groups (use --limit)")
    if sheets:
        from .sheet import contact_sheet
        from .similar import subject_sharpness

        an = {r["photo_id"]: r for r in con.execute("SELECT photo_id, sharpness, detections FROM analysis")}
        for g in shown[:limit or None]:
            items = []
            for m in g.members:
                r = photos[m]
                mark = "KEEP  " if m == g.keeper else ""
                sharp = subject_sharpness(an[m]) if m in an else 0
                items.append((Path(r["root"]) / r["path"], f"{mark}{Path(r['path']).name}\n"
                              f"score {scores.get(m, 0):.2f}  sharp {sharp:.0f}  {r['status']}"))
            contact_sheet(items, sheets / f"{g.id}.jpg", thumb=300, cols=min(6, len(items)),
                          title=f"{g.id}  {g.album}  {len(g.members)} photos  ({', '.join(sorted(g.reasons))})")
        console.print(f"wrote {min(len(shown), limit or len(shown))} contact sheet(s) to {sheets}")


@app.command()
def report(
    album: AlbumOpt = None,
    by_album: Annotated[bool, typer.Option("--albums", help="Add a per-album breakdown")] = False,
    top: Annotated[int, typer.Option(help="Rows in the species and scene tables")] = 25,
    best: Annotated[int, typer.Option("--best", help="Also list the N highest-scoring photos of each album")] = 0,
    json_out: Annotated[Optional[Path], typer.Option("--json", help="Also write the full report as JSON")] = None,
):
    """What is in the archive: people vs no people, animals by species, scene types."""
    con = state.con
    rows = con.execute(
        "SELECT p.album, p.album_title, p.year, a.* FROM analysis a JOIN photos p ON p.id = a.photo_id "
        "WHERE p.missing = 0" + (" AND p.album GLOB ?" if album else ""), (album,) if album else ()).fetchall()
    total = con.execute("SELECT count(*) FROM photos WHERE missing = 0").fetchone()[0]
    if not rows:
        fail("nothing analysed yet; run `darkroom analyze`")
    n = len(rows)
    pct = lambda k: f"{100 * k / n:.0f}%"
    cats = Counter(r["category"] for r in rows)
    roles = Counter(r["people_role"] for r in rows)
    species: dict[str, dict] = {}
    scenes: Counter = Counter()
    albums: dict[str, dict] = {}
    for r in rows:
        for s in json.loads(r["species"] or "[]"):
            e = species.setdefault(s["name"], {"group": s.get("group"), "photos": 0, "in_focus": 0, "albums": Counter()})
            e["photos"] += 1
            e["in_focus"] += bool(s["in_focus"])
            e["albums"][r["album"]] += 1
        sc = json.loads(r["scenes"] or "[]")
        if sc:
            scenes[sc[0]["name"]] += 1
        a = albums.setdefault(r["album"], {"title": r["album_title"], "n": 0, "cats": Counter(), "species": Counter(),
                                          "scenes": Counter()})
        a["n"] += 1
        a["cats"][r["category"]] += 1
        for s in json.loads(r["species"] or "[]"):
            a["species"][s["name"]] += 1
        if sc:
            a["scenes"][sc[0]["name"]] += 1

    console.print(f"[bold]{n}[/bold] of {total} photos analysed" + (f" in {album}" if album else ""))
    t = Table("what's in the photo", "photos", "share")
    for label, key in [("people are the subject", "people"), ("animals are the subject", "animals"),
                       ("people and animals", "people+animals"), ("no person or animal subject", "scene")]:
        t.add_row(label, str(cats[key]), pct(cats[key]))
    console.print(t)
    t = Table("people", "photos", "share")
    no_people = sum(1 for r in rows if r["people"] == 0)
    for label, k in [("no people at all", no_people), ("people only in the background / out of focus", roles["background"]),
                     ("a person in focus as the subject", roles["subject"])]:
        t.add_row(label, str(k), pct(k))
    animals_only = sum(1 for r in rows if r["animal_role"] == "subject" and r["people"] == 0)
    t.add_row("animals with no people anywhere", str(animals_only), pct(animals_only))
    console.print(t)
    t = Table("species", "group", "photos", "in focus", "top albums")
    for name, e in sorted(species.items(), key=lambda kv: -kv[1]["photos"])[:top]:
        t.add_row(name, e["group"] or "", str(e["photos"]), str(e["in_focus"]),
                  ", ".join(a for a, _ in e["albums"].most_common(3)))
    console.print(t)
    t = Table("main scene", "photos")
    for name, k in scenes.most_common(top):
        t.add_row(name, str(k))
    console.print(t)
    if by_album:
        t = Table("album", "photos", "people", "animals", "scene", "top species", "top scene")
        for slug, a in sorted(albums.items(), reverse=True):
            t.add_row(slug, str(a["n"]), str(a["cats"]["people"] + a["cats"]["people+animals"]),
                      str(a["cats"]["animals"] + a["cats"]["people+animals"]), str(a["cats"]["scene"]),
                      ", ".join(x for x, _ in a["species"].most_common(2)),
                      a["scenes"].most_common(1)[0][0] if a["scenes"] else "")
        console.print(t)
    best_by_album: dict[str, list] = {}
    if best:
        from . import aesthetic

        sc = aesthetic.scores(con)
        for r in con.execute("SELECT id, album, path FROM photos WHERE missing = 0"
                             + (" AND album GLOB ?" if album else ""), (album,) if album else ()):
            if r["id"] in sc:
                best_by_album.setdefault(r["album"], []).append((sc[r["id"]], Path(r["path"]).name))
        t = Table("album", f"top {best} by aesthetic score")
        for slug in sorted(best_by_album, reverse=True):
            top_n = sorted(best_by_album[slug], reverse=True)[:best]
            best_by_album[slug] = [{"file": f, "score": s_} for s_, f in top_n]
            t.add_row(slug, ", ".join(f"{f} {s_:.2f}" for s_, f in top_n))
        console.print(t)
    if json_out:
        json_out.write_text(json.dumps({
            "best_by_album": best_by_album,
            "analysed": n, "indexed": total, "categories": cats, "people_roles": roles,
            "no_people": no_people, "animals_only": animals_only,
            "species": {k: {**v, "albums": dict(v["albums"])} for k, v in species.items()},
            "scenes": dict(scenes),
            "albums": {k: {"title": v["title"], "photos": v["n"], "categories": dict(v["cats"]),
                           "species": dict(v["species"]), "scenes": dict(v["scenes"])} for k, v in albums.items()},
        }, indent=1, default=dict))
        console.print(f"wrote {json_out}")


@app.command()
def inspect(
    photo: Annotated[str, typer.Argument(help="Public id or relative path")],
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Write a JPEG with the detections drawn on it")] = None,
):
    """Show what analysis found in one photo (and optionally draw it)."""
    row = state.con.execute("SELECT * FROM photos WHERE public_id = ? OR path = ?", (photo, photo)).fetchone()
    if row is None:
        fail(f"no photo {photo!r}")
    a = state.con.execute("SELECT * FROM analysis WHERE photo_id = ?", (row["id"],)).fetchone()
    if a is None:
        fail("not analysed yet; run `darkroom analyze` on it")
    console.print(f"[bold]{row['path']}[/bold]  {a['category']}  ·  people {a['people']} "
                  f"({a['people_in_focus']} in focus, role {a['people_role']})  ·  animals {a['animals']} "
                  f"(role {a['animal_role']})  ·  frame sharpness {a['sharpness']}")
    t = Table("kind", "label", "score", "area", "sharp vs frame", "role")
    for d in json.loads(a["detections"]):
        label = d.get("species") and f"{d['species']} ({d['group']}, {d['species_score']:.2f})" or d["label"]
        t.add_row(d["kind"], label, f"{d['score']:.2f}", f"{d['area'] * 100:.1f}%", f"{d['sharp_rel']:.2f}", d["role"])
    console.print(t)
    console.print("scenes: " + ", ".join(f"{s['name']} {s['score']:.2f}" for s in json.loads(a["scenes"] or "[]")))
    if out:
        from . import analyze as an
        console.print(f"wrote {an.draw_overlay(row, a, out)}")


def _run_faces(an, ids: set[int], pending_rows) -> None:
    if pending_rows:
        fail(f"{len(pending_rows)} photo(s) are not analysed yet; run `darkroom analyze` first")
    rows = [r for r in an.face_candidates(state.con) if r["id"] in ids]
    if not rows:
        console.print("no background-people photos left to face-check")
        return
    console.print(f"face-checking {len(rows)} photo(s) without a person as the subject")
    with _progress() as prog:
        task = prog.add_task("face check", total=len(rows))
        try:
            stats = an.check_faces(state.con, state.cfg, rows, on_photo=lambda: prog.advance(task))
        except an.AnalyzeError as e:
            fail(str(e))
    console.print(f"checked {stats['checked']}: {stats['visible']} with a visible face, "
                  f"{stats['checked'] - stats['visible']} with none")
    for path, e in stats["errors"]:
        err.print(f"[red]failed[/red] {path}: {e}")


@app.command()
def stage(
    dest: Annotated[Path, typer.Argument(help="Folder to copy into, e.g. ~/photo-staging")],
    sets: Annotated[Optional[list[str]], typer.Option("--set", help="animals | no-people | background-people (repeatable)")] = None,
    album: AlbumOpt = None,
    jobs: Annotated[int, typer.Option("--jobs", "-j")] = 4,
    dry_run: DryOpt = False,
):
    """Copy photos with no visible people (animals, empty scenes, faceless background people) for upload planning."""
    from . import stage as st

    chosen = tuple(sets or st.SETS)
    bad = [x for x in chosen if x not in st.SETS]
    if bad:
        fail(f"unknown set {bad[0]!r}; choose from {', '.join(st.SETS)}")
    items, skipped = st.plan(state.con, chosen, album)
    by_set = Counter(i["set"] for i in items)
    size = sum(i["row"]["size"] for i in items)
    t = Table("set", "photos", "size")
    for name in st.SETS:
        if by_set[name]:
            t.add_row(name, str(by_set[name]), human_bytes(sum(i["row"]["size"] for i in items if i["set"] == name)))
    t.add_row("[bold]total[/bold]", str(len(items)), human_bytes(size))
    console.print(t)
    for reason, k in sorted(skipped.items(), key=lambda kv: -kv[1]):
        console.print(f"  not staged: {k} — {reason}")
    if dry_run or not items:
        return
    dest = dest.expanduser()
    with _progress() as prog:
        task = prog.add_task("copying", total=len(items))
        stats = st.copy(items, dest, jobs=jobs, on_done=lambda: prog.advance(task))
    csv_path, readme = st.write_index(items, skipped, dest)
    console.print(f"copied {stats['copied']} ({human_bytes(stats['bytes'])}), {stats['skipped']} already there → {dest}")
    console.print(f"index: {csv_path}, summary: {readme}")
    for path, e in stats["errors"]:
        err.print(f"[red]failed[/red] {path}: {e}")


if __name__ == "__main__":
    app()


# --- captions ----------------------------------------------------------------------------------------

captions_app = typer.Typer(no_args_is_help=True, help="Draft captions, review them, and publish only approved ones.")
app.add_typer(captions_app, name="captions")


def _caption_rows(patterns, album, status, include_captioned: bool):
    rows = _selection(patterns, album, status=status, require_filter=False)
    if not include_captioned:
        rows = [r for r in rows if not (r["caption"] or "").strip()]
    return rows


def _ids(con, keys: list[str]) -> list[int]:
    out = []
    for k in keys:
        row = con.execute("SELECT id FROM photos WHERE public_id = ? OR CAST(id AS TEXT) = ?", (k, k)).fetchone()
        if row is None:
            fail(f"unknown photo {k!r}")
        out.append(row["id"])
    return out


@captions_app.command("draft")
def captions_draft(
    patterns: PatternsArg = None, album: AlbumOpt = None,
    status: Annotated[str, typer.Option("--status", "-s", help="new | picked | rejected")] = "picked",
    include_captioned: Annotated[bool, typer.Option("--include-captioned", help="Also draft for photos that already "
                                                    "have a caption (it stays live until you approve the draft)")] = False,
    redraft: Annotated[bool, typer.Option("--redraft", help="Replace existing drafts (never approved ones)")] = False,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1)] = 50,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show the facts and rules, call nothing")] = False,
    out: Annotated[Optional[Path], typer.Option("--out", "-o", help="Write this run to a JSONL file instead of "
                                                "the drafts (to compare models on the same photos)")] = None,
    url: Annotated[Optional[str], typer.Option("--url", help="Override [captions] url for this run")] = None,
    model: Annotated[Optional[str], typer.Option("--model", help="Override [captions] model for this run")] = None,
    extra: Annotated[Optional[str], typer.Option("--extra", help='Extra request fields as JSON, e.g. '
                                                 '\'{"reasoning_effort": "low"}\'')] = None,
    compare: Annotated[bool, typer.Option("--compare", help="Store this run as candidates to pick from on the "
                                          "review screen (darkroom captions review), next to other runs")] = False
):
    """Draft captions with the [captions] backend. Drafts are stored, never published, until approved.

    \b
    darkroom captions draft --album 2024-yosemite
    darkroom captions review          # then approve on the review screen
    """
    from . import captions as cap

    con, cfg = state.con, state.cfg
    if url:
        cfg["captions"]["url"] = url
    if model:
        cfg["captions"]["model"] = model
    if extra:
        try:
            cfg["captions"]["extra"] = {**cfg["captions"]["extra"], **json.loads(extra)}
        except (ValueError, TypeError):
            fail("--extra must be a JSON object")
    rows = _caption_rows(patterns, album, status, include_captioned)
    if out and compare:
        fail("--out and --compare are two different places for a run; pick one")
    have = {} if (out or compare) else cap.drafts(con)
    rows = [r for r in rows if r["id"] not in have or (redraft and have[r["id"]]["status"] != "approved")][:limit]
    if not rows:
        fail("nothing to caption (photos with a caption or a draft are skipped; see --include-captioned, --redraft)")
    try:
        rule_text = cap.rules(cfg)
    except cap.CaptionError as e:
        fail(str(e))
    found = curate.analysis_by_photo(con)
    if dry_run:
        console.print(rule_text)
        for r in rows[:5]:
            console.print(r["path"], cap.facts(r, cfg, found.get(r["id"])))
        console.print(f"would draft {len(rows)} caption(s) with {cfg['captions']['backend']}")
        return
    if cfg["captions"]["backend"] != "openai":
        fail("the only built-in backend is openai; or use `darkroom captions export` and `import`")
    ok = bad = 0
    sink = open(out, "w") if out else None
    with _progress() as prog:
        task = prog.add_task("drafting", total=len(rows))
        for r in rows:
            try:
                t0 = time.monotonic()
                text = cap.openai_draft(cfg, r, cap.facts(r, cfg, found.get(r["id"])), rule_text)
                if compare:
                    cap.add_candidate(con, cfg, r["id"], cfg["captions"]["model"] or "model", text,
                                      round(time.monotonic() - t0, 2))
                elif sink:
                    sink.write(json.dumps({"id": r["id"], "public_id": r["public_id"], "caption": text,
                                           "model": cfg["captions"]["model"], "lint": cap.lint(text, cfg),
                                           "seconds": round(time.monotonic() - t0, 2)}, ensure_ascii=False) + "\n")
                    sink.flush()
                else:
                    cap.save(con, cfg, r["id"], text, "openai:" + cfg["captions"]["model"], replace=redraft)
                ok += 1
            except cap.CaptionError as e:
                bad += 1
                err.print(f"[red]failed[/red] {r['path']}: {e}")
                if bad >= 3 and ok == 0:
                    fail("the backend failed three times in a row; stopping")
            prog.advance(task)
    if sink:
        sink.close()
        console.print(f"wrote {ok} caption(s) to {out}" + (f", {bad} failed" if bad else ""))
        return
    if compare:
        console.print(f"stored {ok} candidate(s) from {cfg['captions']['model'] or 'model'}"
                      + (f", {bad} failed" if bad else "") + "; pick on darkroom captions review")
        return
    flagged = sum(1 for d in cap.drafts(con, "draft").values() if json.loads(d["lint"] or "[]"))
    console.print(f"drafted {ok} caption(s)" + (f", {bad} failed" if bad else "")
                  + (f"; {flagged} draft(s) need a look (darkroom captions lint)" if flagged else ""))


@captions_app.command("export")
def captions_export(
    out: Annotated[Path, typer.Argument(help="Folder for the prompt pack")],
    patterns: PatternsArg = None, album: AlbumOpt = None,
    status: Annotated[str, typer.Option("--status", "-s")] = "picked",
    include_captioned: Annotated[bool, typer.Option("--include-captioned")] = False,
):
    """Write a prompt pack (small metadata-free images, facts, rules) to caption elsewhere."""
    from . import captions as cap

    rows = _caption_rows(patterns, album, status, include_captioned)
    if not rows:
        fail("nothing to export")
    try:
        n = cap.export_pack(state.cfg, rows, curate.analysis_by_photo(state.con), out)
    except cap.CaptionError as e:
        fail(str(e))
    console.print(f"wrote {n} photo(s) to {out}; fill in \"caption\" in photos.jsonl, then: darkroom captions import "
                  f"{out / 'photos.jsonl'}")


@captions_app.command("import")
def captions_import(
    path: Annotated[Path, typer.Argument(help='JSONL of {"id": ..., "caption": ...} (photo id or public id)')],
    replace: Annotated[bool, typer.Option("--replace", help="Replace existing drafts (never approved ones)")] = False,
):
    """Read captions written elsewhere in as drafts."""
    from . import captions as cap

    con, cfg = state.con, state.cfg
    try:
        items = cap.read_import(con, path)
    except (cap.CaptionError, OSError) as e:
        fail(str(e))
    saved = sum(cap.save(con, cfg, pid, text, f"import:{path.name}", replace=replace) for pid, text in items)
    console.print(f"imported {saved} draft(s)" + (f", kept {len(items) - saved} existing (use --replace)"
                                                    if saved < len(items) else ""))


@captions_app.command("list")
def captions_list(status: Annotated[Optional[str], typer.Option("--status", "-s", help="draft | approved | rejected")] = "draft",
                  limit: Annotated[int, typer.Option("--limit", "-n")] = 50):
    """List caption drafts with any lint problems."""
    from . import captions as cap

    con = state.con
    rows = cap.drafts(con, status)
    t = Table("id", "photo", "status", "caption", "lint")
    for pid, d in list(rows.items())[:limit]:
        p = con.execute("SELECT public_id, path FROM photos WHERE id = ?", (pid,)).fetchone()
        t.add_row(str(pid), p["public_id"] or Path(p["path"]).name, d["status"], d["text"],
                  ", ".join(json.loads(d["lint"] or "[]")))
    console.print(t)
    if len(rows) > limit:
        console.print(f"… {len(rows) - limit} more (use --limit)")


@captions_app.command("lint")
def captions_lint():
    """Re-check every open draft against the rules (after changing [captions] banned, for example)."""
    from . import captions as cap

    con, cfg = state.con, state.cfg
    bad = 0
    for pid, d in cap.drafts(con, "draft").items():
        problems = cap.lint(d["text"], cfg)
        con.execute("UPDATE caption_drafts SET lint = ? WHERE photo_id = ?", (json.dumps(problems), pid))
        if problems:
            bad += 1
            console.print(f"{pid}: {', '.join(problems)}  [dim]{d['text']}[/dim]")
    con.commit()
    console.print(f"{bad} draft(s) need a look")


@captions_app.command("approve")
def captions_approve(
    photos: Annotated[Optional[list[str]], typer.Argument(help="Photo ids or public ids")] = None,
    all_clean: Annotated[bool, typer.Option("--all-clean", help="Approve every open draft that passes lint")] = False,
    force: Annotated[bool, typer.Option("--force", help="Approve even if lint finds problems")] = False,
):
    """Make drafts the published captions (they go live on the next push)."""
    from . import captions as cap

    con, cfg = state.con, state.cfg
    if all_clean:
        ids = [pid for pid, d in cap.drafts(con, "draft").items() if not cap.lint(d["text"], cfg)]
    elif photos:
        ids = _ids(con, photos)
    else:
        fail("name photos, or use --all-clean")
    done = 0
    for pid in ids:
        try:
            cap.approve(con, cfg, pid, force=force)
            done += 1
        except cap.CaptionError as e:
            err.print(f"[yellow]skipped[/yellow] {e}")
    console.print(f"approved {done} caption(s); publish them with: darkroom push --yes")


@captions_app.command("reject")
def captions_reject(photos: Annotated[list[str], typer.Argument(help="Photo ids or public ids")]):
    """Drop drafts. Published captions stay as they are."""
    from . import captions as cap

    con = state.con
    for pid in _ids(con, photos):
        try:
            cap.reject(con, pid)
        except cap.CaptionError as e:
            err.print(f"[yellow]skipped[/yellow] {e}")
    console.print("done")


@captions_app.command("compare")
def captions_compare(
    runs: Annotated[list[Path], typer.Argument(help="Run files from `captions draft --out` (or any JSONL with id "
                                                    "and caption)")],
    name: Annotated[Optional[str], typer.Option("--name", help="Source name for a single file (default: the "
                                                               "line's model, else the file name)")] = None,
    with_drafts: Annotated[bool, typer.Option("--with-drafts/--no-drafts",
                                              help="Offer open drafts as a candidate too")] = True,
):
    """Load caption runs as candidates to compare side by side on the review screen (blind, A/B/C).

    \b
    darkroom captions draft --out model-a.jsonl --url … --model a
    darkroom captions draft --out model-b.jsonl --url … --model b
    darkroom captions compare model-a.jsonl model-b.jsonl
    darkroom captions review          # pick one per photo, edit, approve
    """
    from . import captions as cap

    con, cfg = state.con, state.cfg
    if name and len(runs) > 1:
        fail("--name works with one file at a time")
    total = 0
    for f in runs:
        if not f.exists():
            fail(f"no such file: {f}")
        try:
            items = cap.read_run(con, f, name)
        except (cap.CaptionError, ValueError, KeyError) as e:
            fail(f"{f}: {e}")
        for pid, text, source, secs in items:
            cap.add_candidate(con, cfg, pid, source, text, secs)
        total += len(items)
        console.print(f"{f.name}: {len(items)} candidate(s) as {sorted({x[2] for x in items})}")
    if with_drafts:
        n = 0
        for pid, d in cap.drafts(con, "draft").items():
            if con.execute("SELECT 1 FROM caption_candidates WHERE photo_id = ?", (pid,)).fetchone():
                cap.add_candidate(con, cfg, pid, d["source"] or "draft", d["text"])
                n += 1
        if n:
            console.print(f"open drafts: {n} candidate(s)")
    con.commit()
    console.print(f"{total} candidate(s) loaded; darkroom captions review to pick")


@captions_app.command("review")
def captions_review(
    round_name: Annotated[Optional[str], typer.Option("--round", "-r")] = None,
    host: Annotated[str, typer.Option(help="Address to listen on; keep it private")] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8790,
    jobs: Annotated[Optional[int], typer.Option("--jobs", "-j")] = None,
):
    """Open the review screen on every photo with an open caption draft or candidates, to pick, edit and approve."""
    from . import captions as cap

    approved = {i for i, d in cap.drafts(state.con).items() if d["status"] == "approved"}
    open_ids = list(dict.fromkeys(list(cap.drafts(state.con, "draft"))
                                  + [i for i in cap.candidates(state.con) if i not in approved]))
    if not open_ids:
        fail("no open caption drafts or candidates (darkroom captions draft / compare, or import some)")
    keys = [r["public_id"] or str(r["id"]) for r in state.con.execute(
        f"SELECT id, public_id FROM photos WHERE id IN ({','.join('?' * len(open_ids))})", open_ids)]
    review(patterns=keys, preset="captions", round_name=round_name or f"captions-{db.now()[:10]}",
           album=None, category=None, people=None, species=None, scene=None, best_of_group=False, min_score=None,
           include_decided=True, allow_people=True, no_analyze=True, serve=True, allow_publish=False, list_=False,
           max_photos=max(300, len(keys)), jobs=jobs, host=host, port=port)


# --- tags --------------------------------------------------------------------------------------------

tags_app = typer.Typer(no_args_is_help=True, help="Tag photos from a fixed list (macro, animals, water...), "
                                                   "review the suggestions, and publish only approved ones.")
app.add_typer(tags_app, name="tags")


@tags_app.command("vocab")
def tags_vocab():
    """The tag list ([tags] vocabulary) and how many picked photos carry each tag."""
    from . import tags as tg

    con, cfg = state.con, state.cfg
    n = tg.counts(con, cfg)
    t = Table("tag", "label", "implies", "photos")
    for k, label in tg.vocabulary(cfg).items():
        t.add_row(k, label, ", ".join(cfg["tags"]["implies"].get(k, [])), str(n[k]))
    console.print(t)


@tags_app.command("suggest")
def tags_suggest(
    patterns: PatternsArg = None, album: AlbumOpt = None,
    status: Annotated[str, typer.Option("--status", "-s", help="new | picked | rejected")] = "picked",
    vision: Annotated[bool, typer.Option("--vision/--rules-only", help="Ask the vision model too (default), or use "
                                         "only rules from metadata and analysis")] = True,
    include_tagged: Annotated[bool, typer.Option("--include-tagged", help="Also suggest for photos that already "
                                                 "have published tags")] = False,
    redo: Annotated[bool, typer.Option("--redo", help="Replace open suggestions (never approved ones)")] = False,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1)] = 100000,
    jobs: Annotated[int, typer.Option("--jobs", "-j", min=1, help="Vision requests at once")] = 8,
    url: Annotated[Optional[str], typer.Option("--url", help="Override [tags] url for this run")] = None,
    model: Annotated[Optional[str], typer.Option("--model", help="Override [tags] model for this run")] = None,
    extra: Annotated[Optional[str], typer.Option("--extra", help='Extra request fields as JSON')] = None,
):
    """Suggest tags. Suggestions are stored, never published, until approved.

    \b
    darkroom tags suggest --rules-only        # no model needed
    darkroom tags suggest --url http://127.0.0.1:8000/v1 --model my-vlm
    darkroom tags review                      # then check them on the review screen
    """
    from concurrent.futures import ThreadPoolExecutor

    from . import tags as tg

    con, cfg = state.con, state.cfg
    if url:
        cfg["tags"]["url"] = url
    if model:
        cfg["tags"]["model"] = model
    if extra:
        try:
            cfg["tags"]["extra"] = {**cfg["tags"]["extra"], **json.loads(extra)}
        except (ValueError, TypeError):
            fail("--extra must be a JSON object")
    rows = _selection(patterns, album, status=status, require_filter=False)
    if not include_tagged:
        rows = [r for r in rows if not tg.published(r)]
    have = tg.drafts(con)
    rows = [r for r in rows if r["id"] not in have or (redo and have[r["id"]]["status"] != "approved")][:limit]
    if not rows:
        fail("nothing to tag (photos with tags or a suggestion are skipped; see --include-tagged, --redo)")
    found = curate.analysis_by_photo(con)

    def one(r):
        try:
            return r, tg.suggest(cfg, r, found.get(r["id"]), vision), None
        except tg.TagError as e:
            return r, None, str(e)

    ok = bad = 0
    with _progress() as prog, ThreadPoolExecutor(jobs if vision else 1) as ex:
        task = prog.add_task("tagging", total=len(rows))
        for r, res, e in ex.map(one, rows):
            if res is None:
                bad += 1
                err.print(f"[yellow]{r['id']}[/yellow] {e}")
                if bad >= 5 and not ok:
                    fail("the vision backend keeps failing; check [tags] url/model, or use --rules-only")
            else:
                tg.save(con, r["id"], res[0], res[1], replace=redo)
                ok += 1
            prog.advance(task)
    console.print(f"suggested tags for {ok} photo(s)" + (f", {bad} failed" if bad else "")
                  + "; check them with: darkroom tags review")


@tags_app.command("list")
def tags_list(status: Annotated[Optional[str], typer.Option("--status", "-s", help="draft | approved | rejected")] = "draft",
              tag: Annotated[Optional[str], typer.Option("--tag", "-t", help="Only suggestions with this tag")] = None,
              limit: Annotated[int, typer.Option("--limit", "-n")] = 50):
    """List tag suggestions."""
    from . import tags as tg

    con = state.con
    rows = [(pid, d) for pid, d in tg.drafts(con, status).items() if not tag or tag in json.loads(d["tags"])]
    t = Table("id", "photo", "status", "tags", "source")
    for pid, d in rows[:limit]:
        p = con.execute("SELECT public_id, path FROM photos WHERE id = ?", (pid,)).fetchone()
        t.add_row(str(pid), p["public_id"] or Path(p["path"]).name, d["status"], ", ".join(json.loads(d["tags"])),
                  d["source"] or "")
    console.print(t)
    if len(rows) > limit:
        console.print(f"… {len(rows) - limit} more (use --limit)")


@tags_app.command("approve")
def tags_approve(
    photos: Annotated[Optional[list[str]], typer.Argument(help="Photo ids or public ids")] = None,
    all_open: Annotated[bool, typer.Option("--all", help="Approve every open suggestion")] = False,
):
    """Make suggestions the published tags (they go live on the next push)."""
    from . import tags as tg

    con, cfg = state.con, state.cfg
    if all_open:
        ids = list(tg.drafts(con, "draft"))
    elif photos:
        ids = _ids(con, photos)
    else:
        fail("name photos, or use --all")
    done = 0
    for pid in ids:
        try:
            tg.approve(con, cfg, pid)
            done += 1
        except tg.TagError as e:
            err.print(f"[yellow]skipped[/yellow] {e}")
    console.print(f"approved tags for {done} photo(s); publish them with: darkroom push --yes")


@tags_app.command("set")
def tags_set(
    photo: Annotated[str, typer.Argument(help="Photo id or public id")],
    tags: Annotated[str, typer.Argument(help="Comma-separated tags (slugs or labels); empty clears them")],
):
    """Set a photo's published tags directly."""
    from . import tags as tg

    con, cfg = state.con, state.cfg
    pid = _ids(con, [photo])[0]
    try:
        out = tg.approve(con, cfg, pid, [t for t in tags.split(",") if t.strip()])
    except tg.TagError as e:
        fail(str(e))
    console.print(f"{photo}: {', '.join(out) or '(no tags)'}")


@tags_app.command("reject")
def tags_reject(photos: Annotated[list[str], typer.Argument(help="Photo ids or public ids")]):
    """Drop suggestions. Published tags stay as they are."""
    from . import tags as tg

    con = state.con
    for pid in _ids(con, photos):
        try:
            tg.reject(con, pid)
        except tg.TagError as e:
            err.print(f"[yellow]skipped[/yellow] {e}")
    console.print("done")


@tags_app.command("review")
def tags_review(
    round_name: Annotated[Optional[str], typer.Option("--round", "-r")] = None,
    host: Annotated[str, typer.Option(help="Address to listen on; keep it private")] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8790,
    jobs: Annotated[Optional[int], typer.Option("--jobs", "-j")] = None,
):
    """Open the review screen on every photo with an open tag suggestion, to fix and approve them."""
    from . import tags as tg

    open_ids = list(tg.drafts(state.con, "draft"))
    if not open_ids:
        fail("no open tag suggestions (darkroom tags suggest)")
    keys = [r["public_id"] or str(r["id"]) for r in state.con.execute(
        f"SELECT id, public_id FROM photos WHERE id IN ({','.join('?' * len(open_ids))})", open_ids)]
    review(patterns=keys, preset="tags", round_name=round_name or f"tags-{db.now()[:10]}",
           album=None, category=None, people=None, species=None, scene=None, best_of_group=False, min_score=None,
           include_decided=True, allow_people=True, no_analyze=True, serve=True, allow_publish=False, list_=False,
           max_photos=max(300, len(keys)), jobs=jobs, host=host, port=port)
