# Design decisions

Why darkroom works the way it does. Newest last. Entries are never rewritten: a later entry
supersedes an earlier one and the old one's status says so.

Status: **Accepted**, **Proposed** (recommended, not yet confirmed), **Open** (undecided).

| ID | Decision | Status |
|---|---|---|
| [D-001](#d-001) | The site is static and hosted on GitHub Pages | Accepted |
| [D-002](#d-002) | Images are served from Cloudflare R2 on a custom domain | Accepted |
| [D-003](#d-003) | Downloads are allowed, under CC BY 4.0 by default | Proposed |
| [D-004](#d-004) | Site engine (Astro or Hugo) is the site's business, not darkroom's | Accepted (the first site chose Astro) |
| [D-005](#d-005) | The pipeline is a separate Python project managed with uv | Accepted |
| [D-006](#d-006) | Native tools (libvips, exiftool) come from the OS package manager | Accepted |
| [D-007](#d-007) | First milestone: scan, build, manifest; upload as a dry run | Accepted |
| [D-008](#d-008) | Edited exports are the source of truth | Accepted |
| [D-009](#d-009) | Content-addressed output layout, immutable caching, download headers | Accepted |
| [D-010](#d-010) | Privacy rules for everything published | Accepted |
| [D-011](#d-011) | Content analysis runs locally on a shared GPU, with a hard VRAM cap | Accepted |
| [D-012](#d-012) | People guard on `pick` | Accepted |
| [D-013](#d-013) | `stage` copies only photos with no visible people | Accepted (face check superseded by D-015) |
| [D-014](#d-014) | Keep a decision log | Accepted |
| [D-015](#d-015) | Dominant-person rule and a dedicated face detector on every candidate | Accepted |
| [D-016](#d-016) | Open source under Apache-2.0, starting from a clean history | Accepted |
| [D-017](#d-017) | Burst and near-duplicate groups from stored embeddings, with a layout check | Accepted |
| [D-018](#d-018) | Aesthetic score from the LAION predictor, collapsed to one weight vector | Accepted |
| [D-019](#d-019) | Site on a dedicated domain's apex, images on its `img.` subdomain | Accepted |
| [D-020](#d-020) | Review in a private preview gallery served by the standard library | Accepted |
| [D-021](#d-021) | The photo licence is each site's choice; CC BY 4.0 stays only the default | Accepted |
| [D-022](#d-022) | `push --prune` removes images the manifest no longer uses, after the upload | Accepted |
| [D-023](#d-023) | Album titles may hide places; renamed titles fix download names in place | Accepted |
| [D-024](#d-024) | Aerial shots of homes and streets are held back, like people | Accepted |
| [D-025](#d-025) | Repeats are found by content *and* composition, and a person picks the keeper | Accepted |
| [D-026](#d-026) | Captions live in the database and the manifest; the site shows them first in its viewer | Accepted |
| [D-027](#d-027) | Reviews are named rounds in the database; publishing from the screen is opt-in and two-step | Accepted |
| [D-028](#d-028) | The site's home page mixes story cards into the masonry and shows captions on hover | Accepted |
| [D-029](#d-029) | Captions are drafted, linted and approved before they publish | Accepted |
| [D-030](#d-030) | Comparing caption sources happens blind, on the review screen | Accepted |
| [D-031](#d-031) | Tags come from a short fixed list, suggested and then approved | Accepted |
| [D-032](#d-032) | `push` keeps published photos the database doesn't know | Accepted |

---

### D-001
**The site is static and hosted on GitHub Pages**, deployed by GitHub Actions.
*Why:* free, nothing to run, versioned. *Alternatives:* hosted portfolios (SmugMug, Flickr, Adobe
Portfolio, Squarespace), self-hosted galleries (Lychee, Piwigo).

### D-002
**Images live in Cloudflare R2** behind a custom domain (`img.<domain>`), sized for ~100 GB.
*Why:* no egress fees, so popular wallpaper downloads cost nothing; about $1.50/month for 100 GB;
CDN included. *Alternatives:* Backblaze B2 + Cloudflare, Bunny.net, S3 + CloudFront, Hetzner Object
Storage, self-hosting behind Cloudflare Tunnel. GitHub itself is ruled out (1 GB Pages limit).
*Consequence:* the domain's DNS must be on Cloudflare; Pages records stay DNS-only.

### D-003
**Downloads are allowed**: wallpaper crops and the full-size original, under **CC BY 4.0** by default
(`[privacy] license`). *Proposed:* the owner confirms the licence and fills in `artist`/`copyright`
before the first publish.

### D-004
**darkroom does not render the site.** It writes `photos.json` / `albums.json`, and any static site
generator reads them. Astro is the recommended consumer (typed content collections, islands for a
viewer, view transitions); Hugo works equally well with data files. *Open* until both are tried on
the same manifest. Because the manifest is the only contract, switching later doesn't touch the images.

### D-005
**The pipeline is its own project**, Python + uv. *Why:* libvips (pyvips), exiftool and the ML stack
are all best served from Python; uv gives a reproducible lockfile. It keeps no photos or credentials,
so it can be open-sourced.

### D-006
**libvips, exiftool and Python headers come from the OS** (`apt install libvips-dev
libimage-exiftool-perl python3-dev`); Python dependencies come from uv. Chosen over a Docker image
for a simpler loop on the machine that holds the photos.

### D-007
**First milestone: `scan` + `build` + `manifest`**, with `push` able to run only as a dry run until a
bucket exists. Culling and a review UI come next.

### D-008
**Edited exports are the source of truth** (`<root>/<year>/<event>/*.jpg|tif`): the edit is the
photograph, RAW files are never published. Albums come from the year and event folder names (date
prefixes stripped, the year moved out of the title). Lightroom Classic catalogs are only read, from a
temporary copy, for picks, ratings, keywords and collections. Damaged catalogs are skipped with a warning.

### D-009
**Output layout `p/<public id>/<hash>/`.** The hash covers source bytes, render and privacy settings and
the focal point, so every object is immutable and served with
`Cache-Control: public, max-age=31536000, immutable`. AVIF + WebP at 480–3840 px (never upscaled);
wallpapers 3840×2160, 5120×2160, 1290×2796 only when the photo is big enough; a 1200×630 share card;
the original re-wrapped losslessly. Wallpapers and originals carry `Content-Disposition: attachment`
(browsers ignore it for `<img>`, so the same file still displays). Public ids are 6 random characters
and survive re-edits.

### D-010
**Privacy:** metadata is rebuilt from an allow-list (camera, lens, exposure, date, ICC profile, credit,
licence); GPS, serial numbers, owner, XMP edit history and Lightroom settings are dropped. Every build
re-reads its output and fails on a leak; `darkroom verify` re-checks everything. Published paths are
ids, never folder or file names. Nothing is published unless explicitly picked.

### D-011
**Content analysis runs locally**, on demand, on an NVIDIA GPU that is assumed to be **shared** with
other workloads: RT-DETR finds people, OWLv2 finds animals, CLIP names species (with non-animal
negatives such as flower and rock to reject false positives) and scene tags, and a tile sharpness map
decides in focus or background. A **hard VRAM cap** (`max_vram_gb`, default 4 GB) is enforced, and
analysis refuses to start if that much isn't free.
*Alternatives:* a vision-language model (too much VRAM), Ultralytics YOLO (AGPL), cloud vision APIs
(would send private photos off the machine).

### D-012
**People guard:** `pick` holds back photos whose in-focus subject is a person unless `--allow-people`
is given, and `status` warns about any already picked. Personal archives are full of family and
friends who never agreed to be published.

### D-013
**`stage` copies only photos with no visible people** into `animals/`, `no-people/` and
`background-people/` (people only small or out of focus), with `staging.csv` and a `README.md`.
Copies keep the source metadata, so staging is a planning area: publishing only ever goes through
`build` and `push`.

### D-014
**Keep this decision log** in the repository, one entry per decision, superseded rather than edited.

### D-015
**Stricter people safety** (supersedes the face check in D-013). Testing found a soft-focus close-up
portrait rated as "background" (the clothing was sharper than the face, so the relative focus measure
called the face soft), and an open-vocabulary "a human face" query missed the profile face. Now:
- a person filling ≥ 10 % of the frame or ≥ 50 % of its height is always the **subject**
  (`person_dominant_area` / `_height`; `analyze --rescore` re-applies rules to stored detections);
- **every** staging candidate gets a face check with **YuNet** (OpenCV's dedicated face detector, CPU):
  the whole frame plus each sizeable person cropped from the full-size original. Any face of 32 px or
  more in the original excludes the photo, which also catches people the person detector missed.

*Trade-off:* some false alarms (for example animal faces) are excluded too. That's acceptable, because
the cost of a wrong exclusion is one photo and the cost of a wrong inclusion is someone's face online.

### D-016
**darkroom is open source under the Apache License 2.0**, published from a single fresh commit.
*Why Apache-2.0:* permissive like MIT, plus an explicit patent grant and a clear contribution
licence. *Why a fresh history:* the private prototype's history held details of the author's own
setup; the published repository starts clean rather than carrying rewritten commits.


### D-017
**Group bursts and near-duplicates from stored data, with a layout check and complete linkage.**
Groups come from the CLIP embeddings `analyze` already stores, so culling needs no GPU. Four ways
in: *versions* (one camera frame exported several times, by file-name counter plus capture time
within 60 s), *burst* (same camera, ≤ 30 s, similarity ≥ 0.92), *near-dup* (similarity ≥ 0.96) and
*copy* (the same export saved in two album folders; the larger album keeps the original).
*Why the layout check:* CLIP similarity alone put 69 different slot-canyon compositions in one group
(0.96–0.99 between frames that look nothing alike), and even matched a landscape frame with a
portrait one. Burst and near-dup pairs now also need the same orientation and a ≥ 0.75 correlation
of brightness-normalised 32 × 32 greyscale thumbnails: true repeats scored 0.79–1.0, different
compositions 0.42 or less, and different zoom levels of one skyline 0.72.
*Why complete linkage:* with single linkage, A≈B and B≈C chained into long groups; now every member
must match every other.
*Keeper:* the highest aesthetic score among frames whose subject is ≥ 85 % as sharp as the group's
sharpest; a frame already picked always wins. Suggestions only: nothing is rejected.
*Alternatives:* perceptual hashes alone (miss bursts with small moves), re-running a vision model
(needs the GPU and adds little over CLIP plus layout).

### D-018
**Aesthetic score from the LAION improved aesthetic predictor**, bundled as one weight vector.
The predictor (Apache-2.0) is a stack of linear layers on the CLIP ViT-L/14 image embedding with no
activations between them, so it collapses exactly into `score = w · x + b` (768 weights, checked
against the layer-by-layer network). It runs on the stored embeddings with numpy in milliseconds,
needs no torch, and is reproducible from the original file with `scripts/collapse_aesthetic.py`.
On a 9,000-photo archive, the top 24 were wallpaper-grade landscapes and the bottom 24 were museum
placards, product shots and soft snapshots. It is a ranking aid within an album, never an auto-pick.
*Alternatives:* zero-shot CLIP prompts ("a beautiful photo"), which are weaker, or training a head,
which is unnecessary when a permissively licensed one exists.

### D-019
**The site lives on the apex of a dedicated domain; images on its `img.` subdomain, same Cloudflare zone.**
One zone holds both, so TLS, caching and the R2 custom domain are managed in one place, and image
URLs never change if the site engine or host does. The zone enforces HTTPS, TLS 1.2 or newer and
strict origin certificates. The GitHub Pages records (apex A/AAAA, `www` CNAME) are DNS-only so
GitHub can issue the site certificate, and are added only after the domain is verified on the
GitHub account: pointing a domain at GitHub Pages before a repository claims it lets anyone claim it.
The bucket's public `r2.dev` URL stays off; images are reachable only through the custom domain.
*Alternatives:* a subdomain of an existing domain (mixes the photo site into another site's zone),
images on a second domain (two zones and certificates for no gain).

### D-020
**Review happens in a private preview gallery, rendered with the publish pipeline and served by the
Python standard library.** `preview` renders candidates exactly as they would be published into a
separate folder, so what you judge is what would ship, and the privacy check runs on it too. It never
picks or uploads; the owner's keep / skip in the viewer is what changes a photo's status, and the
people guard still refuses to pick a photo whose subject is a person. The server is a small
`http.server` with two JSON endpoints: no framework, no new dependencies. It has no login, so it
binds to localhost by default and must only ever listen on a private address; a custom request
header blocks other websites from posting to it.
*Alternatives:* FastAPI + htmx (nicer for forms, but two more dependencies for a two-endpoint tool),
reviewing contact sheets (no full-size check), uploading candidates to the bucket (publishes them).

### D-021
**The photo licence and credit are each site's own setting; CC BY 4.0 stays only the default.**
`[privacy] artist`, `copyright`, `license` and `license_url` are written into every wallpaper and
original and into the manifest, so they must be settled before the first upload: files already
published keep whatever they were built with. The first deployment chose CC BY-NC 4.0 (free
non-commercial use with credit), which supersedes the proposal in D-003 for that site only.
Blank captions and titles are dropped from the manifest instead of being published as whitespace.

### D-022
**`push --prune` deletes remote images the new manifest no longer uses, and only after the upload.**
Output folders are content-hashed and the licence and credit are part of the hash, so changing them
re-renders every photo into new folders; unpicking or rejecting a photo drops it from the manifest.
Without pruning, the old files would stay public and keep costing storage. Pruning runs after the
new files and the new manifest are uploaded, so the published manifest never points at a missing
object, and the dry run lists what would be deleted. The first deployment used it when it moved
from CC BY-NC 4.0 to CC BY 4.0, which superseded the licence named in D-021.
*Alternatives:* a bucket lifecycle rule (can't tell used from unused objects), deleting before
uploading (a window where the manifest points at nothing).

### D-023
**Album titles are public, so they may be generalised; a rename fixes download names in place.**
Folder names often reveal more than the photos do: a run of local trail, park and "backyard" albums
maps out where someone lives even with GPS removed. `[albums.overrides]` maps folder globs to public
titles (same title and year means one album), which also merges multi-day folders and fixes typos
without touching the archive. Because download file names come from the title, `push
--refresh-headers` rewrites `Content-Disposition` on objects already in the bucket by copying them
onto themselves: no image is re-uploaded. A CDN in front of the bucket may need its cache purged.

### D-024
**Aerial shots of homes and streets are held back, like recognisable people.**
Removing GPS does not make a drone photo of a neighbourhood anonymous: rooftops, street layout and
individual houses identify the place as well as coordinates would. A review of every published
photo found a set of these and they were rejected and pruned from the bucket. Aerial and elevated
views that show residential buildings or streets are treated as a privacy risk and need an
explicit decision before publishing, the same as photos with people as the subject.
*Alternatives:* blurring or cropping (still reveals the area; adds editing work), publishing with
reduced resolution (layout remains recognisable).

### D-025
**Repeats are found by content *and* composition, and a person picks the keeper.**
Burst and near-duplicate grouping (D-017) runs before picking and is strict on purpose. After
several review rounds, the published set still held the same scene shot twice, minutes or days
apart. Sampling pairs showed that CLIP similarity alone, even at 0.92–0.94, mostly matches
*different* photos of the same place, while adding the 32×32 layout correlation separates real
repeats. Rule: same album, CLIP ≥ 0.88 and layout ≥ 0.60 between every two members (complete
linkage). The rule only proposes groups; the owner keeps one or more per group in the preview
gallery and nothing is rejected automatically.
*Alternatives:* CLIP alone at a higher threshold (misses recompositions, pairs different shots),
auto-rejecting all but the suggested keeper (too often both frames are worth keeping).

### D-026
**Decision:** Captions are stored in `photos.caption`; `darkroom set --caption` and direct DB writes both work. They go out in `photos.json` as `caption`, and a caption set in darkroom takes priority over one imported from Lightroom. The site's full-screen viewer shows the caption first, then the photo details (album, date, camera settings, size, downloads).

**Why:** A photo's story is what visitors remember, so it should come before the technical details. Keeping captions in darkroom means the site stays a pure reader of the manifest.

**Alternatives:** Keeping captions in the site repo would split photo data across two places. Putting them only on the photo page would leave them out of the viewer, which is how most people browse.

### D-027
**Decision:** `darkroom review` turns review into one command. It runs any missing analysis, selects photos (a preset or filters, undecided only by default), renders them and serves a screen. Each round is a named row in the database with its own photos and gallery folder, so starting a new round never replaces a screen that's still open. Keep and skip set `photos.status` as before, and each mark is also logged in `marks`. Publishing from the screen only appears with `--allow-publish`. It takes two steps: a dry run (render picks, refuse people-as-subject, compare with the bucket), then a confirmed run that has to use the dry run's single-use token. `push` and the screen share one code path (`push.prepare` / `push.execute`), with the manifest sent last. A round is capped at 300 photos (best scores first) because each photo is rendered in full.

**Why:** Each review round used to need hand-written selection scripts and a separately managed server. Once, a new round's gallery replaced one that was halfway through review. Rounds make that impossible, and they record what each round was for. The reasons and flags on each photo make detector mistakes visible before anything is picked.

**Alternatives:**
- One shared gallery folder, as before: rounds overwrite each other.
- Publishing straight from a keep: no chance to see deletions first.
- Publishing from the CLI only: it works, but it splits a review across two tools.
- No cap: one test selection matched 1,555 photos, which would have been about 57 GB of renders.

### D-028
**Decision:** The site's home page is a masonry grid that shows each photo's caption on hover, with full-width story cards between runs of tiles.
- **Story cards:** a wide photo with a longer caption.
- **Order:** the order is still shuffled per visit, or sorted by date. When sorted, each card sits where its date falls.
- **Viewer:** it follows the on-screen order.
- **What darkroom provides:** nothing new. The manifest's `caption`, `taken`, `width` and `height` are all a site needs for this.

**Why:** Captions make photos tell a story. Cards give a few of them room, and hover makes the rest readable without opening each photo.

**Alternatives:** Captions under every tile (a taller grid), one featured photo at the top, a one-per-row journal, or captions only in the viewer.


### D-029
**Decision:** darkroom drafts captions but never publishes them on its own. Drafts live in their own table; only **approve** (on the review screen or `darkroom captions approve`) copies one into the photo's caption, which goes out on the next push.
- **Backends:** any OpenAI-compatible endpoint with image input, configured by URL, with the key from the environment. Or an export / import prompt pack, so captions can be written anywhere.
- **What leaves the machine:** a small JPEG with all metadata stripped, plus facts from the photo itself. Never the original.
- **Rules:** first person, grounded in the facts, no invented memories, no references to other photos, no home hints. Plus the photographer's own style guide if given.
- **Lint:** em dashes, stock phrases, back-references and length. A failing draft can't be approved without `--force`.

**Why:** Hand-written caption rounds worked, but they took three passes to sound like the photographer. A draft → lint → human approval loop keeps the speed of drafting without letting a generated line go live unread.

**Alternatives:** Writing captions straight into the manifest (no review); one built-in model (ties a public tool to specific hardware); captions in a separate file next to the site (splits the source of truth).

### D-030
**Decision:** caption runs from different models (or people) are stored as *candidates*, one per photo and source. `darkroom captions review` shows them blind, as A/B/C in a stable per-photo shuffle, with **Reveal sources** and a tally per source. Picking one loads it into the editable caption box; approving writes the caption and records the winning source (`edit:<source>` when changed).

**Why:** The first comparison ran on a separate static page whose picks lived in the browser and had to be copied back by hand. On the review screen, picks land in the database and go live on the next push like any approved caption.

**Alternatives:** A separate comparison page (a second tool and a manual hand-off); showing sources openly (biases the pick, and it's still one click away).

### D-031
**Decision:** tags come from a short, fixed list in config (`[tags] vocabulary`, slug = label), not free-form hashtags. `darkroom tags suggest` combines rules (a macro lens, an animal as the subject, confident scene labels) with an optional vision model that may only choose from the list. Suggestions live in their own table; only **approve** writes `photos.tags`, which the manifest already carries. Some tags imply others (`waterfalls` → `water`).

**Why:** The point is browsing ("every macro", "everything with water"), which needs every tag to have enough photos and one spelling. A model left to invent hashtags produces hundreds of one-photo tags. Scene labels alone are too unreliable to publish unread, so tags go through the same review screen as captions.

**Alternatives:** Free hashtags in captions (inconsistent, clutters the text); publishing raw scene labels (wrong too often, and the names suit a classifier, not a visitor); Lightroom keywords only (most of the archive has none).

### D-032
**Decision:** `push` reads the published manifest first and carries over every photo whose id this database has never used. `--prune` only deletes files of ids it does know. On by default (`[r2] keep_unknown`), including on the review screen; `--remove-unknown` turns it off for one run. The manifest upload is conditional on the version that was read.

**Why:** the database used to be treated as the only source of truth, so a photo published by another tool vanished from the site on the next push, and `--prune` deleted its files. Unpicked and rejected photos keep their id in the database, so D-022 still works for them. Failing to read the manifest is an error, because guessing "empty" would remove photos.

**Alternatives:** Opt-in only (the first forgotten flag loses photos); a separate manifest for other tools (every site and app would have to read it); importing those photos into the database (it needs their source files).

### D-015 / D-024 addendum (2026-12-14): owner overrides
A held photo can still be published when the owner, after seeing why it was held, explicitly keeps it. Holds are advice, not vetoes. The override is recorded with the round's marks.
