<p align="center">
  <img src="docs/assets/banner.svg" alt="darkroom: from a private photo archive to a public, downloadable library" width="100%">
</p>

<p align="center">
  <a href="https://github.com/techeretic/darkroom/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/techeretic/darkroom/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white">
  <img alt="uv" src="https://img.shields.io/badge/packaged%20with-uv-DE5FE9?logo=uv&logoColor=white">
  <img alt="libvips" src="https://img.shields.io/badge/libvips-8.15%2B-F59E0B">
  <img alt="Cloudflare R2" src="https://img.shields.io/badge/images-Cloudflare%20R2-F38020?logo=cloudflare&logoColor=white">
  <img alt="PyTorch (optional)" src="https://img.shields.io/badge/analysis-PyTorch-EE4C2C?logo=pytorch&logoColor=white">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-8B5CF6">
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-22C55E"></a>
</p>

<p align="center">
  <a href="#-quick-start">Quick start</a> ·
  <a href="#-how-it-works">How it works</a> ·
  <a href="#-workflow">Workflow</a> ·
  <a href="#-privacy-and-safety">Privacy</a> ·
  <a href="#-the-manifest">Manifest</a> ·
  <a href="docs/DECISIONS.md">Decisions</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="https://darkroom.prathamesh.dev">Project page</a>
</p>

---

**darkroom** is a command-line tool for photographers who keep their edited photos on a NAS or local
disk and want to show the best of them on a static website. It works out what is in every photo,
helps you shortlist, renders every size a modern gallery needs, strips private metadata, uploads to
**Cloudflare R2**, and writes a small JSON manifest that any static site generator (Astro, Hugo,
Eleventy…) can turn into pages.

| | |
|---|---|
| 🔎 **Index** | Scans `<year>/<event>/` export folders read-only and imports Lightroom Classic picks, ratings, keywords and collections. |
| 🧠 **Understand** | Finds people (in focus or background), animals by species, scene types and visible faces, all on your own GPU. |
| 🎞️ **Cull** | Groups bursts, near-duplicates, re-exports and copies, suggests the best frame of each, and ranks every photo with an aesthetic score. No GPU, seconds. |
| ✅ **Shortlist** | Filters such as `--people hidden --species bird --best-of-group --min-score 6`, with a people guard that holds back portraits. |
| 👀 **Review** | One command opens a private review screen for a round: keep or skip with a key, see why each photo was chosen, publish your keeps behind a confirm. |
| ✍️ **Caption** | Drafts captions in your own voice from the photo and its EXIF with any OpenAI-compatible model, lints them, and lets several models compete blind. Nothing goes live until you approve it. |
| 🖼️ **Render** | AVIF + WebP from 480 to 3840 px, 4K/ultrawide/phone wallpapers, share cards and a scrubbed full-size original. |
| ☁️ **Publish** | Content-addressed uploads to R2 that are cached forever, plus `photos.json` for your site. |

## 🎯 Goals

<table>
<tr><th>✅ darkroom will</th><th>❌ darkroom won't</th></tr>
<tr><td valign="top">

1. **Never leak.** No GPS, serials, edit history, folder names or recognisable people unless you decide otherwise. Checks **fail** the build rather than warn.
2. **Never touch the originals.** Sources and catalogs are only read.
3. **Make downloads first-class.** Wallpapers and full-size originals in one click, with no egress bill.
4. **Stay out of the site's way.** It produces images and a manifest, nothing more.
5. **Run on your hardware.** No photo leaves the machine until you push it.

</td><td valign="top">

- Edit photos or replace Lightroom: it starts from finished exports.
- Build the website or theme: that's a separate repo reading `photos.json`.
- Back up or sync the archive.
- Recognise *who* is in a photo. It only detects *that* a face is visible.

</td></tr>
</table>

> [!NOTE]
> **Status: alpha (0.1).** Working end to end on a real archive: scan, Lightroom import, analysis,
> face check, staging, burst grouping, aesthetic score, preview gallery, review rounds (with
> publishing from the review screen), pick, build, manifest and push to R2. Coming next: editing
> titles, captions and focal points on the review screen.

## 🧭 How it works

```mermaid
flowchart LR
    subgraph local["🏠  Your machine (nothing leaves until push)"]
        direction LR
        ARC[("📁 Photo archive<br/><i>read-only</i>")]
        CAT["📒 Lightroom catalogs<br/><i>temp copy</i>"]
        DB[("🗃️ SQLite index")]
        AN["🧠 analyze<br/>people · animals · faces"]
        CU["🎞️ groups · scores<br/>bursts · aesthetics"]
        RV["👀 review<br/>keep · skip"]
        PK["✅ pick"]
        CP["✍️ captions<br/>draft · compare · approve"]
        BU["🖼️ build<br/>sizes · wallpapers · scrub"]
        MF["📄 manifest"]
        ST["📦 stage<br/>planning copies"]
    end
    subgraph web["☁️  Published"]
        R2[("Cloudflare R2<br/>img.example.com")]
        SITE["🌐 Static site<br/>GitHub Pages"]
    end
    ARC -- scan --> DB
    CAT -. picks & ratings .-> DB
    DB <--> AN
    DB --> CU --> RV --> PK --> BU -- push --> R2
    PK --> CP --> MF
    BU --> MF -- photos.json --> SITE
    DB -.-> ST
    R2 -- images --> SITE

    classDef src fill:#fde68a,stroke:#d97706,color:#1f2937
    classDef store fill:#bae6fd,stroke:#0284c7,color:#0f172a
    classDef step fill:#ddd6fe,stroke:#7c3aed,color:#1e1b4b
    classDef pub fill:#bbf7d0,stroke:#16a34a,color:#052e16
    classDef side fill:#e5e7eb,stroke:#6b7280,color:#111827
    class ARC,CAT src
    class DB store
    class AN,CU,RV,PK,BU,MF,CP step
    class R2,SITE pub
    class ST side
```

## 🚀 Quick start

**1. Install the system tools**

```bash
# Debian / Ubuntu
sudo apt install libvips-dev libvips-tools libimage-exiftool-perl python3-dev
# macOS
brew install vips exiftool
```

**2. Install darkroom**

```bash
git clone https://github.com/techeretic/darkroom && cd darkroom
uv sync                     # core
uv sync --extra analyze     # + content analysis (PyTorch, transformers, OpenCV)
uv run darkroom init        # writes ~/.config/darkroom/darkroom.toml
```

**3. Configure.** Set at least `[sources] roots`, `[privacy] artist` / `copyright` and `[r2]`. Every
key is documented in [`darkroom.example.toml`](darkroom.example.toml).

> [!TIP]
> Unknown config keys are an error, so a typo never passes silently. Use `-c path/to/darkroom.toml`
> to keep several configs.

<details>
<summary><b>Requirements</b></summary>

| Need | For |
|---|---|
| Linux or macOS, Python ≥ 3.12, [uv](https://docs.astral.sh/uv/) | everything |
| libvips ≥ 8.15 with AVIF (libheif + an AV1 encoder), exiftool | `build`, `scan` |
| NVIDIA GPU with ~4 GB of free VRAM (CPU works, slowly); ~3 GB of wheels and ~2.5 GB of weights on first run | `analyze` |
| A Cloudflare R2 bucket and an API token scoped to it | `push` |

</details>

## 🔧 Workflow

The examples assume `uv run` or an activated venv.

### 1 · Index

```bash
darkroom scan                  # walk the roots and import Lightroom metadata
darkroom albums --year 2025    # albums with file / picked / built counts
darkroom ls -a 2025-alaska     # photos in one album
darkroom status                # counts per stage
```

Folders become albums: `2025/2025-07-01_Alaska` becomes album **`2025-alaska`**, titled *Alaska*
(override titles with `[albums.overrides]`, by folder or, for a stray photo, by file). Rescans take seconds, and files that vanish are marked
missing, never forgotten.

### 2 · Analyse <sub>(optional, GPU)</sub>

```bash
darkroom analyze               # ~0.15 s per photo on a recent GPU
darkroom analyze --faces       # full-resolution face check
darkroom report --albums       # what's in the archive, per album
darkroom inspect <id> -o check.jpg   # draw the detections (green = subject, orange = background)
```

| Recorded | How |
|---|---|
| 🧍 **People**: in focus? subject? | RT-DETR boxes; Laplacian energy per 32 px tile compared with the sharpest part of the frame; size rules. Anyone filling ≥ 10 % of the frame is always a subject. |
| 🦅 **Animals** and **species** | OWLv2 open-vocabulary boxes ("a bird", "an insect", "a sea creature"…) plus COCO animals; CLIP names each crop from about 250 species. Crops closer to a flower, rock or statue are dropped. |
| 🏷️ **Category** | `people` · `animals` · `people+animals` · `scene` |
| 🌅 **Scenes** | CLIP zero-shot, top 3 of about 50 tags (sunset, waterfall, night sky…) |
| 🙂 **Visible faces** | YuNet over the whole frame plus each person cropped from the full-size original; ≥ 32 px counts as recognisable |
| 🧬 **Embedding** | CLIP vector, kept for duplicate grouping, the aesthetic score and (later) text search |

The GPU is assumed to be **shared**: analysis enforces `max_vram_gb` (default 4) and refuses to
start if that much isn't free. Results are versioned, so improving the rules only re-runs what
changed, and `analyze --rescore` re-applies them without reading any images. Add your own
vocabulary with `[analyze] species_extra` and `scenes_extra`.

### 3 · Cull <sub>(no GPU, seconds)</sub>

Built only from what `analyze` stored, so it needs no GPU and no model download.

```bash
darkroom groups                          # how far collapsing groups shrinks each staging set
darkroom groups --set animals --sheets ~/review/groups   # one contact sheet per group, keeper marked
darkroom ls --sort score -n 24 --sheet top.jpg           # best 24 by aesthetic score, as a contact sheet
darkroom report --best 5                 # five highest-scoring photos of every album
```

| Group | Rule |
|---|---|
| 📸 **versions** | exports of one camera frame (`DSC01234.jpg`, `DSC01234-Enhanced-NR.jpg`, `DSC01234-HDR-2.jpg`) or one raw, taken within 60 s |
| ⚡ **burst** | same camera, ≤ 30 s apart, CLIP similarity ≥ 0.92 |
| 🪞 **near-dup** | CLIP similarity ≥ 0.96, whenever taken |
| 📂 **copy** | the same export saved into two album folders (same name, camera and second); the larger album keeps the original |

Burst and near-dup pairs must also share an orientation and a **layout**: 32 × 32 greyscale
thumbnails, brightness-normalised, correlating ≥ 0.75. CLIP alone calls every frame in a slot
canyon a duplicate; the layout check is what tells two compositions apart. Groups use complete
linkage (every member matches every other), so a slow pan never chains into one giant group.
Layouts are read once (about 0.2 s a photo) and cached.

The **suggested keeper** is the highest-scoring frame among those whose subject is at least 85 % as
sharp as the group's sharpest; a frame you already picked always wins. The **aesthetic score** is
the LAION aesthetic predictor on the stored CLIP embedding: roughly 1–10, most photos 4.5–6.5.
Both are suggestions. Nothing is rejected automatically. Thresholds live in `[cull]`.

### 4 · Shortlist

Filters combine on `ls`, `pick`, `reject` and `unpick` (`--best-of-group` and `--min-score` on
`ls` and `pick`):

```bash
darkroom ls   --people none --scene sunset
darkroom ls   --category animals --species bird     # a species, or a group: bird, mammal, insect, sea life…
darkroom pick -a 2025-alaska --lr-pick              # also --lr-rating 4, --lr-collection, --lr-keyword
darkroom pick --people hidden                       # no recognisable person anywhere
darkroom pick --people hidden --best-of-group --min-score 6   # one frame per burst, best-looking only
darkroom pick "2025/*Alaska/DSC0*"                  # path globs or public ids
darkroom reject <id-or-glob>
darkroom unpick <id-or-glob>
darkroom set  <id> --title "Fog over the ridge" --alt "…" --tags fog,coast --focus 0.3,0.6
```

| `--people` | Meaning |
|---|---|
| `none` | no person detected |
| `background` | people present, none of them the subject |
| `subject` | a person is the subject |
| `any` | at least one person |
| `hidden` | no person as subject **and** a clean face check (needs `analyze --faces`) |

Picking gives a photo a permanent 6-character public id (`/p/7k2qmx`) that survives re-edits.

> [!IMPORTANT]
> **People guard:** `pick` holds back any photo whose subject is a person unless you add
> `--allow-people`, and `status` warns if one is already picked.

<details>
<summary><b>📦 Staging: copy safe candidates somewhere to browse or plan</b></summary>

```bash
darkroom stage ~/photo-staging --dry-run   # counts and sizes per set
darkroom stage ~/photo-staging             # copy (idempotent)
```

```text
photo-staging/
├── animals/<album>/…            no people; an animal is the subject
├── no-people/<album>/…          landscapes, cities, flowers…
├── background-people/<album>/…  only small or out-of-focus people, no visible face
├── staging.csv                  one row per photo, with species and scenes
└── README.md                    rules, totals, top species, albums
```

⚠️ **Staged files are plain copies that still carry GPS and other private metadata.** Never upload
from staging; publish through `build` and `push`.

</details>

#### 🗂️ Review rounds: one command from archive to decisions

`review` does the whole loop in one go:
1. Runs whatever analysis the selection still needs, including the face check for `--people hidden`.
2. Selects the photos with a preset or the usual filters. By default only **undecided** photos are included, so each round is new work.
3. Renders them with the publish pipeline and opens a review screen.

Each round has a name and its own gallery, so starting a new one never replaces a screen someone is
still working through. Decisions are saved as you make them.

<p align="center">
  <img src="docs/assets/review-grid.jpg" alt="The review screen: a justified grid of photos with aesthetic scores, Kept and Skipped badges, filters and a Publish button" width="100%">
  <br><sub>The review screen: best first, with the score on each photo. Kept and Skipped badges show decisions as you make them.
  Screenshot photos © Prathamesh Shetye, <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>.</sub>
</p>

```bash
darkroom review --preset animals                    # new round: undecided animal photos
darkroom review --preset best --host 192.168.1.50   # serve to your LAN only
darkroom review --round animals-2026-12-14          # re-open a round; decisions intact
darkroom review --list                              # rounds with kept / skipped / undecided counts
darkroom review --species owl --people hidden --round owls   # any filters work; name the round yourself
```

| Preset | Selects |
|---|---|
| `best` | no visible people, best frame of each burst, aesthetic score ≥ 6.0 |
| `animals` | animals with no visible people, best frame of each burst |
| `landscapes` | no people or animals, a landscape-type scene, best frame of each burst, score ≥ 5.8 |
| `no-people` | anything with no visible people, best frame of each burst |

Add your own under `[review.presets]` in the config (e.g. `sunsets = { scene = "sunset|sunrise", people = "hidden" }`).
`--scene` accepts `a|b` for any of several scenes.

A round renders every photo in full, so it is capped at `--max-photos` (300), keeping the best scores. On
the screen, each photo lists **why it is there**: species, scenes, people verdict, score, burst keeper.
Anything worth a second look gets an orange **check** badge, such as people with visible faces or faces that
weren't checked.

<p align="center">
  <img src="docs/assets/review-viewer.jpg" alt="The full-screen viewer with Keep and Skip buttons, the photo's live caption in an editable box, and chips explaining why the photo was selected" width="100%">
  <br><sub>Full screen: <kbd>K</kbd> keep, <kbd>X</kbd> skip, <kbd>←</kbd> <kbd>→</kbd> browse. The caption box edits the photo's caption in place; the chips along the bottom say why the photo is in the round.</sub>
</p>

**Publishing from the screen** is off unless you start with `--allow-publish`. When it's on, the screen
gets a **Publish my keeps…** button. The publish happens in two steps:
1. **Check what would change.** This renders any picks not rendered yet, refuses if a picked photo has a
   person as the subject, compares with the bucket and shows the counts. Nothing changes online.
2. **Publish now**, behind a confirm. This uploads, sends the manifest last, and deletes objects that no
   pick uses any more. That includes photos you skipped that were online.

<p align="center">
  <img src="docs/assets/review-publish.jpg" alt="The publish dialog: photos on the site after publishing, files to upload and files to delete, with Close and Publish now buttons" width="80%">
  <br><sub>The dry-run summary that comes before anything is uploaded (example numbers).</sub>
</p>

The summary can only be published once; if anything changes, check again. The R2 keys come from the
environment, the same as `push`.

#### 👀 Preview before you pick

`preview` renders candidates with the exact publish pipeline (web sizes, wallpapers, scrubbed
original) into a private gallery. It picks nothing and uploads nothing; the people guard applies. It uses the same screen as
`review` (above), without rounds.

```bash
darkroom preview --people hidden --best-of-group --min-score 6            # build the gallery
darkroom preview --people hidden --best-of-group --min-score 6 --serve    # …and browse it
darkroom preview --no-build --host 192.168.1.50 --port 8790               # serve to your LAN only
```

In the viewer, <kbd>←</kbd> <kbd>→</kbd> browse, <kbd>K</kbd> keeps (picks), <kbd>X</kbd> skips
(rejects), <kbd>U</kbd> returns a photo to undecided and <kbd>F</kbd> loads the full-size original.

**Repeats.** Once a set is published, the same scene often turns up more than once: a second sunset at
the same pier, a later visit to the same viewpoint. `darkroom preview --repeats` groups picked photos
that match in both content (CLIP similarity ≥ `[cull] repeat_sim`, 0.88) and composition (layout ≥
`repeat_layout`, 0.60), within one album. The gallery then shows each group side by side with a
suggested keeper. **Keep only this**, **Keep all**, or toggle each photo. Removing a photo rejects
it; `push --prune` then takes it off the bucket. Photos that are already published are not rendered
again: their publish renders are hard-linked into the gallery.

```bash
darkroom preview --repeats && darkroom preview --no-build --host 192.168.1.50   # review repeats on the LAN
```

> [!WARNING]
> The preview and review servers have no login. Keep them on `localhost` or a private network address;
> never expose them to the internet. With `--allow-publish`, anyone who can reach the screen can publish.

### 4½ · Captions <sub>(optional)</sub>

Captions are drafted, checked and reviewed before anything is published. A draft never replaces a
published caption: only **approving** it does, and it goes live on the next `push`.

```bash
darkroom captions draft --album 2024-yosemite   # drafts for picked photos with no caption yet
darkroom captions review                         # edit, approve or reject each one on the review screen
darkroom push --yes                              # approved captions go out with the manifest
```

```mermaid
flowchart LR
    P["📷 picked photo<br/>no caption"] --> F["🧾 facts<br/>EXIF · album · species · scene"]
    P --> I["🖼️ small JPEG<br/>metadata stripped"]
    F & I --> B{"✍️ backend"}
    B -- "openai-compatible<br/>endpoint" --> D["📝 draft"]
    B -- "export pack →<br/>caption anywhere → import" --> D
    D --> L{"🔎 lint"}
    L --> R["👀 review screen<br/>edit · approve · reject"]
    R -- approve --> C[("photos.caption")]
    C --> M["📄 manifest on next push"]

    classDef src fill:#fde68a,stroke:#d97706,color:#1f2937
    classDef step fill:#ddd6fe,stroke:#7c3aed,color:#1e1b4b
    classDef gate fill:#bae6fd,stroke:#0284c7,color:#0f172a
    classDef ok fill:#bbf7d0,stroke:#16a34a,color:#052e16
    class P src
    class F,I,D,R step
    class B,L gate
    class C,M ok
```

- **Backends.** `openai` talks to any OpenAI-compatible `/chat/completions` endpoint that accepts images:
  a hosted API, or a local server such as vLLM, llama.cpp or Ollama. Set `[captions] url` and `model`;
  the key, if any, comes from `DARKROOM_CAPTION_API_KEY`. Or skip the backend entirely:
  `darkroom captions export DIR` writes a prompt pack (small images, facts, rules) to caption by hand or
  with any tool, and `darkroom captions import FILE.jsonl` reads `{"id": ..., "caption": ...}` lines back.
- **What the backend sees.** A downscaled JPEG with every bit of metadata stripped (no GPS ever leaves
  the machine), plus facts from the photo itself: camera, lens, focal length, exposure, date, album, and
  what analysis found. Impossible values (an adapted lens reporting f/2048) are dropped.
- **Rules.** Built in: first person, one or two plain sentences, grounded in the facts, no invented
  memories, no references to other photos (the site shuffles), no em dashes or stock phrases, and nothing
  that gives away where you live. Add your own voice guide with `[captions] style = "style.md"`.
- **Lint.** Every draft is checked for em dashes, stock phrases (extend with `[captions] banned`),
  references to other photos and length. A draft that fails lint can't be approved without `--force`.
- **Review.** `darkroom captions review` opens the review screen on every photo with an open draft or with candidates.
  The viewer shows the draft in an editable box with **Save draft**, **Approve caption** and
  **Reject draft**; approving moves to the next photo. `captions list`, `lint`, `approve --all-clean`
  and `reject` do the same from the terminal.
- **Comparing models.** Caption the same photos with several models (or yourself), then pick blind on the
  review screen:

  ```bash
  darkroom captions draft --compare --url http://localhost:8000/v1 --model model-a
  darkroom captions draft --compare --url http://localhost:11434/v1 --model model-b
  darkroom captions compare my-own.jsonl        # or load runs written with --out, or by hand
  darkroom captions review                      # A/B/C, shuffled per photo
  ```

  Each photo shows its candidates as **A**, **B**, **C** in a stable shuffled order, so position gives
  nothing away. Clicking one loads it into the caption box to edit; **Approve caption** publishes it on the
  next push. darkroom credits the candidate whose text you approved, or records `edit:<source>` if you
  changed it. **Reveal sources** shows who wrote which and a running tally.

<p align="center">
  <img src="docs/assets/captions-compare.jpg" alt="The caption box on the review screen: three candidate captions labelled A, B and C with C selected and loaded into the editable caption box, plus Save draft, Approve caption and Reject draft" width="100%">
  <br><sub>Blind: three candidates for one photo, C picked and loaded into the box to edit or approve.</sub>
</p>

<p align="center">
  <img src="docs/assets/captions-reveal.jpg" alt="The same candidates after Reveal sources: each labelled with its source and response time, and a tally of approved captions per source" width="80%">
  <br><sub>After <b>Reveal sources</b>: who wrote which, how long it took, and the tally so far (demo data).</sub>
</p>

- **Model options.** `darkroom captions draft --out run.jsonl` writes a run to a file instead of storing it.
  `--extra '{"reasoning_effort": "low"}'` passes extra request fields; `[captions] max_tokens` leaves room
  for reasoning models, and inline `<think>` blocks are stripped.

### 4¾ · Tags <sub>(optional)</sub>

Tags let a site be browsed by kind of photo: every macro, every animal, everything with water in it. They
come from a short, fixed list (`[tags] vocabulary`, slug = label), so every tag page is worth visiting. Like
captions, tags are suggested, reviewed, and published only once approved.

```bash
darkroom tags suggest --rules-only                 # from the lens, analysis and scene labels; no model
darkroom tags suggest --url http://localhost:8000/v1 --model my-vlm   # a vision model checks each photo
darkroom tags review                               # toggle tag chips, approve on the review screen
darkroom push --yes                                # approved tags go out with the manifest
```

- **Rules** use what darkroom already knows: a macro lens, animals found as the subject (birds get
  `birds` too), and scene labels scored at least `[tags] scene_min`. Rules need no model, but scene labels
  are guesses.
- **Vision** (default) sends the same metadata-free JPEG as captions to any OpenAI-compatible endpoint and
  lets the model choose **only from the list**; anything else in its reply is dropped. Strong rules (a
  macro lens, an animal as the subject) are kept either way. `[tags] url` and `model` default to the
  `[captions]` backend.
- **Implied tags.** `[tags] implies` adds tags that always come along: `waterfalls`, `coast` and
  `lakes-rivers` bring `water`; `birds` brings `animals`.
- **Review.** The review screen shows every tag as a chip; click to toggle, then **Approve tags**.
  From the terminal: `tags list`, `tags approve --all`, `tags set PHOTO "macro, flowers"` and `tags reject`.
  `tags vocab` shows the list and how many picked photos carry each tag.

The default list: animals, birds, macro, flowers, plants, water, ocean & coast, lakes & rivers,
waterfalls, mountains, desert, forest, snow, night sky, sunset & sunrise, city, vehicles, trains. Replace it
in config to fit your own archive.

### 5 · Build

```bash
darkroom build -j 3     # render picked photos; up-to-date ones are skipped
darkroom verify         # re-scan every rendered file for private metadata
```

```mermaid
flowchart LR
    SRC["📷 Edited export<br/>e.g. 45 MP JPEG"]
    SRC --> W["🖼️ 480 → 3840 px<br/>AVIF + WebP"]
    SRC --> WP["🖥️ Wallpapers<br/>4K · ultrawide · phone"]
    SRC --> OG["🔗 og.jpg<br/>1200×630 share card"]
    SRC --> OR["💾 original.jpg<br/>lossless re-wrap<br/>allow-listed metadata"]
    W & WP & OG & OR --> CHK{"🔒 leak check<br/>GPS · serials · history"}
    CHK -- clean --> OUT[("out/p/&lt;id&gt;/&lt;hash&gt;/")]
    CHK -- leak --> FAIL["⛔ build fails"]

    classDef src fill:#fde68a,stroke:#d97706,color:#1f2937
    classDef file fill:#ddd6fe,stroke:#7c3aed,color:#1e1b4b
    classDef ok fill:#bbf7d0,stroke:#16a34a,color:#052e16
    classDef bad fill:#fecaca,stroke:#dc2626,color:#450a0a
    classDef gate fill:#bae6fd,stroke:#0284c7,color:#0f172a
    class SRC src
    class W,WP,OG,OR file
    class OUT ok
    class FAIL bad
    class CHK gate
```

| File | Metadata kept | Served with |
|---|---|---|
| `w480…w3840.avif` / `.webp` | none | inline · immutable |
| `wall-3840x2160.jpg` · `wall-5120x2160.jpg` · `wall-1290x2796.jpg`¹ | credit + licence | `attachment; filename="<slug>-3840x2160.jpg"` |
| `og.jpg` | none | inline |
| `original.jpg` | camera, lens, exposure, date, ICC + credit + licence | `attachment` |

<sub>¹ Only when the photo is big enough (never upscaled). Cropped around the subject, or around your `--focus` point.</sub>

`<hash>` covers the source bytes, the render and privacy settings and the focal point, so any change
produces a new folder and every object is cached for a year (`immutable`). Browsers ignore
`Content-Disposition` for `<img>`, so the same original displays in a viewer *and* downloads from a
button. Budget about **26 MB per photo** for a 45 MP camera, three quarters of it the original.

### 6 · Publish

```bash
darkroom manifest       # photos.json + albums.json into [site] manifest_dir
darkroom push           # dry run: list what would upload
darkroom push --yes     # upload missing objects, then the manifest
darkroom push --yes --prune   # …then delete images the manifest no longer uses
darkroom push --yes --remove-unknown    # …also drop photos this database doesn't know (kept by default)
darkroom push --yes --refresh-headers   # fix download file names after renaming albums or titles
```

`push` only sends objects the bucket doesn't have yet. Re-rendering (a new licence, credit, focal
point or quality setting) writes new content-hashed folders, and unpicking or rejecting a photo
drops it from the manifest; `--prune` removes what is left behind, after the new manifest is up.

**Photos added by something else are safe.** If another tool also publishes to the bucket, `push` keeps every
photo whose id this database has never used: it stays in `photos.json` and `albums.json`, and `--prune` leaves its
files alone. The review screen's Publish does the same. Photos you unpick or reject are known, so they still go.
Switch it off with `[r2] keep_unknown = false`, or for one run with `--remove-unknown`. If the published manifest
can't be read, or changes while a publish is running, `push` stops instead of overwriting it.

Images go up several at a time (`[r2] upload_jobs`, default 8, or `--jobs`); the manifest is sent
last and only if every image succeeded. Credentials come from the environment:

```bash
export R2_ACCESS_KEY_ID=…        # an R2 token scoped to the one bucket
export R2_SECRET_ACCESS_KEY=…
```

> [!TIP]
> Serve the bucket from a custom domain (`img.<your domain>`, with the zone on Cloudflare), keep the
> public `r2.dev` URL switched off, and allow `GET` from your site's origin in the bucket's CORS rules.

## 🔒 Privacy and safety

Which photos count as safe for `--people hidden` and `stage`:

```mermaid
flowchart LR
    P["📷 Photo"] --> Q1{"Is a person the subject?<br/><i>in focus, or ≥ 10% of the frame</i>"}
    Q1 -- yes --> H["✋ Held back<br/>pick needs<br/>--allow-people"]
    Q1 -- no --> Q2{"Any face ≥ 32 px<br/>in the full-size original?"}
    Q2 -- yes --> X["🚫 Not safe<br/>excluded from<br/>hidden / stage"]
    Q2 -- no --> Q3{"Any people at all?"}
    Q3 -- "only in the background" --> BG["🚶 background-people"]
    Q3 -- none --> Q4{"Is an animal the subject?"}
    Q4 -- yes --> AN["🦅 animals"]
    Q4 -- no --> NP["🏔️ no-people"]

    classDef q fill:#bae6fd,stroke:#0284c7,color:#0f172a
    classDef stop fill:#fecaca,stroke:#dc2626,color:#450a0a
    classDef ok fill:#bbf7d0,stroke:#16a34a,color:#052e16
    classDef start fill:#fde68a,stroke:#d97706,color:#1f2937
    class Q1,Q2,Q3,Q4 q
    class H,X stop
    class BG,AN,NP ok
    class P start
```

| Risk | What darkroom does |
|---|---|
| 📍 Location in EXIF/XMP | Metadata is rebuilt from an allow-list (`[privacy] keep_exif`). GPS, serials, owner, XMP history and develop settings are dropped. Every build re-reads its output and **fails** on a leak; `verify` re-checks everything. |
| 🗂️ Folder and file names | Published paths are `p/<id>/<hash>/…` only. |
| 🧑‍🤝‍🧑 People who never agreed to be online | The people guard and the face check above. False alarms are accepted: losing one photo is cheaper than publishing a face. |
| 🖱️ Publishing by accident | Nothing is built or uploaded unless picked; `push` is a dry run without `--yes`. |
| 💽 Damaging the archive | Sources are opened read-only; catalogs are copied to a temp dir first. |
| 🔑 Credentials | R2 keys come only from environment variables. `darkroom.toml`, `.env`, databases and render output are git-ignored. |

> [!WARNING]
> The people checks are heuristics on top of ML models. They reduce risk; they don't guarantee
> anything. Look at what you picked (`darkroom inspect`, or your site's preview) before pushing
> anything sensitive.

## 📄 The manifest

`photos.json` is the **only** contract between darkroom and your site. It holds one record per photo,
newest first. On disk it's one compact record per line; it's formatted here for reading:

```json
[
  {
    "id": "7k2qmx",
    "slug": "fog-over-the-ridge",
    "title": "Fog over the ridge",
    "caption": null,
    "alt": "Fog over the ridge",
    "album": "2025-alaska",
    "taken": "2025-07-01",
    "width": 6000,
    "height": 4000,
    "base": "p/7k2qmx/3f9a1c0d2e",
    "widths": [480, 960, 1600, 2560, 3840],
    "formats": ["avif", "webp"],
    "lqip": "data:image/webp;base64,UklGRk…",
    "color": "#5b6b7a",
    "exif": {
      "camera": "Sony α9 III",
      "lens": "FE 70-200mm F2.8 GM OSS II",
      "focal": 200,
      "aperture": 16.0,
      "shutter": "1/400",
      "iso": 2000
    },
    "wallpapers": {
      "desktop": "wall-3840x2160.jpg",
      "ultrawide": "wall-5120x2160.jpg"
    },
    "og": "og.jpg",
    "original": {
      "file": "original.jpg",
      "bytes": 24117248
    },
    "license": "CC-BY-4.0",
    "tags": ["fog", "coast"]
  }
]
```

`albums.json`:

```json
[
  {
    "id": "2025-alaska",
    "title": "Alaska",
    "year": "2025",
    "count": 42,
    "cover": "7k2qmx"
  }
]
```

An image URL is `<cdn>/<base>/w<width>.<format>`, which maps straight onto `<picture>`:

```html
<picture>
  <source type="image/avif" srcset="https://img.example.com/p/7k2qmx/3f9a1c0d2e/w960.avif 960w,
                                    https://img.example.com/p/7k2qmx/3f9a1c0d2e/w1600.avif 1600w">
  <img src="https://img.example.com/p/7k2qmx/3f9a1c0d2e/w1600.webp"
       width="6000" height="4000" alt="Fog over the ridge"
       style="background:#5b6b7a" loading="lazy">
</picture>
<a href="https://img.example.com/p/7k2qmx/3f9a1c0d2e/original.jpg">Download full size</a>
```

`lqip` (a tiny blurred preview) and `color` give instant placeholders while the real image loads.

## 📚 Reference

<details>
<summary><b>🗄️ Where darkroom keeps things</b></summary>

| Path | What |
|---|---|
| `~/.config/darkroom/darkroom.toml` | configuration (no secrets) |
| `~/.local/share/darkroom/darkroom.db` | SQLite index: photos, picks, analysis, faces, embeddings, layouts, review rounds and marks (`[paths] state`) |
| `~/.local/share/darkroom/out/` | rendered files, mirroring the bucket layout (`[paths] out`) |
| `~/.local/share/darkroom/preview/` | private preview gallery (safe to delete) |
| `~/.local/share/darkroom/review/<round>/` | review screens, one per round (safe to delete; `review --round` rebuilds) |
| `~/.cache/huggingface`, `~/.cache/darkroom/models` | model weights |

Picks and public ids live in the database, so back it up once you publish.

</details>

<details>
<summary><b>🤖 Models</b></summary>

All models run locally; weights download from their publishers on first use, except the tiny
aesthetic head, which ships with darkroom.

| Task | Model | Licence |
|---|---|---|
| People | [RT-DETRv2 R50](https://huggingface.co/PekingU/rtdetr_v2_r50vd) | Apache-2.0 |
| Animals (open vocabulary) | [OWLv2 base](https://huggingface.co/google/owlv2-base-patch16-ensemble) | Apache-2.0 |
| Species, scenes, embeddings | [CLIP ViT-L/14](https://huggingface.co/openai/clip-vit-large-patch14) | MIT |
| Faces | [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (OpenCV Zoo) | MIT |
| Aesthetic score | [LAION improved aesthetic predictor](https://github.com/christophschuhmann/improved-aesthetic-predictor) (`sac+logos+ava1-l14-linearMSE`), bundled as one 768-weight vector (see `scripts/collapse_aesthetic.py`) | Apache-2.0 |

**Known limits:** close relatives get swapped (river and sea otter, dove and pigeon). The group (bird,
mammal, insect…) is reliable; the species is a strong suggestion. Animals under about 24 px at
analysis size are kept only when the detector is very confident.

</details>

<details>
<summary><b>🧑‍💻 Development</b></summary>

```bash
uv sync --extra analyze
uv run pytest -q        # synthetic photos; needs libvips + exiftool, no GPU or network
```

| Module | Role |
|---|---|
| `scan.py` · `lightroom.py` | index the archive, import catalogs |
| `analyze.py` · `labels.py` | people, animals, species, scenes, faces |
| `similar.py` · `aesthetic.py` · `sheet.py` | groups and keepers, aesthetic score, contact sheets |
| `curate.py` · `stage.py` · `preview.py` | filters, pick rules, staging, preview gallery |
| `review.py` | review rounds, presets, reasons and flags, publishing from the screen |
| `render.py` | build and privacy scrubbing |
| `manifest.py` · `push.py` | site contract, R2 upload |
| `cli.py` | Typer commands |

Bump `analyze_version.py` when analysis output changes, and record design changes in
[docs/DECISIONS.md](docs/DECISIONS.md).

</details>

## ⚖️ Licence

darkroom is released under the [Apache License 2.0](LICENSE). The licence covers the code only:
your photos stay yours, and the licence you publish them under is set separately in
`[privacy] license` (CC BY 4.0 by default). The bundled aesthetic weights are derived from LAION's
Apache-2.0 predictor; see [NOTICE](NOTICE).
