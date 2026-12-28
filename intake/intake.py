"""
Receiving side of the blueprint: every source puts a PENDING item in one queue, and nothing reaches the
dose record until a person has checked the patient and the values.
  Orthanc (DICOM server) / DICOM file  ->  queue
  dose-page image / camera photo -> OCR ->  queue
OCR runs on this computer (RapidOCR); no patient data is sent anywhere.
"""
import base64
import datetime as dt
import hashlib
import io
import json
import re
import urllib.request

import dose_core as dc

DOSE_KEYS = ("ctdivol_mgy", "dlp_mgycm", "dap_gycm2", "air_kerma_mgy", "fluoro_time_min")


def init(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS inbox(
      id INTEGER PRIMARY KEY AUTOINCREMENT, received TEXT, via TEXT, uid TEXT,
      payload TEXT, image BLOB, status TEXT DEFAULT 'pending');
    CREATE TABLE IF NOT EXISTS intake_state(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS intake_seen(uid TEXT PRIMARY KEY, item_id INTEGER);""")
    have = [r[1] for r in conn.execute("PRAGMA table_info(inbox)")]
    for col in ("study", "kind"):     # which study, and: report / images / page
        if col not in have:
            conn.execute(f"ALTER TABLE inbox ADD COLUMN {col} TEXT")
    conn.commit()


def pending(conn):
    return conn.execute("SELECT * FROM inbox WHERE status='pending' ORDER BY id").fetchall()


def add_item(conn, via, data, uid="", image=None, study="", kind=""):
    """Queue one item. Returns False if the same file/image is already queued or saved."""
    if uid and (conn.execute("SELECT 1 FROM inbox WHERE uid=? AND status='pending'", (uid,)).fetchone()
                or conn.execute("SELECT 1 FROM exams WHERE source_uid=?", (uid,)).fetchone()):
        return False
    cur = conn.execute("INSERT INTO inbox(received, via, uid, payload, image, study, kind) VALUES (?,?,?,?,?,?,?)",
                       (dt.datetime.now().strftime(dc.TS_FMT), via, uid, json.dumps(data), image, study, kind))
    if uid:
        conn.execute("INSERT OR REPLACE INTO intake_seen VALUES (?,?)", (uid, cur.lastrowid))
    conn.commit()
    return True


def close_item(conn, item_id, status):
    """Mark saved / rejected and delete the stored photo."""
    if status != "saved":              # a rejected file may be sent again
        conn.execute("DELETE FROM intake_seen WHERE item_id=?", (item_id,))
    conn.execute("UPDATE inbox SET status=?, image=NULL, payload='{}' WHERE id=?", (status, item_id))
    conn.commit()


# ------------------------------------------------------------------ DICOM ----
def from_dicom(conn, fileobj, via="dicom"):
    """Returns 'queued', 'combined', 'duplicate' or 'no dose' (e.g. an ordinary CT image slice).
    A dose report is used as it is. X-ray images of one study are added into one item. A dose page
    stored as a picture (secondary capture) is read by OCR."""
    import pydicom
    raw = fileobj.read()
    ds = pydicom.dcmread(io.BytesIO(raw), force=True)
    info = dc.parse_dicom_dose(io.BytesIO(raw))
    f, uid = info["found"], info["source_uid"]
    study, kind_of = str(ds.get("StudyInstanceUID", "")), str(ds.get("Modality", ""))
    if uid and (conn.execute("SELECT 1 FROM intake_seen WHERE uid=?", (uid,)).fetchone()
                or conn.execute("SELECT 1 FROM exams WHERE source_uid=?", (uid,)).fetchone()):
        return "duplicate"
    totals = any(f.get(k) for k in ("dlp_mgycm", "dap_gycm2", "air_kerma_mgy"))
    page = not totals and str(ds.get("SOPClassUID", "")).startswith("1.2.840.10008.5.1.4.1.1.7")
    if not (totals or page):
        return "no dose"
    when = info["exam_datetime"]
    data = {k: info.get(k) for k in ("patient_id", "modality", "region", "machine", "dob", "sex", "weight_kg")}
    data.update(f, exam_datetime=when.strftime(dc.TS_FMT) if when else None, notes=[])
    image = None
    if page:
        image = _page_png(ds)
        read, notes = parse_dose_boxes(ocr_boxes(image))
        if not any(read.get(k) for k in DOSE_KEYS):
            return "no dose"
        seen_id = read.pop("patient_id", None)
        if seen_id and data["patient_id"] and seen_id != str(data["patient_id"]).upper():
            notes.append(f"The picture shows patient ID {seen_id} but the file says {data['patient_id']}. Check.")
        data["patient_id"] = data["patient_id"] or seen_id
        data["modality"] = read.pop("modality", None) or data["modality"]
        data.update(read)
        data["notes"] = notes
    kind = "page" if page else "report" if kind_of == "SR" else "images" if kind_of in ("CR", "DX") else ""

    # the same study must not be counted twice
    earlier = conn.execute("SELECT * FROM inbox WHERE study=? AND study<>'' AND status IN ('pending','saved')",
                           (study,)).fetchall()
    if kind in ("page", "images") and any(r["kind"] == "report" for r in earlier):
        return "duplicate"
    if kind == "report":
        for r in earlier:
            if r["kind"] in ("page", "images") and r["status"] == "pending":
                close_item(conn, r["id"], "superseded")
    if any(r["status"] == "saved" for r in earlier):
        data["notes"].append("An exam from this study is already saved. Check that this dose is not counted twice.")

    if kind == "images" and f.get("dap_gycm2"):
        # one exposure may be stored twice (raw and processed): identify the exposure, not the file
        event = str(ds.get("IrradiationEventUID", "")) or "|".join(
            str(ds.get(k, "")) for k in ("AcquisitionDate", "AcquisitionTime")) + f"|{f['dap_gycm2']}"
        if event.startswith("||"):
            event = uid
        for r in earlier:
            old = json.loads(r["payload"]) if r["status"] == "pending" else {}
            if r["kind"] == "images" and r["status"] == "pending" and all(
                    old.get(k) == data.get(k) for k in ("patient_id", "modality", "region")):
                if event not in old["events"]:
                    old["events"].append(event)
                    old["dap_gycm2"] = round(old["dap_gycm2"] + f["dap_gycm2"], 4)
                old["notes"] = [n for n in old["notes"] if "exposures" not in n] + [
                    f"{len(old['events'])} exposures of one study added together. Check that all have arrived."]
                conn.execute("UPDATE inbox SET payload=? WHERE id=?", (json.dumps(old), r["id"]))
                conn.execute("INSERT OR REPLACE INTO intake_seen VALUES (?,?)", (uid, r["id"]))
                conn.commit()
                return "combined"
        data["events"] = [event]
    return "queued" if add_item(conn, via, data, uid, image, study, kind) else "duplicate"


def _page_png(ds):
    """The picture inside a DICOM secondary capture, as PNG bytes."""
    import numpy as np
    from PIL import Image
    a = ds.pixel_array
    if a.ndim == 4 or (a.ndim == 3 and a.shape[-1] != 3):      # several frames: take the first
        a = a[0]
    if a.dtype != np.uint8:
        a = a.astype(float)
        a = ((a - a.min()) / max(a.max() - a.min(), 1) * 255).astype(np.uint8)
    if ds.get("PhotometricInterpretation", "") == "MONOCHROME1":
        a = 255 - a
    buf = io.BytesIO()
    Image.fromarray(a).save(buf, "PNG")
    return buf.getvalue()


def pull_orthanc(conn, url, user="", password="", max_batches=50):
    """Fetch instances that arrived in Orthanc since the last pull (REST API /changes)."""
    url = url.rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ValueError("The address must start with http:// or https://")

    def get(path):
        req = urllib.request.Request(url + path)
        if user:
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            req.add_header("Authorization", "Basic " + token)
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read()

    key = "orthanc_seq:" + url
    row = conn.execute("SELECT value FROM intake_state WHERE key=?", (key,)).fetchone()
    seq = int(row["value"]) if row else 0
    counts = {"queued": 0, "combined": 0, "duplicate": 0, "no dose": 0, "unreadable": 0}
    for _ in range(max_batches):
        page = json.loads(get(f"/changes?since={seq}&limit=100"))
        for ch in page["Changes"]:
            if ch["ChangeType"] != "NewInstance":
                continue
            raw = get(f"/instances/{ch['ID']}/file")     # a network error stops here, so nothing is skipped
            try:
                counts[from_dicom(conn, io.BytesIO(raw), "orthanc")] += 1
            except ImportError:
                raise        # OCR not installed: stop, so that nothing is skipped
            except Exception:
                counts["unreadable"] += 1
        seq = page["Last"]
        conn.execute("INSERT OR REPLACE INTO intake_state VALUES (?,?)", (key, str(seq)))
        conn.commit()
        if page["Done"]:
            break
    return counts


def get_config(conn):
    """Orthanc connection saved by the administrator."""
    init(conn)
    rows = conn.execute("SELECT key, value FROM intake_state WHERE key LIKE 'cfg_%'").fetchall()
    c = {"url": "", "user": "", "password": ""}
    c.update({r["key"][4:]: r["value"] for r in rows})
    import os
    if os.environ.get("ORTHANC_PASSWORD"):      # preferred: the password never touches the database
        c["password"] = os.environ["ORTHANC_PASSWORD"]
    return c


def save_config(conn, actor, url, user, password):
    """A blank password keeps the stored one, but only while address and username are unchanged."""
    old = get_config(conn)
    url, user = url.strip().rstrip("/"), user.strip()
    if url and not url.startswith(("http://", "https://")):
        raise ValueError("The address must start with http:// or https://")
    if not password and (url, user) == (old["url"], old["user"]):
        password = old["password"]
    import os
    stored_pw = "" if os.environ.get("ORTHANC_PASSWORD") else (password if user else "")
    for k, v in (("url", url), ("user", user), ("password", stored_pw)):
        conn.execute("INSERT OR REPLACE INTO intake_state VALUES (?,?)", ("cfg_" + k, v))
    conn.commit()
    dc.audit(conn, actor, "orthanc_settings", f"url={url} user={user}")   # never log the password


def fetch_as(conn, signed_in, entered_id, entered_password):
    """The person fetching re-enters their own ID and password, then the saved connection is used."""
    import auth
    if entered_id.strip().lower() != signed_in.lower():
        raise PermissionError("Enter your own ID, the one you are signed in with.")
    person, message = auth.authenticate(conn, signed_in, entered_password)
    if not person:
        raise PermissionError(message)
    c = get_config(conn)
    if not c["url"]:
        raise ValueError("No Orthanc address yet. Ask the administrator to set it in Settings.")
    counts = pull_orthanc(conn, c["url"], c["user"], c["password"])
    dc.audit(conn, signed_in, "orthanc_fetch", str(counts))
    return counts


# -------------------------------------------------------------------- OCR ----
_engine = None


def ocr_boxes(image_bytes):
    """[(text, x_centre, y_centre, height)] for every piece of text in the picture."""
    global _engine
    import numpy as np
    from PIL import Image, ImageOps
    from rapidocr_onnxruntime import RapidOCR
    if _engine is None:
        _engine = RapidOCR()
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("RGB")
    if img.width < 1200:
        img = img.resize((img.width * 2, img.height * 2))
    result, _ = _engine(np.array(img)[:, :, ::-1])
    out = []
    for box, text, _score in result or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        out.append((text, sum(xs) / 4, sum(ys) / 4, max(ys) - min(ys)))
    return out


def _lines(boxes):
    rows = []
    for b in sorted(boxes, key=lambda b: b[2]):
        if rows and abs(b[2] - rows[-1][-1][2]) < 0.6 * max(b[3], rows[-1][-1][3]):
            rows[-1].append(b)
        else:
            rows.append([b])
    return [" ".join(x[0] for x in sorted(r, key=lambda b: b[1])) for r in rows]


def _clean(line):
    s = line.lower().replace("\u00b2", "2").replace("\u00b5", "u").replace("\u03bc", "u").replace("\uff1a", ":")
    return re.sub(r"(?<=\d),(?=\d{3})", "", s)


_DAP_UNITS = {"ugym2": 0.01, "mgym2": 10.0, "cgycm2": 0.01, "dgycm2": 0.1, "mgycm2": 0.001, "gycm2": 1.0}


def parse_dose_boxes(boxes):
    """Best-effort reading of a dose summary page. Anything unsure is left empty for the person to type."""
    out, notes = {}, []
    for line in map(_clean, _lines(boxes)):
        m = re.search(r"patient\s*id\s*[:#]?\s*([a-z0-9][a-z0-9\-/]*)", line)
        if m:
            out["patient_id"] = m.group(1).upper()
        # remove unit labels so their digits are not mistaken for values
        bare = re.sub(r"\(?\bm\s*gy\s*[.\-*\u00b7 ]?\s*cm\b\)?|\(mgy\)", " ", line)
        m = re.search(r"total\s*dlp\D{0,12}?(\d+(?:\.\d+)?)", bare)
        if m:
            out["dlp_mgycm"] = float(m.group(1))
        m = re.search(r"ctd[il1|]\s*vo[l1i]\s*[:=]?\s*(\d+(?:\.\d+)?)", bare)
        if m:
            out["ctdivol_mgy"] = float(m.group(1))
        m = re.search(r"(?:\bdap\b|\bkap\b|dose area product)\D{0,12}?(\d+(?:\.\d+)?)(.*)", line)
        if m:
            unit = re.sub(r"[^a-z0-9]", "", m.group(2))
            factor = next((v for k, v in _DAP_UNITS.items() if unit.startswith(k)), None)
            if factor is None:
                notes.append(f"DAP {m.group(1)} found but its unit was not recognised: type it in Gy.cm2.")
            else:
                out["dap_gycm2"] = round(float(m.group(1)) * factor, 4)
        m = re.search(r"(?:air kerma|cumulative dose|dose \(rp\))\D{0,12}?(\d+(?:\.\d+)?)\s*(m?gy)\b", line)
        if m:
            out["air_kerma_mgy"] = float(m.group(1)) * (1 if m.group(2) == "mgy" else 1000)
        m = re.search(r"fluoro(?:scopy)?\s*time\D{0,6}?(\d+):(\d\d)", line)
        if m:
            out["fluoro_time_min"] = round(int(m.group(1)) + int(m.group(2)) / 60, 2)
    # CT dose tables: take the highest number printed under the CTDIvol column heading
    head = next((b for b in boxes if re.search(r"ctd[il1|]", b[0].lower()) and not re.search(r"\d", b[0])), None)
    if head and "ctdivol_mgy" not in out:
        col = [float(b[0]) for b in boxes if b[2] > head[2] and abs(b[1] - head[1]) < 3 * head[3]
               and re.fullmatch(r"\d+\.\d+", b[0].strip())]
        if col:
            out["ctdivol_mgy"] = max(col)
    if "dlp_mgycm" not in out:
        notes.append("No 'Total DLP' was read. For a CT exam, type it from the image.")
    if "dlp_mgycm" in out or "ctdivol_mgy" in out:
        out["modality"] = "CT"
        notes = [n for n in notes if "Total DLP" not in n or "dlp_mgycm" not in out]
    return out, notes


def from_image(conn, image_bytes, via="image"):
    data, notes = parse_dose_boxes(ocr_boxes(image_bytes))
    data["notes"] = notes
    uid = "img-" + hashlib.sha256(image_bytes).hexdigest()[:32]
    return add_item(conn, via, data, uid, image_bytes)
