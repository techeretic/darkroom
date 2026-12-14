"""Upload rendered files to Cloudflare R2 (S3 API). Only missing objects are sent."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

IMMUTABLE = "public, max-age=31536000, immutable"
TYPES = {".avif": "image/avif", ".webp": "image/webp", ".jpg": "image/jpeg", ".json": "application/json"}


class PushError(Exception):
    pass


@dataclass
class Obj:
    key: str
    path: Path | None
    size: int
    headers: dict = field(default_factory=dict)
    body: bytes | None = None


def disposition(filename: str, slug: str) -> str:
    """Downloads (wallpapers, original) get attachment; everything else displays inline."""
    stem = Path(filename).stem
    if stem.startswith("wall-"):
        return f'attachment; filename="{slug}-{stem[5:]}.jpg"'
    if stem == "original":
        return f'attachment; filename="{slug}-original.jpg"'
    return "inline"


def plan(photos: list[dict], albums: list[dict], cfg) -> list[Obj]:
    out = cfg.out_dir
    objs: list[Obj] = []
    for p in photos:
        folder = out / p["base"]
        if not folder.is_dir():
            raise PushError(f"{p['id']}: rendered folder missing ({folder}); run `darkroom build`")
        for f in sorted(folder.iterdir()):
            if f.name == "build.json":
                continue
            objs.append(Obj(
                key=f"{p['base']}/{f.name}", path=f, size=f.stat().st_size,
                headers={"ContentType": TYPES[f.suffix], "CacheControl": IMMUTABLE,
                         "ContentDisposition": disposition(f.name, p["slug"])},
            ))
    for name, items in (("photos.json", photos), ("albums.json", albums)):
        body = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()
        objs.append(Obj(key=f"manifest/{name}", path=None, size=len(body), body=body,
                        headers={"ContentType": "application/json", "CacheControl": "public, max-age=300"}))
    return objs


def client(cfg):
    import boto3

    key, secret = os.environ.get("R2_ACCESS_KEY_ID"), os.environ.get("R2_SECRET_ACCESS_KEY")
    endpoint = cfg["r2"]["endpoint"]
    if not (key and secret and endpoint):
        raise PushError("set [r2] endpoint in the config and R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY in the environment")
    return boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key,
                        aws_secret_access_key=secret, region_name="auto")


def existing(s3, bucket: str, prefix: str) -> dict[str, int]:
    keys: dict[str, int] = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []):
            keys[o["Key"]] = o["Size"]
    return keys


def missing(objs: list[Obj], remote: dict[str, int]) -> list[Obj]:
    """Image objects are immutable (content-hashed paths); the manifest is always re-sent."""
    return [o for o in objs if o.key.startswith("manifest/") or remote.get(o.key) != o.size]


def stale(objs: list[Obj], remote: dict[str, int]) -> list[str]:
    """Remote image keys the current plan no longer uses (re-rendered, unpicked or rejected photos)."""
    wanted = {o.key for o in objs}
    return sorted(k for k in remote if k not in wanted and not k.startswith("manifest/"))


def delete(s3, bucket: str, keys: list[str], on_done=None) -> int:
    """Delete keys in batches of 1,000 (the S3 limit). Returns how many were deleted."""
    gone = 0
    for i in range(0, len(keys), 1000):
        batch = keys[i:i + 1000]
        res = s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True})
        if res.get("Errors"):
            e = res["Errors"][0]
            raise PushError(f"delete failed for {len(res['Errors'])} object(s), e.g. {e.get('Key')}: {e.get('Message')}")
        gone += len(batch)
        if on_done:
            on_done(len(batch))
    return gone


def _put(s3, bucket: str, o: Obj) -> None:
    if o.body is not None:
        s3.put_object(Bucket=bucket, Key=o.key, Body=o.body, **o.headers)
    else:
        s3.upload_file(str(o.path), bucket, o.key, ExtraArgs=o.headers)


def refresh_headers(s3, bucket: str, objs: list[Obj], remote: dict[str, int], jobs: int = 8, on_done=None) -> int:
    """Fix download file names on objects already in the bucket.

    `Content-Disposition` names a download after the photo's title, which can change (an album renamed)
    while the bytes, and so the content-hashed key, stay the same. Objects whose header differs are
    copied onto themselves with the new headers: no image data is uploaded. Returns how many changed.
    """
    from concurrent.futures import ThreadPoolExecutor

    targets = [o for o in objs if o.path is not None and o.key in remote
               and o.headers.get("ContentDisposition", "inline") != "inline"]

    def one(o: Obj) -> int:
        head = s3.head_object(Bucket=bucket, Key=o.key)
        if head.get("ContentDisposition") == o.headers["ContentDisposition"]:
            return 0
        s3.copy_object(Bucket=bucket, Key=o.key, CopySource={"Bucket": bucket, "Key": o.key},
                       MetadataDirective="REPLACE", **o.headers)
        return 1

    changed = 0
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for n in pool.map(one, targets):
            changed += n
            if on_done:
                on_done(n)
    return changed


def upload(s3, bucket: str, objs: list[Obj], on_done=None, jobs: int = 8) -> int:
    """Send image files `jobs` at a time, then the manifest last, only once every image is up.

    If any image fails, the error is raised before the manifest is touched, so the published
    manifest never references a file that isn't there.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    images = [o for o in objs if not o.key.startswith("manifest/")]
    manifests = [o for o in objs if o.key.startswith("manifest/")]
    sent = 0
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {pool.submit(_put, s3, bucket, o): o for o in images}
        try:
            for fut in as_completed(futures):
                fut.result()
                o = futures[fut]
                sent += o.size
                if on_done:
                    on_done(o)
        except BaseException:
            for f in futures:
                f.cancel()
            raise
    for o in manifests:
        _put(s3, bucket, o)
        sent += o.size
        if on_done:
            on_done(o)
    return sent


@dataclass
class Prepared:
    """Everything a publish would do, worked out without changing anything."""

    photos: list[dict]
    objs: list[Obj]
    todo: list[Obj]
    old: list[str]
    remote: dict[str, int]

    def summary(self) -> dict:
        return {"photos": len(self.photos), "objects": len(self.objs), "upload": len(self.todo),
                "upload_images": sum(1 for o in self.todo if not o.key.startswith("manifest/")),
                "upload_bytes": sum(o.size for o in self.todo), "delete": len(self.old),
                "delete_bytes": sum(self.remote.get(k, 0) for k in self.old)}


def prepare(con, cfg, s3, prune: bool = False) -> Prepared:
    """Plan a publish of the current picks against what the bucket holds. Raises PushError."""
    from . import manifest

    photos, albums = manifest.build(con, cfg)
    errors = manifest.validate(photos, albums)
    if errors:
        raise PushError(f"manifest invalid ({errors[0]}); run `darkroom manifest` for details")
    objs = plan(photos, albums, cfg)
    remote = existing(s3, cfg["r2"]["bucket"], cfg["r2"]["prefix"] + "/") if s3 is not None else {}
    return Prepared(photos, objs, missing(objs, remote), stale(objs, remote) if prune else [], remote)


def execute(con, cfg, s3, prep: Prepared, jobs: int | None = None, on_upload=None, on_delete=None) -> dict:
    """Upload what `prep` found missing (manifest last), record it, then delete the stale objects."""
    from . import db

    bucket = cfg["r2"]["bucket"]
    upload(s3, bucket, prep.todo, on_done=on_upload, jobs=jobs or cfg["r2"]["upload_jobs"])
    stamp = db.now()
    for p in prep.photos:
        con.execute("UPDATE photos SET pushed_hash = ?, pushed_at = ? WHERE public_id = ?",
                    (p["base"].rsplit("/", 1)[-1], stamp, p["id"]))
    con.commit()
    deleted = delete(s3, bucket, prep.old, on_done=on_delete) if prep.old else 0
    return {"uploaded": len(prep.todo), "deleted": deleted}
