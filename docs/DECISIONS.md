# Design decisions

Why darkroom works the way it does. Newest last. Entries are never rewritten: a later entry
supersedes an earlier one and the old one's status says so.

Status: **Accepted**, **Proposed** (recommended, not yet confirmed), **Open** (undecided).

| ID | Decision | Status |
|---|---|---|
| [D-001](#d-001) | The site is static and hosted on GitHub Pages | Accepted |
| [D-002](#d-002) | Images are served from Cloudflare R2 on a custom domain | Accepted |
| [D-003](#d-003) | Downloads are allowed, under CC BY 4.0 by default | Proposed |
| [D-004](#d-004) | Site engine (Astro or Hugo) is the site's business, not darkroom's | Open |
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

