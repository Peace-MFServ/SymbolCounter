"""
Install pack: the doors on a door schedule, pinned on the floor plans for the
engineer fitting them.

The schedule (Excel, .csv, or a PDF such as a supplier's quote) says exactly
which doors; only those are looked for on the plans, and nothing else is
marked. EX06 on the schedule finds EX.06 or EX-6 on a plan. A door in the
schedule that is on no plan is listed as not found, in red, on the pack's
first page: never just missing.

Out comes one PDF for a phone: a list of the doors, each linked to its pin,
then the plan sheets with a see-through ring round each door's number, so the
door and its hanging still show, and the number again on a label out to the side. Nothing is kept for long: the files sit in a folder for
a day so the pack can be downloaded, then go.
"""
import json
import re
import secrets
import shutil
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

import auth

router = APIRouter(prefix="/api/install-pack", tags=["install"], dependencies=[Depends(auth.get_current_user)])
ROOT = Path("uploads") / "install"
KEEP_SECONDS = 24 * 3600
MAX_PLANS = 30
NAVY = (0 / 255, 56 / 255, 123 / 255)
ORANGE = (237 / 255, 110 / 255, 2 / 255)
RED = (180 / 255, 71 / 255, 14 / 255)
INK = (16 / 255, 25 / 255, 34 / 255)
MUTED = (87 / 255, 100 / 255, 111 / 255)

_REFLIKE = re.compile(r"^[A-Z]{1,4}[-./]?\d{1,4}[A-Z]?$", re.I)


def norm(ref: str) -> str:
    """EX06, EX.06, EX-6 and ex 06 are the one door."""
    s = re.sub(r"[^A-Z0-9]", "", (ref or "").upper())
    m = re.fullmatch(r"([A-Z]*)0*(\d+)([A-Z]*)", s)
    return f"{m.group(1)}{m.group(2)}{m.group(3)}" if m else s


# ── The schedule ──────────────────────────────────────────────────────────────
def doors_from_pdf(data: bytes) -> list[dict]:
    """The door references in a PDF schedule: the column (or, on a sheet turned on
    its side, the row) of reference-like codes that are all different. Codes that
    repeat down a column (EPN900, the same panic bar on every door) are not doors."""
    import pymupdf
    doc = pymupdf.open(stream=data, filetype="pdf")
    best = None
    for pno in range(len(doc)):
        words = [w for w in doc[pno].get_text("words") if _REFLIKE.match(w[4])]
        for axis in (0, 1):                     # a column (same x) or, turned, a row (same y)
            groups = defaultdict(list)
            for w in words:
                groups[round(w[axis] / 6)].append(w)
            # neighbouring bins are the same column, a point either side
            for k in sorted(groups):
                ws = groups[k] + groups.get(k + 1, [])
                texts = [w[4].upper() for w in ws]
                uniq = len(set(texts))
                if uniq < 2 or uniq < 0.9 * len(texts):
                    continue
                score = uniq
                if best is None or score > best[0]:
                    best = (score, pno, axis, ws)
    if not best:
        return []
    seen, out = set(), []
    # the rest of the pages: the same column carries on
    _, pno0, axis, ws0 = best
    pos = sum(w[axis] for w in ws0) / len(ws0)
    shapes = {re.sub(r"\d+", "#", re.sub(r"[-./]", "", w[4].upper())) for w in ws0}
    for pno in range(len(doc)):
        for w in sorted(doc[pno].get_text("words"), key=lambda w: (w[1 - axis], w[axis])):
            if not _REFLIKE.match(w[4]) or abs(w[axis] - pos) > 9:
                continue
            if re.sub(r"\d+", "#", re.sub(r"[-./]", "", w[4].upper())) not in shapes:
                continue
            k = norm(w[4])
            if k not in seen:
                seen.add(k)
                out.append({"ref": w[4], "info": ""})
    return out


def read_schedule(name: str, data: bytes) -> dict:
    low = name.lower()
    if low.endswith(".pdf") or data[:4] == b"%PDF":
        doors = doors_from_pdf(data)
        return {"doors": doors, "kind": "pdf",
                "problem": "" if doors else "No door references were found in this PDF. Is it the door schedule?"}
    from detection.door_list import read_door_list
    r = read_door_list(name, data)
    doors = []
    for d in r.get("doors") or []:
        info = " · ".join(x for x in (d.get("room"), d.get("size") and f"Size {d['size']}", d.get("floor"),
                                      d.get("fire") and f"Fire {d['fire']}", d.get("description")) if x)
        doors.append({"ref": d["ref"], "info": info})
    return {"doors": doors, "kind": "sheet", "problem": r.get("problem") or ("" if doors else "No door references were found.")}


# ── Finding them on the plans ─────────────────────────────────────────────────
def find_doors(plans: list[tuple[str, bytes]], doors: list[dict]) -> dict:
    """Where each door on the schedule is on the plans: its tag, and the opening beside it."""
    import pymupdf
    from detection.plan_reader import _labels, _door_geometry, _dist_rect, NEAR_DOOR, _floor_of
    wanted = {norm(d["ref"]): d for d in doors}
    hits = defaultdict(list)
    sheets = []
    for fno, (name, data) in enumerate(plans):
        doc = pymupdf.open(stream=data, filetype="pdf")
        for pno in range(len(doc)):
            page = doc[pno]
            sheets.append({"file": fno, "page": pno + 1, "name": name, "floor": _floor_of(page, name)})
            every = _labels(page, pno + 1, fno)
            labels = [l for l in every if norm(l["text"]) in wanted]
            if not labels:
                continue
            listed = _in_a_list(every)
            swings, _, door_w, _ = _door_geometry(page)
            reach = (door_w or 20) * NEAR_DOOR
            for l in labels:
                r = l["rect"]
                near = [(s, _dist_rect(r, s)) for s in swings]
                near = [x for x in near if x[1] <= reach]
                opening = min(near, key=lambda x: x[1])[0] if near else None
                hits[norm(l["text"])].append({"file": fno, "page": pno + 1, "printed": l["text"],
                                              "tag": [r.x0, r.y0, r.x1, r.y1], "list": l["id"] in listed,
                                              "door": [opening.x0, opening.y0, opening.x1, opening.y1] if opening else None})
    out = []
    for d in doors:
        k = norm(d["ref"])
        hs = hits.get(k, [])
        # the door's number in a schedule table printed on the plan is not where the door is
        on_plan = [h for h in hs if not h["list"]] or hs
        at_door = [h for h in on_plan if h["door"]]
        # the same number printed twice (a key, an elevation): the one at a drawn door is the door
        pins = at_door or on_plan
        note = ""
        if not hs:
            note = "Not found on the plans"
        elif all(h["list"] for h in pins):
            note = "Only found in a table on the plans: check where it goes"
        elif len(pins) > 1:
            note = f"Pinned {len(pins)} times: the number is on the plans more than once"
        out.append({**d, "found": bool(pins), "pins": pins, "note": note})
    return {"doors": out, "sheets": sheets,
            "found": sum(1 for d in out if d["found"]), "missing": [d["ref"] for d in out if not d["found"]]}


def _shape(t: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"[^A-Z0-9]", "", t.upper()))


def _in_a_list(labels: list[dict]) -> set:
    """Door numbers in a column of three or more of the same kind (INT.01, INT.02, INT.03), one
    under the next: a door schedule or key printed on the sheet, not doors on the plan."""
    out = set()
    by_shape = defaultdict(list)
    for l in labels:
        if re.search(r"[A-Z]", l["text"], re.I):
            by_shape[_shape(l["text"])].append(l)
    for ls in by_shape.values():
        if len(ls) < 3:
            continue
        def near(a, b):
            h = max(1.0, a["rect"].height)
            return a is not b and abs(a["rect"].x0 - b["rect"].x0) < h * 0.5 and abs(a["rect"].y0 - b["rect"].y0) < h * 2.6
        for l in ls:
            nb = [m for m in ls if near(l, m)]
            if len(nb) >= 2 or any(len([k for k in ls if near(m, k)]) >= 2 for m in nb):
                out.add(l["id"])
    return out


# ── The pack ──────────────────────────────────────────────────────────────────
def build_pdf(plans: list[tuple[str, bytes]], result: dict, title: str) -> bytes:
    import pymupdf
    sheet_name = {(s["file"], s["page"]): s for s in result["sheets"]}
    pinned = sorted({(p["file"], p["page"]) for d in result["doors"] for p in d["pins"]})
    rows = result["doors"]
    per_page = 30
    n_front = max(1, -(-(len(rows) + 6) // per_page))
    out = pymupdf.open()
    for _ in range(n_front):
        out.new_page(width=595, height=842)
    where = {}                                   # (file, page) -> page index in the pack
    srcs = {}
    for f, p in pinned:
        if f not in srcs:
            srcs[f] = pymupdf.open(stream=plans[f][1], filetype="pdf")
        out.insert_pdf(srcs[f], from_page=p - 1, to_page=p - 1)
        where[(f, p)] = len(out) - 1

    # a ring round each door's number, then its label kept clear of the doors and of every other ring and label
    on_page = defaultdict(list)
    for d in rows:
        for pin in d["pins"]:
            on_page[where[(pin["file"], pin["page"])]].append((d["ref"], pin))
    for at, pins in on_page.items():
        page = out[at]
        # the plan's lettering: the door numbers' own height, never smaller than a sensible pin
        hs = sorted(min(pymupdf.Rect(p["tag"]).width, pymupdf.Rect(p["tag"]).height) for _, p in pins)
        u = min(max(hs[len(hs) // 2], 6.0, max(page.rect.width, page.rect.height) / 400), 30.0)
        ink = _ink(page)                     # the sheet as drawn, before anything is put on it
        rings = [(_ring(page, pin, u), ref) for ref, pin in pins]
        taken = [pymupdf.Rect(c.x - R, c.y - R, c.x + R, c.y + R) for (c, R), _ in rings]
        for (c, R), ref in rings:
            _label(page, c, R, ref, taken, u, ink)

    # the list of doors, each linked to its pin
    missing = [d for d in rows if not d["found"]]
    found = [d for d in rows if d["found"]]
    lines = [("missing", d) for d in missing] + [("found", d) for d in found]
    i = 0
    for fp in range(n_front):
        page = out[fp]
        y = 48
        if fp == 0:
            page.insert_text((40, y), "Install pack", fontname="hebo", fontsize=20, color=NAVY)
            y += 20
            page.insert_text((40, y), title[:80], fontname="helv", fontsize=11, color=INK)
            y += 15
            page.insert_text((40, y), f"{len(found)} of {len(rows)} doors pinned on the plans · {date.today().strftime('%d/%m/%Y')} · MF Services",
                             fontname="helv", fontsize=9, color=MUTED)
            y += 10
            page.draw_line((40, y), (555, y), color=ORANGE, width=1.5)
            y += 18
            if missing:
                page.insert_text((40, y), f"Not found on the plans ({len(missing)}): check these before fitting",
                                 fontname="hebo", fontsize=10, color=RED)
                y += 16
            page.insert_text((40, y), "Door", fontname="hebo", fontsize=8.5, color=MUTED)
            page.insert_text((120, y), "Sheet", fontname="hebo", fontsize=8.5, color=MUTED)
            page.insert_text((300, y), "Notes", fontname="hebo", fontsize=8.5, color=MUTED)
            y += 6
        while i < len(lines) and y < 800:
            kind, d = lines[i]
            i += 1
            y += 18
            page.draw_line((40, y + 5), (555, y + 5), color=(0.88, 0.9, 0.92), width=0.5)
            if kind == "missing":
                page.insert_text((40, y), d["ref"], fontname="hebo", fontsize=11, color=RED)
                page.insert_text((120, y), "Not found on the plans", fontname="helv", fontsize=9, color=RED)
            else:
                pin = d["pins"][0]
                s = sheet_name.get((pin["file"], pin["page"]), {})
                page.insert_text((40, y), d["ref"], fontname="hebo", fontsize=11, color=NAVY)
                label = " · ".join(x for x in (s.get("floor"), s.get("name", "").rsplit(".", 1)[0]) if x)[:34]
                if len(d["pins"]) > 1:
                    label += f" (+{len(d['pins']) - 1})"
                page.insert_text((120, y), label, fontname="helv", fontsize=9, color=INK)
                target = where[(pin["file"], pin["page"])]
                tag = pymupdf.Rect(pin["tag"]) * out[target].rotation_matrix
                page.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(36, y - 13, 555, y + 5),
                                  "page": target, "to": pymupdf.Point(max(0, tag.x0 - 150), max(0, tag.y0 - 150)), "zoom": 0})
            if kind == "missing":
                info = "Check the drawings with the office"
            else:
                shown = d["pins"][0]["printed"]
                info = " · ".join(x for x in (d.get("note"), shown != d["ref"] and f"On the plan as {shown}", d.get("info")) if x)
            info = info[:60]
            page.insert_text((300, y), info, fontname="helv", fontsize=8, color=MUTED if kind == "found" and not d.get("note") else RED)
        page.insert_text((40, 820), "Tap a door to go to its pin.", fontname="helv", fontsize=8, color=MUTED)
    return out.tobytes(garbage=3, deflate=True)


def _mid(r):
    import pymupdf
    return pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)


def _ink(page):
    """How much is drawn where on the sheet, as the sheet is seen: a label goes where there is least,
    so it never sits on a door, its swing or its hinge side."""
    import numpy as np
    import pymupdf
    scale = min(1.0, 2400 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    dark = (a < 215).astype(np.int32)
    sums = np.zeros((pix.height + 1, pix.width + 1), dtype=np.int64)
    sums[1:, 1:] = dark.cumsum(0).cumsum(1)

    def share(r) -> float:
        x0, y0 = max(0, int(r.x0 * scale)), max(0, int(r.y0 * scale))
        x1, y1 = min(pix.width, int(r.x1 * scale) + 1), min(pix.height, int(r.y1 * scale) + 1)
        if x1 <= x0 or y1 <= y0:
            return 1.0                                       # off the sheet
        n = sums[y1, x1] - sums[y0, x1] - sums[y1, x0] + sums[y0, x0]
        return float(n) / ((x1 - x0) * (y1 - y0))
    return share


def _ring(page, pin: dict, u: float):
    """A see-through orange ring round the door's number: the door, its swing and its hinge side all
    show through it. Sized to the plan's own lettering (u, its height), and laid out as the sheet
    is seen, then drawn in the page's own unturned space."""
    import pymupdf
    back = page.derotation_matrix
    tag = pymupdf.Rect(pin["tag"]) * page.rotation_matrix
    c = pymupdf.Point((tag.x0 + tag.x1) / 2, (tag.y0 + tag.y1) / 2)
    R = max(tag.width, tag.height) / 2 + u * 0.9
    page.draw_circle(c * back, R, color=ORANGE, fill=ORANGE, width=u * 0.22,
                     fill_opacity=0.16, stroke_opacity=0.9)
    return c, R


def _label(page, c, R: float, ref: str, taken: list, u: float, ink):
    """The door's number on a navy label out to the side of its ring, on a thin line back to it:
    wherever the sheet is emptiest close by, clear of the doors and of every other label and ring."""
    import math
    import pymupdf
    back = page.derotation_matrix
    k = u / 8
    fs = u * 1.1
    w = pymupdf.get_text_length(ref, fontname="hebo", fontsize=fs) + 6 * k
    h = fs + 4 * k
    best = None
    for n, dist in enumerate((R + u * 1.6, R + u * 3.2, R + u * 5)):
        for i, deg in enumerate((0, 180, -45, -135, 45, 135, -90, 90)):
            dx, dy = math.cos(math.radians(deg)), math.sin(math.radians(deg))
            # the label's nearest corner or edge at this distance, out along this line
            px, py = c.x + dx * dist, c.y + dy * dist
            x0 = px if dx > 0.3 else px - w if dx < -0.3 else px - w / 2
            y0 = py if dy > 0.3 else py - h if dy < -0.3 else py - h / 2
            box = pymupdf.Rect(x0, y0, x0 + w, y0 + h)
            clash = sum((box & t).get_area() for t in taken if box.intersects(t)) / box.get_area()
            score = clash * 10 + ink(box + (-k, -k, k, k)) * 3 + n * 0.12 + i * 0.005
            if best is None or score < best[0]:
                best = (score, box, dx, dy)
    _, box, dx, dy = best
    taken.append(box)
    # the line from the ring to the label's nearest point
    near = pymupdf.Point(min(max(c.x, box.x0), box.x1), min(max(c.y, box.y0), box.y1))
    v = near - c
    d = math.hypot(v.x, v.y) or 1.0
    start = pymupdf.Point(c.x + v.x / d * R, c.y + v.y / d * R)
    page.draw_line(start * back, near * back, color=NAVY, width=0.7 * k)
    page.draw_rect(box * back, color=NAVY, fill=NAVY)
    page.insert_text(pymupdf.Point(box.x0 + 3 * k, box.y1 - 2.6 * k) * back, ref, fontname="hebo", fontsize=fs,
                     color=(1, 1, 1), rotate=page.rotation)


# ── The page's calls ──────────────────────────────────────────────────────────
def _tidy():
    if not ROOT.exists():
        return
    now = time.time()
    for d in ROOT.iterdir():
        try:
            if d.is_dir() and now - d.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def _dir(token: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{16}", token or ""):
        raise HTTPException(404, "That pack has expired. Start again.")
    d = ROOT / token
    if not (d / "schedule.json").exists():
        raise HTTPException(404, "That pack has expired. Start again.")
    return d


@router.post("/schedule")
async def upload_schedule(file: UploadFile = File(...)):
    """The door schedule: which doors to pin."""
    _tidy()
    name = Path(file.filename or "schedule").name
    if not re.search(r"\.(pdf|xlsx|xlsm|csv)$", name, re.I):
        raise HTTPException(400, "Upload the door schedule as PDF, Excel (.xlsx) or .csv")
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(400, "That file is too big")
    try:
        r = await run_in_threadpool(read_schedule, name, data)
    except Exception:
        raise HTTPException(400, "That file could not be read. Save it again as PDF or .xlsx and try again.")
    if not r["doors"]:
        raise HTTPException(400, r["problem"])
    token = secrets.token_hex(8)
    d = ROOT / token
    d.mkdir(parents=True, exist_ok=True)
    (d / "schedule.json").write_text(json.dumps({"name": name, "doors": r["doors"]}))
    return {"token": token, "name": name, "doors": r["doors"]}


@router.post("/{token}/plans")
async def upload_plans(token: str, files: list[UploadFile] = File(...)):
    """The floor plans: each door on the schedule looked for on them."""
    d = _dir(token)
    sched = json.loads((d / "schedule.json").read_text())
    plans = []
    for f in files[:MAX_PLANS]:
        data = await f.read()
        if data.startswith(b"%PDF"):
            plans.append((Path(f.filename or "plan.pdf").name, data))
    if not plans:
        raise HTTPException(400, "Upload the floor plans as PDF")
    for old in d.glob("plan-*.pdf"):
        old.unlink()
    for i, (name, data) in enumerate(plans):
        (d / f"plan-{i}.pdf").write_bytes(data)
    try:
        result = await run_in_threadpool(find_doors, plans, sched["doors"])
    except Exception:
        raise HTTPException(400, "The plans could not be read. Save them again as PDF and try again.")
    (d / "result.json").write_text(json.dumps({"names": [n for n, _ in plans], **result}))
    return {"token": token, "schedule": sched["name"], "names": [n for n, _ in plans], **result}


@router.get("/{token}/pdf")
def download_pack(token: str):
    d = _dir(token)
    if not (d / "result.json").exists():
        raise HTTPException(400, "Upload the floor plans first")
    sched = json.loads((d / "schedule.json").read_text())
    result = json.loads((d / "result.json").read_text())
    plans = [(n, (d / f"plan-{i}.pdf").read_bytes()) for i, n in enumerate(result["names"])]
    if not result["found"]:
        raise HTTPException(400, "None of the doors were found on the plans")
    title = re.sub(r"\.(pdf|xlsx|xlsm|csv)$", "", sched["name"], flags=re.I)
    pdf = build_pdf(plans, result, f"Doors from {title}")
    safe = re.sub(r"[^\w .-]+", "", title)[:60] or "doors"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="Install pack - {safe}.pdf"'})
