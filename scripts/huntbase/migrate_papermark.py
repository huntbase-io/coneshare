#!/usr/bin/env python3
"""
Move Huntbase's data rooms from Papermark to our Coneshare fork.

Papermark's API returns the structure (rooms, folders, documents, groups,
permissions and links) but not the files themselves, so the files come from a
local folder: either rooms downloaded from Papermark's dashboard or our own
source copies. The script matches them to Papermark's documents by name.

Steps (each one can be re-run; nothing is deleted on either side):

  1. export   Read Papermark into <work>/papermark.json.
  2. plan     Match every room document to a local file. Writes
              <work>/manifest.csv; fill in any blank local_path by hand and
              run plan again until nothing is missing.
  3. import   Create rooms, folders, documents and links in Coneshare. Writes
              <work>/state.json (Papermark id -> Coneshare id, so a re-run
              resumes), <work>/redirects.csv (Cloudflare Bulk Redirects) and
              <work>/report.md (everything that needs a person).
  4. verify   Check every migrated link shows the same folders and documents
              as its Papermark group.

Setup:
  pip install requests
  export PAPERMARK_TOKEN=...        # Papermark API token (read scopes are enough)
  export CONESHARE_URL=https://dataroom.huntbase.io
  export CONESHARE_API_KEY=cs_live_...   # Console > Settings > API keys, read_write
  # Only if Cloudflare Access protects the API:
  export CF_ACCESS_CLIENT_ID=... CF_ACCESS_CLIENT_SECRET=...

  python3 migrate_papermark.py export --work ./pm-migration
  python3 migrate_papermark.py plan   --work ./pm-migration --files ./papermark-files
  python3 migrate_papermark.py import --work ./pm-migration --dry-run
  python3 migrate_papermark.py import --work ./pm-migration
  python3 migrate_papermark.py verify --work ./pm-migration

Local files layout expected by `plan` (best effort; anything it can't place is
left blank in the manifest):

  <files>/<room name>/<folder>/<subfolder>/<document file>

Options:
  --room NAME        Only this room (repeatable). Default: every room.
  --all-links        Also migrate expired links. Default: only links that
                     have not expired.
  --old-host HOST    Host of the Papermark links for redirects.csv
                     (default data.huntbase.io).

How a Papermark group link maps:
  - Folder and document visibility comes from the group's permissions.
  - Audience: a group open to all visitors -> any verified email; otherwise the
    group's members and domains plus the link's own allow-list. A members-only
    group with nobody in it becomes an inactive link (listed in report.md).
  - Download stays off unless both the link and the item allowed it.

Running on the VM against http://localhost (CONESHARE_URL=http://127.0.0.1:<port>)
avoids Cloudflare's 100 MB upload limit for large videos.

The work folder holds investor email addresses. Keep it off shared drives and
delete it when the migration is signed off.
"""
import argparse
import csv
import datetime as dt
import json
import mimetypes
import os
import re
import sys
import time
import unicodedata
from urllib.parse import urlparse

try:
    import requests
except ImportError:  # pragma: no cover
    sys.exit("pip install requests")

PAPERMARK_API = os.environ.get("PAPERMARK_API", "https://api.papermark.com")

CTYPES = {
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".ppt": "application/vnd.ms-powerpoint",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".md": "text/markdown",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
MANIFEST_FIELDS = ["room", "folder", "document", "type", "pm_room_document_id", "local_path", "match"]


# --------------------------------------------------------------------------- helpers
def log(msg):
    print(msg, flush=True)


def load_json(path, default=None):
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def norm(name):
    """Comparable form of a file or document name: no extension, case, accents or punctuation."""
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    stem, ext = os.path.splitext(name)
    if ext.lower() in CTYPES or re.fullmatch(r"\.[a-z0-9]{2,4}", ext.lower() or ""):
        name = stem
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def is_expired(link):
    exp = link.get("expires_at")
    if not exp:
        return False
    return dt.datetime.fromisoformat(exp.replace("Z", "+00:00")) < dt.datetime.now(dt.timezone.utc)


def watermark_text(link):
    """Papermark watermark template -> Coneshare ({{email}} {{ip-address}} {{date}} {{time}})."""
    cfg = link.get("watermark_config") or {}
    text = (cfg.get("text") or "").strip() or "{{email}} · {{date}}"
    text = re.sub(r"\{\{\s*(ipAddress|ip_address|ip)\s*\}\}", "{{ip-address}}", text)
    text = re.sub(r"\{\{\s*link\s*\}\}", "", text)
    return re.sub(r"\s{2,}", " ", text).strip()


# --------------------------------------------------------------------------- Papermark (read only)
class Papermark:
    def __init__(self, token):
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})

    def get(self, path, **params):
        for attempt in range(8):
            r = self.s.get(PAPERMARK_API + path, params=params, timeout=60)
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", "30")) + 1
                log(f"   Papermark rate limit, waiting {wait}s")
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()

    def all(self, path):
        out, cursor = [], None
        while True:
            params = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            page = self.get(path, **params)
            out.extend(page.get("data", []))
            cursor = page.get("next_cursor")
            if not cursor:
                return out


def cmd_export(args):
    token = os.environ.get("PAPERMARK_TOKEN") or sys.exit("Set PAPERMARK_TOKEN")
    pm = Papermark(token)
    rooms = []
    for room in pm.all("/v1/datarooms"):
        if args.room and room["name"] not in args.room:
            continue
        rid = room["id"]
        log(f"Room: {room['name']}")
        room["folders"] = pm.all(f"/v1/datarooms/{rid}/folders")
        room["documents"] = pm.all(f"/v1/datarooms/{rid}/documents")
        room["groups"] = pm.all(f"/v1/datarooms/{rid}/groups")
        for g in room["groups"]:
            g["members"] = pm.all(f"/v1/datarooms/{rid}/groups/{g['id']}/members")
            g["permissions"] = pm.all(f"/v1/datarooms/{rid}/groups/{g['id']}/permissions")
        log(f"   {len(room['folders'])} folders, {len(room['documents'])} documents, {len(room['groups'])} groups")
        rooms.append(room)
    links = pm.all("/v1/links")
    room_ids = {r["id"] for r in rooms}
    room_links = [l for l in links if l.get("dataroom_id") in room_ids]
    doc_links = [l for l in links if l.get("target_type") == "document"]
    out = {
        "exported_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "rooms": rooms,
        "links": room_links,
        "document_links": doc_links,
    }
    os.makedirs(args.work, exist_ok=True)
    os.chmod(args.work, 0o700)
    save_json(os.path.join(args.work, "papermark.json"), out)
    live = sum(1 for l in room_links if not is_expired(l))
    log(f"Exported {len(rooms)} rooms, {len(room_links)} room links ({live} not expired), "
        f"{len(doc_links)} document links -> {args.work}/papermark.json")


# --------------------------------------------------------------------------- plan (match local files)
def folder_paths(room):
    """Papermark folder id -> list of folder names from the room root."""
    by_id = {f["id"]: f for f in room["folders"]}
    cache = {}

    def path(fid):
        if fid is None:
            return []
        if fid not in cache:
            f = by_id[fid]
            cache[fid] = path(f.get("parent_id")) + [f["name"]]
        return cache[fid]

    return {fid: path(fid) for fid in by_id}


def index_files(root):
    """Every file under root -> (relative dir parts normalised, normalised stem)."""
    out = []
    for dirpath, _, files in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        parts = [] if rel == "." else [norm(p) for p in rel.split(os.sep)]
        for fn in files:
            if fn.startswith(".") or fn.endswith((".tmp", ".crdownload")):
                continue
            out.append((parts, norm(fn), os.path.join(dirpath, fn)))
    return out


def match_file(files, room_name, folder_parts, doc_name):
    want_dir = [norm(room_name)] + [norm(p) for p in folder_parts]
    stem = norm(doc_name)
    same = [f for f in files if f[1] == stem]
    exact = [f for f in same if f[0] == want_dir]
    if len(exact) == 1:
        return exact[0][2], "path"
    no_room = [f for f in same if f[0] == want_dir[1:]]
    if len(no_room) == 1:
        return no_room[0][2], "path (no room folder)"
    in_room = [f for f in same if f[0][:1] == want_dir[:1]]
    if len(in_room) == 1:
        return in_room[0][2], "name in room"
    if len(same) == 1:
        return same[0][2], "name"
    return "", ("ambiguous: " + str(len(same))) if same else "missing"


def cmd_plan(args):
    data = load_json(os.path.join(args.work, "papermark.json")) or sys.exit("Run export first")
    mpath = os.path.join(args.work, "manifest.csv")
    previous = {}
    if os.path.exists(mpath):
        with open(mpath, newline="") as fh:
            previous = {r["pm_room_document_id"]: r for r in csv.DictReader(fh)}
    files = index_files(args.files) if args.files else []
    rows, missing = [], 0
    for room in data["rooms"]:
        if args.room and room["name"] not in args.room:
            continue
        paths = folder_paths(room)
        for d in room["documents"]:
            folder = paths.get(d.get("folder_id"), [])
            row = {
                "room": room["name"], "folder": "/".join(folder), "document": d["document_name"],
                "type": d["type"], "pm_room_document_id": d["id"], "local_path": "", "match": "",
            }
            prev = previous.get(d["id"])
            if prev and prev.get("local_path") and os.path.exists(prev["local_path"]):
                row["local_path"], row["match"] = prev["local_path"], prev.get("match") or "manual"
            elif d["type"] == "link":
                row["match"] = "external link: not uploaded (see report)"
            elif files:
                row["local_path"], row["match"] = match_file(files, room["name"], folder, d["document_name"])
            else:
                row["match"] = "missing"
            if d["type"] != "link" and not row["local_path"]:
                missing += 1
            rows.append(row)
    with open(mpath, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS)
        w.writeheader()
        w.writerows(rows)
    os.chmod(mpath, 0o600)
    total = sum(1 for r in rows if r["type"] != "link")
    log(f"{total - missing} of {total} files matched; {missing} missing -> {mpath}")
    for r in rows:
        if r["type"] != "link" and not r["local_path"]:
            log(f"   MISSING  {r['room']} / {r['folder'] or '(root)'} / {r['document']}  [{r['match']}]")
    if missing:
        log("Fill in local_path for these rows (or add the files and re-run plan).")


# --------------------------------------------------------------------------- Coneshare
class Coneshare:
    def __init__(self, base, key, dry_run=False):
        self.base = base.rstrip("/")
        self.api = self.base + "/api/v1"
        self.dry = dry_run
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {key}"
        cf_id, cf_secret = os.environ.get("CF_ACCESS_CLIENT_ID"), os.environ.get("CF_ACCESS_CLIENT_SECRET")
        if cf_id and cf_secret:
            self.s.headers.update({"CF-Access-Client-Id": cf_id, "CF-Access-Client-Secret": cf_secret})
        self._fake = 0

    def req(self, method, path, ok=(200, 201, 202, 204), **kw):
        url = path if path.startswith("http") else self.api + path
        for _ in range(8):
            r = self.s.request(method, url, timeout=300, **kw)
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", "5")) + 1
                log(f"   Coneshare rate limit, waiting {wait}s")
                time.sleep(wait)
                continue
            break
        if r.status_code not in ok:
            raise SystemExit(f"{method} {path} -> {r.status_code} {r.text[:500]}")
        return r.json() if r.content and "json" in r.headers.get("Content-Type", "") else {}

    def get(self, p, **kw):
        return self.req("GET", p, **kw)

    def write(self, method, p, **kw):
        if self.dry:
            self._fake += 1
            return {"id": f"dry-{self._fake}", "document_id": f"dry-doc-{self._fake}", "slug": f"dry{self._fake}",
                    "url": f"{self.base}/view/dry{self._fake}", "dataroom_settings": []}
        return self.req(method, p, **kw)

    def put_file(self, upload_url, path, ctype):
        if self.dry:
            return
        u = urlparse(upload_url)
        if u.path.startswith("/files/"):  # local storage: send through the same host we talk to
            upload_url = self.base + u.path + (f"?{u.query}" if u.query else "")
        with open(path, "rb") as fh:
            r = self.s.put(upload_url, data=fh, headers={"Content-Type": ctype}, timeout=3600)
        if r.status_code not in (200, 201, 204):
            raise SystemExit(f"PUT {u.path} -> {r.status_code} {r.text[:300]}")

    def wait_ready(self, document_id, timeout=900):
        if self.dry:
            return "ready"
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = self.get(f"/documents/{document_id}/status/").get("status")
            if st in ("ready", "failed"):
                return st
            time.sleep(3)
        return "timeout"


def link_body(link, group, room_cs_id, notes):
    emails = list(link.get("allow_list") or [])
    if group and not group.get("allow_all"):
        for m in group.get("members", []):
            e = m if isinstance(m, str) else (m.get("email") or "")
            if e:
                emails.append(e)
        for d in group.get("domains") or []:
            emails.append(d if d.startswith("@") else "@" + d)
    seen, audience = set(), []
    for e in emails:
        e = e.strip().lower()
        if e and e not in seen:
            seen.add(e)
            audience.append(e)
    name = link.get("name") or (group or {}).get("name") or "Migrated link"
    if link.get("deny_list"):
        notes.append(f"- **{name}**: Papermark deny-list ({len(link['deny_list'])} entries) not migrated; Coneshare has no deny-list.")
    if link.get("is_password_protected"):
        notes.append(f"- **{name}**: password not migrated (Papermark doesn't return it); set one by hand if needed.")
    if link.get("enable_agreement"):
        notes.append(f"- **{name}**: NDA agreement in Papermark; add the NDA text to the Coneshare link by hand.")
    if link.get("welcome_message"):
        notes.append(f"- **{name}**: welcome message not migrated (no per-link welcome in Coneshare).")
    body = {
        "dataroom": room_cs_id,
        "name": name,
        "requires_email": bool(link.get("email_protected", True)),
        "requires_email_verification": bool(link.get("email_authenticated", True)),
        "allow_download": bool(link.get("allow_download")),
        "enable_watermark": bool(link.get("enable_watermark")),
        "watermark_text": watermark_text(link) if link.get("enable_watermark") else "",
        "receive_email_notification": bool(link.get("enable_notification", True)),
        "enable_qna": False,
        "expires_at": link.get("expires_at"),
        "audience_mode": "allowlist" if audience else "anyone",
    }
    if audience:
        body["audience_emails"] = audience
    elif group and not group.get("allow_all"):
        # A members-only group with nobody in it: nobody could open it in Papermark.
        # Keep it that way rather than opening it to any verified email.
        body["is_active"] = False
        notes.append(f"- **{name}**: group '{group.get('name')}' has no members or domains; "
                     "link created inactive. Add people and activate it if it's still needed.")
    return body


def cmd_import(args):
    work = args.work
    data = load_json(os.path.join(work, "papermark.json")) or sys.exit("Run export first")
    mpath = os.path.join(work, "manifest.csv")
    if not os.path.exists(mpath):
        sys.exit("Run plan first")
    with open(mpath, newline="") as fh:
        manifest = {r["pm_room_document_id"]: r for r in csv.DictReader(fh)}
    base = os.environ.get("CONESHARE_URL") or sys.exit("Set CONESHARE_URL")
    key = os.environ.get("CONESHARE_API_KEY") or sys.exit("Set CONESHARE_API_KEY")
    cs = Coneshare(base, key, dry_run=args.dry_run)
    spath = os.path.join(work, "state.json" if not args.dry_run else "state.dry-run.json")
    state = load_json(spath, {"rooms": {}, "folders": {}, "documents": {}, "links": {}})
    report = [f"# Papermark migration report ({dt.date.today().isoformat()})", ""]
    notes = []
    if args.dry_run:
        log("DRY RUN: nothing is written to Coneshare.")
        report.append("**Dry run.** Nothing was written.\n")

    missing = [r for r in manifest.values() if r["type"] != "link" and not r["local_path"]
               and (not args.room or r["room"] in args.room)]
    if missing and not args.allow_missing:
        sys.exit(f"{len(missing)} documents have no local file. Fix manifest.csv (see `plan`) "
                 "or pass --allow-missing to skip them.")

    ext_links, failed, skipped_docs = [], [], []
    for room in data["rooms"]:
        if args.room and room["name"] not in args.room:
            continue
        log(f"\nRoom: {room['name']}")
        # ---- room
        cs_room = state["rooms"].get(room["id"])
        if not cs_room:
            cs_room = cs.write("POST", "/datarooms/", json={"name": room["name"]})["id"]
            state["rooms"][room["id"]] = cs_room
            save_json(spath, state)
            log(f"   created room")
        # ---- folders, parents first
        pending = list(room["folders"])
        while pending:
            progressed = False
            for f in list(pending):
                parent = f.get("parent_id")
                if parent and parent not in state["folders"]:
                    continue
                if f["id"] not in state["folders"]:
                    r = cs.write("POST", "/dataroom-folders/", json={
                        "dataroom": cs_room, "name": f["name"],
                        "parent": state["folders"][parent] if parent else None})
                    state["folders"][f["id"]] = r["id"]
                    save_json(spath, state)
                pending.remove(f)
                progressed = True
            if not progressed:
                sys.exit(f"Folder tree has an orphan: {[f['name'] for f in pending]}")
        log(f"   {len(room['folders'])} folders ready")
        # ---- documents
        new = 0
        for d in room["documents"]:
            if d["id"] in state["documents"]:
                continue
            row = manifest.get(d["id"], {})
            if d["type"] == "link":
                ext_links.append((room["name"], row.get("folder") or "", d["document_name"], d.get("url") or ""))
                continue
            src = row.get("local_path")
            if not src or not os.path.exists(src):
                skipped_docs.append((room["name"], row.get("folder") or "", d["document_name"]))
                continue
            ext = os.path.splitext(src)[1].lower()
            ctype = CTYPES.get(ext) or mimetypes.guess_type(src)[0] or "application/octet-stream"
            folder_cs = state["folders"].get(d.get("folder_id")) if d.get("folder_id") else None
            fname = os.path.basename(src)
            rq = cs.write("POST", f"/datarooms/{cs_room}/uploads/request/", json={
                "file_name": fname, "file_size": os.path.getsize(src), "destination_folder_id": folder_cs})
            if not args.dry_run:
                cs.put_file(rq["upload_url"], src, ctype)
            fin = cs.write("POST", f"/datarooms/{cs_room}/uploads/finalize/", json={
                "storage_key": rq.get("storage_key"), "unique_name": rq.get("unique_name"),
                "content_type": ctype, "destination_folder_id": folder_cs})
            # Keep Papermark's display name.
            if not args.dry_run and fin.get("name") != d["document_name"]:
                cs.write("PATCH", f"/dataroom-documents/{fin['id']}/", json={"name": d["document_name"]})
            state["documents"][d["id"]] = {"dataroom_document": fin["id"], "document": fin.get("document_id")}
            save_json(spath, state)
            new += 1
            log(f"   uploaded {d['document_name']} ({os.path.getsize(src) // 1024} KB)")
        # Wait for processing so links don't point at half-converted files.
        for d in room["documents"]:
            ent = state["documents"].get(d["id"])
            if ent and ent.get("document") and not ent.get("ready"):
                st = cs.wait_ready(ent["document"])
                if st != "ready":
                    failed.append((room["name"], d["document_name"], st))
                else:
                    ent["ready"] = True
                    save_json(spath, state)
        log(f"   {new} documents uploaded this run")

        # ---- links (after all content, so per-item visibility covers everything)
        groups = {g["id"]: g for g in room["groups"]}
        pm_to_cs_item = {}
        for pm_id, cs_id in state["folders"].items():
            pm_to_cs_item[("folder", cs_id)] = pm_id
        for pm_id, ent in state["documents"].items():
            pm_to_cs_item[("document", ent["dataroom_document"])] = pm_id
        for link in data["links"]:
            if link.get("dataroom_id") != room["id"]:
                continue
            if is_expired(link) and not args.all_links:
                continue
            if link["id"] in state["links"]:
                continue
            group = groups.get(link.get("group_id")) if link.get("audience_type") == "group" else None
            body = link_body(link, group, cs_room, notes)
            created = cs.write("POST", "/share-links/", json=body)
            # Per-item visibility from the Papermark group's permissions.
            if group and not args.dry_run:
                perms = {p["item_id"]: p for p in group.get("permissions", [])}
                full = cs.get(f"/share-links/{created['id']}/")
                patch = []
                for s in full.get("dataroom_settings", []):
                    if s.get("dataroom_folder"):
                        pm_id = pm_to_cs_item.get(("folder", s["dataroom_folder"]))
                    else:
                        pm_id = pm_to_cs_item.get(("document", s.get("dataroom_document")))
                    p = perms.get(pm_id)
                    visible = bool(p and p.get("can_view"))
                    patch.append({"id": s["id"], "is_visible": visible,
                                  "allow_download": bool(p and p.get("can_download")) and body["allow_download"]})
                if patch:
                    cs.write("PATCH", f"/share-links/{created['id']}/dataroom-settings/", json=patch)
            state["links"][link["id"]] = {
                "id": created["id"], "slug": created.get("slug"), "url": created.get("url"),
                "old_url": link.get("url"), "old_slug": link.get("slug"), "old_domain": link.get("domain"),
                "name": body["name"], "group": (group or {}).get("name"), "room": room["name"],
            }
            save_json(spath, state)
            log(f"   link: {body['name']} -> {created.get('url')}")

    # ---- redirects for Cloudflare Bulk Redirects
    rpath = os.path.join(work, "redirects.csv")
    with open(rpath, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["source_url", "target_url", "status_code", "preserve_query_string"])
        for ent in state["links"].values():
            if ent.get("old_domain") == args.old_host and ent.get("old_slug"):
                w.writerow([f"{args.old_host}/{ent['old_slug']}", ent["url"], 301, "false"])
    os.chmod(rpath, 0o600)

    # ---- document-level Papermark links (not room links)
    live_doc_links = [l for l in data.get("document_links", []) if not is_expired(l)]

    report += ["## Links created", "",
               "| Room | Link | Group | Old address | New address |", "|---|---|---|---|---|"]
    for ent in state["links"].values():
        report.append(f"| {ent['room']} | {ent['name']} | {ent.get('group') or ''} | {ent.get('old_url') or ''} | {ent['url']} |")
    report += ["", "## Needs a person", ""]
    if skipped_docs:
        report.append(f"### Documents with no local file ({len(skipped_docs)}): not uploaded")
        report += [f"- {r} / {f or '(root)'} / {n}" for r, f, n in skipped_docs]
        report.append("")
    if failed:
        report.append("### Documents that failed processing")
        report += [f"- {r} / {n}: {st}" for r, n, st in failed]
        report.append("")
    if ext_links:
        report.append("### External-link documents (Coneshare has no link documents)")
        report.append("Put these in a 'Start here' PDF in the room:")
        report += [f"- {r} / {f or '(root)'} / {n}: {u}" for r, f, n, u in ext_links]
        report.append("")
    if live_doc_links:
        report.append(f"### Single-document links ({len(live_doc_links)} not expired): not migrated")
        report.append("Upload the document in Coneshare and create a document link by hand:")
        report += [f"- {l.get('name') or l['id']}: {l.get('url')}" for l in live_doc_links]
        report.append("")
    report += ["### Link settings that didn't carry over (links created this run)", ""] + (notes or ["- None"])
    report += ["", "## Not migrated by design", "",
               "- View history and per-page analytics (export from Papermark before cancelling).",
               "- Verified-visitor status: investors verify their email again on first visit.",
               "- Q&A threads (Q&A is off on every migrated link).",
               "- Video is not watermarked or download-protected in Coneshare.", ""]
    with open(os.path.join(work, "report.md"), "w") as fh:
        fh.write("\n".join(report) + "\n")
    os.chmod(os.path.join(work, "report.md"), 0o600)
    log(f"\nDone. {len(state['links'])} links. See {work}/report.md and {rpath}.")


# --------------------------------------------------------------------------- verify
def cmd_verify(args):
    data = load_json(os.path.join(args.work, "papermark.json")) or sys.exit("Run export first")
    state = load_json(os.path.join(args.work, "state.json")) or sys.exit("Run import first")
    cs = Coneshare(os.environ.get("CONESHARE_URL") or sys.exit("Set CONESHARE_URL"),
                   os.environ.get("CONESHARE_API_KEY") or sys.exit("Set CONESHARE_API_KEY"))
    cs_to_pm = {("folder", v): k for k, v in state["folders"].items()}
    cs_to_pm.update({("document", v["dataroom_document"]): k for k, v in state["documents"].items()})
    links = {l["id"]: l for l in data["links"]}
    groups = {g["id"]: g for r in data["rooms"] for g in r["groups"]}
    bad = 0
    for pm_id, ent in state["links"].items():
        link = links[pm_id]
        group = groups.get(link.get("group_id")) if link.get("audience_type") == "group" else None
        full = cs.get(f"/share-links/{ent['id']}/")
        issues = []
        if not full.get("requires_email_verification") and link.get("email_authenticated"):
            issues.append("email verification off")
        if full.get("allow_download") and not link.get("allow_download"):
            issues.append("download on")
        if group and link.get("allow_list") is not None and not group.get("allow_all") \
                and full.get("audience_mode") != "allowlist" and full.get("is_active"):
            issues.append("members-only group link is open to anyone")
        if group:
            perms = {p["item_id"]: p.get("can_view") for p in group.get("permissions", [])}
            for s in full.get("dataroom_settings", []):
                kind = "folder" if s.get("dataroom_folder") else "document"
                pm_item = cs_to_pm.get((kind, s.get("dataroom_folder") or s.get("dataroom_document")))
                if pm_item is None:
                    if s.get("is_visible"):
                        issues.append(f"{kind} not from Papermark is visible")
                    continue
                if bool(perms.get(pm_item)) != bool(s.get("is_visible")):
                    issues.append(f"{kind} visibility differs")
        status = "OK " if not issues else "BAD"
        bad += bool(issues)
        log(f"{status} {ent['room']} / {ent['name']}" + (f": {sorted(set(issues))}" if issues else ""))
    log(f"\n{len(state['links']) - bad} of {len(state['links'])} links match Papermark.")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["export", "plan", "import", "verify"])
    ap.add_argument("--work", default="./pm-migration", help="Working folder (holds investor emails: keep private)")
    ap.add_argument("--files", help="Local folder with the room files (plan)")
    ap.add_argument("--room", action="append", help="Only this room (repeatable)")
    ap.add_argument("--all-links", action="store_true", help="Also migrate expired links")
    ap.add_argument("--allow-missing", action="store_true", help="Import even if some files are missing")
    ap.add_argument("--dry-run", action="store_true", help="import: show what would happen, write nothing")
    ap.add_argument("--old-host", default="data.huntbase.io", help="Host of old Papermark links (redirects.csv)")
    args = ap.parse_args()
    return {"export": cmd_export, "plan": cmd_plan, "import": cmd_import, "verify": cmd_verify}[args.command](args) or 0


if __name__ == "__main__":
    sys.exit(main())
