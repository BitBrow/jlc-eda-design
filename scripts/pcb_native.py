"""Read native PCB records and resolve supported top-side SMD pad geometry."""
import json

try:
    from shapely import affinity
    from shapely.geometry import LineString, Point, box
except ImportError as exc:
    raise SystemExit("PCB geometry scripts require an environment with Shapely 2.x.") from exc


MIL_TO_MM = 0.0254


class Unsupported(ValueError):
    pass


def read_documents(path, blob=None):
    documents = {}
    active = None
    for raw in (path.read_bytes() if blob is None else blob).decode("utf-8-sig").splitlines():
        if "||" not in raw:
            continue
        key, body = raw.split("||", 1)
        header = json.loads(key)
        kind = header["type"]
        identifier = header.get("id", "")
        body = body.removesuffix("|")
        if kind == "DOCHEAD":
            meta = json.loads(body)
            active = documents.setdefault((meta["docType"], meta["uuid"]), {})
        elif active is not None:
            if body:
                active[kind, identifier] = json.loads(body)
            else:
                active.pop((kind, identifier), None)
    return documents


def local_pad(pad):
    active = pad.get("defaultPad", {})
    kind = active.get("padType")
    w, h = active.get("width"), active.get("height")
    if w is None or h is None or min(w, h) <= 0:
        raise Unsupported("unsupported pad dimensions")
    if kind == "RECT":
        radius = active.get("radius") or 0
        if radius != 0:
            raise Unsupported("rounded rectangle pad")
        return box(-w / 2, -h / 2, w / 2, h / 2)
    if kind == "ELLIPSE":
        return affinity.scale(Point(0, 0).buffer(1, quad_segs=24), w / 2, h / 2)
    if kind == "OVAL":
        extent = abs(w - h) / 2
        span = [(-extent, 0), (extent, 0)] if w >= h else [(0, -extent), (0, extent)]
        return LineString(span).buffer(min(w, h) / 2, quad_segs=24)
    raise Unsupported(f"unsupported pad shape {kind}")


def component_attributes(board):
    return {(v["parentId"], v["key"]): v["value"] for (kind, _), v in board.items() if kind == "ATTR"}


def top_smd_pad(board, documents, key, attributes):
    """Return a reference, board-space copper center and outline (in mils)."""
    _, comp_id, number, local_id = json.loads(key)
    comp = board.get(("COMPONENT", comp_id))
    if not comp or comp.get("layerId") != 1:
        raise Unsupported(f"unsupported pad owner or assembly side {key}")
    fp = attributes.get((comp_id, "Footprint"))
    if not fp:
        device = json.loads(comp["attrs"]["DeviceName"])["uuid"]
        fp = documents["DEVICE", device]["META", "META"]["attributes"]["Footprint"]
    pad = documents["FOOTPRINT", fp]["PAD", local_id]
    hole = pad.get("hole") or {}
    if pad.get("layerId") != 1 or pad.get("specialPad") or hole.get("width", 0) or hole.get("height", 0):
        raise Unsupported(f"unsupported pad layer or hole {key}")
    x = pad["centerX"] + (pad.get("padOffsetX") or 0)
    y = pad["centerY"] + (pad.get("padOffsetY") or 0)
    p = affinity.rotate(local_pad(pad), pad.get("padAngle") or 0, origin=(0, 0))
    p = affinity.translate(p, x, y)
    p = affinity.translate(affinity.rotate(p, comp["angle"], origin=(0, 0)), comp["x"], comp["y"])
    ref = attributes.get((comp_id, "Designator"), comp_id)
    return f"{ref}.{number}", tuple(p.centroid.coords[0]), p
