"""Data management of stored inspections: storage report, ZIP export, deletion of selected inspections or whole
sessions together with their files, and removal of orphaned files.

Safety rules (enforced here, not only in the dashboard):
  * only the application's own storage is touched: ``images/``, ``thumbs/``, ``heatmaps/`` and ``renders/`` below the
    instance folder (``FileStore.root``). Model weights, the PIAD dataset, demo folders, configuration, logs and the
    database file itself are never deleted;
  * every destructive request must carry ``"confirm": "delete"``;
  * inspections of the active acquisition session, undecided inspections and inspections decided in the last
    ``RECENT_S`` seconds (a late cloud result may still be stored for them) are refused, never silently skipped;
  * database rows are deleted in ONE transaction first, then the files; a file that cannot be removed is reported
    and becomes an orphan that ``cleanup_orphans`` removes later - the database never points to a missing file;
  * every deletion writes a ``data_deleted`` audit event (what, how many, outcome counts, who asked) that is kept.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from piad_ec.service.db import json_safe, utc_now

MANAGED_DIRS = ("images", "thumbs", "heatmaps", "renders")
CONFIRM = "delete"
RECENT_S = 30.0                 # an inspection decided this recently may still receive a late cloud record
ORPHAN_MIN_AGE_S = 600.0        # files younger than this may belong to an inspection being stored right now
MAX_DELETE = 20000              # inspections per request
MAX_ZIP_ITEMS = 5000


class DataError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.detail = status, code, message, detail


def _size(p: Path) -> tuple[int, int]:
    """(files, bytes) below a folder."""
    n = b = 0
    for dp, _, fs in os.walk(p):
        for f in fs:
            try:
                b += os.stat(os.path.join(dp, f)).st_size
                n += 1
            except OSError:
                pass
    return n, b


def storage_report(ctx) -> dict:
    store = ctx.store
    dirs = {}
    for d in MANAGED_DIRS + ("logs",):
        n, b = _size(store.root / d)
        dirs[d] = {"files": n, "bytes": b}
    dbb = sum(p.stat().st_size for p in store.root.glob("inspections.sqlite*")
              if p.is_file() and not p.name.endswith(".bak"))
    counts = ctx.db.table_counts()
    active = ctx.acquisition.manager.active()
    return json_safe({
        "utc": utc_now(), "counts": {"inspections": counts["items"], "decisions": counts["decisions"],
                                     "predictions": counts["records"], "actuator_records": counts["actuations"],
                                     "events": counts["events"], "sessions": counts["sessions"]},
        "storage": {**dirs, "database": {"files": 1, "bytes": dbb}},
        "total_bytes": dbb + sum(v["bytes"] for v in dirs.values()),
        "orphans": _orphans(ctx, count_only=True),
        "active_session_id": active.session_id if active else None,
        "protected": "model weights, the PIAD dataset, demo folders, configuration and logs are never deleted here",
        "rules": {"confirm": CONFIRM, "recent_s": RECENT_S, "max_delete": MAX_DELETE, "max_zip_items": MAX_ZIP_ITEMS}})


# ------------------------------------------------------------------------------------------------------- deletion
def _managed(store, ref: str | None) -> Path | None:
    """Absolute path of a stored reference if it lies inside a managed folder; None otherwise (never deleted)."""
    if not ref:
        return None
    try:
        p = store.resolve(ref)
    except ValueError:
        return None
    rel = p.relative_to(store.root).parts
    return p if rel and rel[0] in MANAGED_DIRS and len(rel) >= 2 else None


def _files_of(store, f: dict) -> list[Path]:
    out = [_managed(store, f["image_ref"]), _managed(store, f["thumb_ref"])]
    for uri in f["heatmap_refs"]:
        ref = store.ref_from_uri(uri)
        hp = _managed(store, ref)
        out.append(hp)
        if hp is not None:
            out += [store.root / "renders" / f"{hp.stem}_{m}.png" for m in ("map", "overlay")]
    return [p for p in out if p is not None]


def delete(ctx, body: dict) -> dict:
    """``{"item_ids": [...], "session_ids": [...], "confirm": "delete"}``: delete the selected inspections and every
    inspection of the selected sessions (plus the session rows), with their stored files."""
    unknown = set(body) - {"item_ids", "session_ids", "confirm", "reason"}
    if unknown:
        raise DataError(422, "invalid_request", f"unknown field(s) {sorted(unknown)}")
    if body.get("confirm") != CONFIRM:
        raise DataError(428, "confirmation_required", f'deletion needs "confirm": "{CONFIRM}"')
    ids, sids = body.get("item_ids") or [], body.get("session_ids") or []
    uuid_re = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    for name, v in (("item_ids", ids), ("session_ids", sids)):
        if not isinstance(v, list) or not all(isinstance(x, str) and uuid_re.match(x) for x in v):
            raise DataError(422, "invalid_request", f"{name} must be a list of ids")
    if not ids and not sids:
        raise DataError(422, "nothing_selected", "select at least one inspection or session")
    db, store = ctx.db, ctx.store
    active = ctx.acquisition.manager.active()
    if active is not None and active.session_id in sids:
        raise DataError(409, "session_active", "the session is still active; stop it before deleting it")
    for sid in sids:
        if db.session(sid) is None:
            raise DataError(404, "not_found", f"unknown session {sid}")
    sess_items = [r["item_id"] for sid in sids for r in db.session_item_stats(sid)["items"]]
    want = list(dict.fromkeys(ids + sess_items))
    if len(want) > MAX_DELETE:
        raise DataError(413, "too_many", f"at most {MAX_DELETE} inspections per request ({len(want)} selected)")
    rows = {r["item_id"]: r for r in db.items(limit=len(want) or 1, item_ids=want)} if want else {}
    missing = [i for i in ids if i not in rows]
    if missing:
        raise DataError(404, "not_found", f"{len(missing)} selected inspection(s) do not exist",
                        {"missing": missing[:20]})
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=RECENT_S)).isoformat()      # same format as utc_now
    busy = {"active_session": [], "undecided": [], "recent": []}
    for r in rows.values():
        if active is not None and r["session_id"] == active.session_id:
            busy["active_session"].append(r["item_id"])
        elif r["outcome"] is None:
            busy["undecided"].append(r["item_id"])
        elif (r["decided_utc"] or "") > cutoff:
            busy["recent"].append(r["item_id"])
    if any(busy.values()):
        why = []
        if busy["active_session"]:
            why.append(f"{len(busy['active_session'])} belong to the running session (stop it first)")
        if busy["undecided"]:
            why.append(f"{len(busy['undecided'])} are still being inspected")
        if busy["recent"]:
            why.append(f"{len(busy['recent'])} were decided less than {int(RECENT_S)} s ago (a late cloud result may "
                       "still arrive; try again shortly)")
        raise DataError(409, "in_use", "nothing was deleted: " + "; ".join(why),
                        {k: len(v) for k, v in busy.items()})
    files = db.item_files(want)
    paths = [p for f in files for p in _files_of(store, f)]
    outcomes: dict[str, int] = {}
    cats: dict[str, int] = {}
    for r in rows.values():
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
        cats[r["category_key"]] = cats.get(r["category_key"], 0) + 1
    audit = {"by": "dashboard user", "reason": str(body.get("reason") or "")[:200], "inspections": len(want),
             "item_ids": want[:1000], "item_ids_truncated": len(want) > 1000, "sessions": sids,
             "outcomes": outcomes, "categories": cats, "files": len(paths)}
    try:
        counts = db.delete_items(want, session_ids=sids, audit=audit)
    except ValueError as e:
        raise DataError(409, "changed", f"nothing was deleted: {e}") from e
    if sids:
        ctx.acquisition.manager.forget(sids)      # else GET /sessions/{id} would still answer from memory
    removed, failed, freed = 0, [], 0
    for p in paths:
        try:
            if p.exists():
                freed += p.stat().st_size
                p.unlink()
                removed += 1
        except OSError as e:
            failed.append({"file": p.relative_to(store.root).as_posix(), "error": e.strerror or str(e)})
    if len(want) >= 500:
        db.checkpoint()
    if failed:
        db.add_event(None, "data_delete_file_errors", {"failed": failed[:50], "count": len(failed)})
    return json_safe({"deleted": {"inspections": counts["items"], "sessions": counts["sessions"],
                                  "predictions": counts["records"], "events": counts["events"]},
                      "files_removed": removed, "bytes_freed": freed, "file_errors": failed[:50],
                      "note": ("some files could not be removed; they are listed as orphans and can be cleaned up "
                               "later") if failed else None})


# ------------------------------------------------------------------------------------------------------- orphans
def _orphans(ctx, count_only: bool = False, min_age_s: float = ORPHAN_MIN_AGE_S):
    store = ctx.store
    refs, hm_uris = ctx.db.referenced_files()
    hm = {store.ref_from_uri(u) for u in hm_uris}
    hm_stems = {Path(r).stem for r in hm if r}
    now, out, nbytes = time.time(), [], 0
    for d in MANAGED_DIRS:
        for dp, _, fs in os.walk(store.root / d):
            for f in fs:
                p = Path(dp) / f
                rel = p.relative_to(store.root).as_posix()
                if d == "renders":
                    stem = re.sub(r"_(map|overlay)$", "", p.stem.replace(".tmp", ""))
                    used = stem in hm_stems
                elif d == "heatmaps":
                    used = rel in hm
                else:
                    used = rel in refs
                if used:
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if now - st.st_mtime < min_age_s:
                    continue
                out.append(p)
                nbytes += st.st_size
    if count_only:
        return {"files": len(out), "bytes": nbytes, "min_age_s": min_age_s}
    return out, nbytes


def cleanup_orphans(ctx, body: dict) -> dict:
    if body.get("confirm") != CONFIRM:
        raise DataError(428, "confirmation_required", f'cleanup needs "confirm": "{CONFIRM}"')
    paths, nbytes = _orphans(ctx)
    removed, failed = 0, []
    for p in paths:
        try:
            p.unlink()
            removed += 1
        except OSError as e:
            failed.append({"file": p.relative_to(ctx.store.root).as_posix(), "error": e.strerror or str(e)})
    ctx.db.add_event(None, "orphan_files_removed", {"by": "dashboard user", "removed": removed, "bytes": nbytes,
                                                    "failed": len(failed)})
    return {"files_removed": removed, "bytes_freed": nbytes, "file_errors": failed[:50]}


# ------------------------------------------------------------------------------------------------------- export
def _safe_name(s: str | None, default: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", (s or "").strip())[:80].strip("._")
    return s or default


def export_zip(ctx, filters: dict, *, heatmaps: bool = False, limit: int = MAX_ZIP_ITEMS) -> Path:
    """ZIP file (temporary, under ``<instance>/exports``; the caller removes it after sending) with
    ``inspections.csv`` (same columns as the CSV export), the original images (``images/``), optionally the heatmap
    overlays (``heatmaps/``) and ``manifest.json`` (filters, counts, time)."""
    from piad_ec.app.analytics import inspections_csv
    db, store = ctx.db, ctx.store
    total = db.count_items(**filters)
    if total == 0:
        raise DataError(404, "nothing_to_export", "no stored inspection matches the selection")
    if total > limit:
        raise DataError(413, "too_many", f"{total} inspections match; a ZIP export holds at most {limit} "
                        "(narrow the filters, or use the CSV export for the table only)")
    rows = db.export_rows(limit=limit, **filters)
    out_dir = store.root / "exports"
    out_dir.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="piad_export_", suffix=".zip", dir=out_dir)
    os.close(fd)
    missing = 0
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.writestr("inspections.csv", inspections_csv(rows, filters={k: v for k, v in filters.items()
                                                                          if k != "item_ids"},
                                                          total=total, preamble=True))
            for r in rows:
                it = db.item(r["item_id"])
                stem = f"{r['created_utc'][:19].replace(':', '').replace('-', '')}_{r['item_id'][:8]}_" \
                       f"{_safe_name(r['filename'], 'image')}"
                ip = _managed(store, it.get("image_ref"))
                if ip is not None and ip.exists():
                    name = stem if stem.lower().endswith(ip.suffix.lower()) else stem + ip.suffix
                    z.write(ip, f"images/{name}", compress_type=zipfile.ZIP_STORED)
                else:
                    missing += 1
                if heatmaps:
                    for rec in it["records"]:
                        ref = store.ref_from_uri(rec["heatmap_ref"])
                        if ref and not rec["late"]:
                            try:
                                png = store.render_heatmap(ref, it.get("image_ref"), overlay=True)
                                z.write(png, f"heatmaps/{stem.rsplit('.', 1)[0]}_{rec['role']}.png",
                                        compress_type=zipfile.ZIP_STORED)
                            except (OSError, ValueError):
                                missing += 1
            z.writestr("manifest.json", json.dumps(json_safe({
                "export": "PIAD-Inspect inspection export", "generated_utc": utc_now(),
                "filters": {k: (v if k != "item_ids" else f"{len(v)} selected") for k, v in filters.items()
                            if v is not None},
                "inspections": len(rows), "images_missing": missing, "heatmaps": heatmaps,
                "contents": {"inspections.csv": "one row per inspection (stored records)",
                             "images/": "original images as received",
                             "heatmaps/": "anomaly heatmap overlays (if requested)"}}), indent=2))
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Path(tmp)


def cleanup_exports(ctx, max_age_s: float = 3600.0) -> None:
    """Remove export files left behind (e.g. a download interrupted before the server could delete it)."""
    d = ctx.store.root / "exports"
    if not d.is_dir():
        return
    now = time.time()
    for p in d.glob("piad_export_*.zip"):
        try:
            if now - p.stat().st_mtime > max_age_s:
                p.unlink()
        except OSError:
            pass


__all__ = ["DataError", "storage_report", "delete", "cleanup_orphans", "export_zip", "cleanup_exports"]
