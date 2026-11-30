"""Remove redundant whole routing primitives from explicitly selected signal nets."""
import argparse
from collections import defaultdict
from dataclasses import dataclass
import hashlib
import heapq
import itertools
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

try:
    from shapely import affinity
    from shapely.geometry import LineString, Point, box
except ImportError as exc:
    raise SystemExit("route_loop.py requires an environment with Shapely 2.x.") from exc


MIL_TO_MM = 0.0254

VIA_DIAMETER_TOLERANCE = 0.11  # mil, reported by native getters on saved diameters.
OVERLAP_AREA = 0.002  # mil². Avoid treating a tangency as an electrical joint.
FIELDS = {
    "LINE": ("layerId", "startX", "startY", "endX", "endY", "width"),
    "VIA": ("centerX", "centerY", "holeDiameter", "viaDiameter"),
}
POWER_PREFIXES = ("GND", "PWR", "VCC", "VDD", "VSS", "VBUS", "VIN", "VOUT", "SYS_5V", "USB_VBUS")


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


@dataclass
class Copper:
    identifier: str
    kind: str
    layers: frozenset
    shape: object
    length: float = 0.0
    locked: bool = False

    @property
    def cost(self):
        return (int(self.kind == "VIA"), self.length)


def trace(kind, identifier, obj, signal_layers):
    locked = bool(obj.get("locked", False))
    if kind == "LINE":
        layer, x1, y1, x2, y2, width = (obj[k] for k in FIELDS[kind])
        if layer not in signal_layers or width <= 0:
            raise Unsupported(f"unsupported track {identifier}")
        axis = LineString([(x1, y1), (x2, y2)])
        return Copper(identifier, kind, frozenset({layer}), axis.buffer(width / 2, quad_segs=16), axis.length, locked)
    if obj.get("viaType") != "NORMAL" or obj.get("unusedInnerLayers"):
        raise Unsupported(f"unsupported via span {identifier}")
    x, y, hole, diameter = (obj[k] for k in FIELDS[kind])
    if not 0 < hole < diameter:
        raise Unsupported(f"unsupported via dimensions {identifier}")
    center = Point(x, y)
    outer = center.buffer((diameter - VIA_DIAMETER_TOLERANCE) / 2, quad_segs=24)
    inner = center.buffer((hole + VIA_DIAMETER_TOLERANCE) / 2, quad_segs=24)
    ring = outer.difference(inner)
    return Copper(identifier, kind, signal_layers, ring, locked=locked)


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


def terminals(board, documents, net):
    attributes = {(v["parentId"], v["key"]): v["value"] for (k, _), v in board.items() if k == "ATTR"}
    result = []
    for (kind, key), value in board.items():
        if kind != "PAD_NET" or value["padNet"] != net:
            continue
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
        p = affinity.rotate(local_pad(pad), pad.get("padAngle") or 0, origin=(0, 0))
        p = affinity.translate(p, pad["centerX"] + (pad.get("padOffsetX") or 0), pad["centerY"] + (pad.get("padOffsetY") or 0))
        p = affinity.translate(affinity.rotate(p, comp["angle"], origin=(0, 0)), comp["x"], comp["y"])
        ref = attributes.get((comp_id, "Designator"), comp_id)
        result.append(Copper(f"{ref}.{number}:{local_id}", "PAD", frozenset({1}), p))
    if len(result) < 2:
        raise Unsupported("less than two modeled terminals")
    return result


def neighbors(objects):
    graph = {identifier: [] for identifier in objects}
    for a, b in itertools.combinations(objects.values(), 2):
        if a.layers & b.layers and a.shape.intersects(b.shape) and a.shape.intersection(b.shape).area > OVERLAP_AREA:
            graph[a.identifier].append(b.identifier)
            graph[b.identifier].append(a.identifier)
    return graph


def connected_required_subset(objects, graph, required):
    retained = {min(required)}
    # Grow a connected set of actual copper objects. Every still-required terminal remains a target.
    while missing := required - retained:
        paths = {identifier: ((0, 0.0), None) for identifier in retained}
        queue = [((0, 0.0), identifier) for identifier in sorted(retained)]
        heapq.heapify(queue)
        while queue:
            cost, node = heapq.heappop(queue)
            if cost != paths[node][0]:
                continue
            if node in missing:
                while node not in retained:
                    retained.add(node)
                    node = paths[node][1]
                break
            for adjacent in graph[node]:
                holes, length = objects[adjacent].cost
                new = (cost[0] + holes, cost[1] + length)
                if adjacent not in paths or new < paths[adjacent][0]:
                    paths[adjacent] = new, node
                    heapq.heappush(queue, (new, adjacent))
        else:
            raise Unsupported("required terminals and protected copper are not all connected without poured copper")
    return retained


def plan(path, nets, keep_ids):
    source = path.read_bytes()
    docs = read_documents(path, source)
    [(uuid, board)] = [(uid, b) for (kind, uid), b in docs.items() if kind == "PCB"]
    signal_layers = frozenset(v["layerId"] for (k, _), v in board.items() if k == "LAYER" and v.get("layerType") in {"SIGNAL", "TOP", "BOTTOM"} and v.get("use") is True)
    if not {1, 2} <= signal_layers:
        raise Unsupported("could not verify enabled signal layers")
    all_routes = [(k, i, v) for (k, i), v in board.items() if k in FIELDS and v.get("layerId") != 11]
    seen = {i: v["netName"] for k, i, v in all_routes}
    if set(keep_ids) - set(seen) or any(seen[i] not in nets for i in keep_ids):
        raise Unsupported("--keep-id must refer to an existing route in a selected net")
    report, remove = {}, []
    for net in nets:
        try:
            if net.upper().startswith(POWER_PREFIXES):
                raise Unsupported("power or ground requires engineering review")
            rules = board.get(("NET", json.dumps(["NET", net], separators=(",", ":"), ensure_ascii=False)), {})
            if rules.get("differentialName") or rules.get("equalLengthGroupName"):
                raise Unsupported("assigned differential or length-matching rule")
            if any(v.get("netName") == net and k not in FIELDS for (k, _), v in board.items()):
                raise Unsupported("net uses arcs, pour, or other unsupported copper")
            tracks = [trace(k, i, v, signal_layers) for k, i, v in all_routes if v["netName"] == net]
            pads = terminals(board, docs, net)
            objects = {t.identifier: t for t in pads + tracks}
            required = {p.identifier for p in pads} | {t.identifier for t in tracks if t.locked or t.identifier in keep_ids}
            kept = connected_required_subset(objects, neighbors(objects), required)
            deleted = [t for t in tracks if t.identifier not in kept]
            actions = [{"kind": t.kind, "id": t.identifier, "net": net} for t in deleted]
            report[net] = {
                "terminals": [p.identifier for p in pads],
                "track_mm_before": round(sum(t.length for t in tracks) * MIL_TO_MM, 4),
                "track_mm_after": round(sum(t.length for t in tracks if t.identifier in kept) * MIL_TO_MM, 4),
                "vias_before": sum(t.kind == "VIA" for t in tracks),
                "vias_after": sum(t.kind == "VIA" and t.identifier in kept for t in tracks),
                "remove": actions,
            }
            remove.extend(actions)
        except (Unsupported, KeyError, TypeError) as exc:
            report[net] = {"skipped": str(exc)}
    return {
        "pcbUuid": uuid,
        "nets": report,
        "remove": remove,
        "source_sha256": hashlib.sha256(source).hexdigest(),
    }


def eda_cli(exe, *args):
    result = subprocess.run([str(exe), *args], capture_output=True, encoding="utf-8", errors="replace", timeout=135, check=False)
    lines = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"ok"')]
    if not lines or not lines[-1]["ok"]:
        error = lines[-1] if lines else result.stderr or result.stdout
        raise RuntimeError(f"嘉立创 EDA CLI: {error}")
    return lines[-1]["value"]


def write_candidate(path, result):
    removable = {(item["kind"], item["id"]) for item in result["remove"]}
    active = None
    keep = []
    for line in path.read_text(encoding="utf-8-sig").splitlines(keepends=True):
        if "||" in line:
            raw_header, value = line.split("||", 1)
            header = json.loads(raw_header)
            if header["type"] == "DOCHEAD":
                meta = json.loads(value.rstrip("\r\n").removesuffix("|"))
                active = meta["uuid"] if meta["docType"] == "PCB" else None
            if active == result["pcbUuid"] and (header["type"], header.get("id")) in removable:
                continue
        keep.append(line)
    path.write_text("".join(keep), encoding="utf-8", newline="")


def checked_objects(path, uuid, omit=()):
    board = read_documents(path)["PCB", uuid]
    return {key: value for key, value in board.items() if key[0] != "POURED" and key not in omit}


def active_pcb(exe, session, uuid):
    def invoke(code):
        return eda_cli(exe, "invoke", "--session", session, "--code", code, "--timeout", "32000")

    for _ in range(6):
        time.sleep(0.7)
        current = invoke("return await eda.dmt_SelectControl.getCurrentDocumentInfo()")
        if current and current["uuid"] == uuid and current["documentType"] == 3:
            return
        tab = invoke("return await eda.dmt_EditorControl.openDocument(" + json.dumps(uuid) + ")")
        if tab:
            invoke("return await eda.dmt_EditorControl.waitForDocumentReady(" + json.dumps(tab) + ",12000)")
    raise RuntimeError("EDA could not activate the candidate PCB.")


def verify_candidate(eda, entry, uuid):
    session = eda_cli(eda, "open", "--path", entry.as_posix(), "--headless", "false")["sessionId"]
    try:
        active_pcb(eda, session, uuid)
        code = """
const pcbUuid = %s;
const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (doc?.uuid !== pcbUuid || doc.documentType !== 3) throw Error('Wrong PCB');
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
const drc = await eda.pcb_Drc.checkDetailed();
const rats = await eda.pcb_Document.getRatlines({limit: 3});
if (drc?.state !== 'passed' || drc?.totalCount !== 0 || rats?.total !== 0) {
    throw Error(JSON.stringify({drc, rats}));
}
if (!await eda.pcb_Document.save()) throw Error('Candidate save failed');
return {drc: drc.totalCount, ratlines: rats.total};
""" % json.dumps(uuid)
        return eda_cli(eda, "invoke", "--session", session, "--code", code, "--timeout", "120000")
    finally:
        eda_cli(eda, "session", "close", "--session", session, "--destroy", "true")


def apply_plan(args, result):
    if any("skipped" in entry for entry in result["nets"].values()):
        raise Unsupported("Resolve skipped networks or narrow the selected networks before applying.")
    if not result["remove"]:
        return {"removed": [], "state": "no_changes"}
    source = args.pcb.resolve()
    root = source.parent.parent
    entries = list(root.glob("*.eprj3"))
    if source.parent.name != "pcb" or source.suffix != ".epcb2" or len(entries) != 1:
        raise RuntimeError("An offline folder project with one .eprj3 entry is required.")
    output = args.apply_to.resolve()
    if output.exists() or output.is_relative_to(root) or not output.parent.is_dir():
        raise RuntimeError("--apply-to must be a new directory outside the source project.")
    uuid = result["pcbUuid"]
    omitted = {(a["kind"], a["id"]) for a in result["remove"]}
    expected = checked_objects(source, uuid, omitted)
    pending = Path(tempfile.mkdtemp(prefix=output.name + "-pending-", dir=output.parent))
    try:
        shutil.copytree(root, pending, dirs_exist_ok=True)
        board = pending / source.relative_to(root)
        if hashlib.sha256(board.read_bytes()).hexdigest() != result["source_sha256"]:
            raise RuntimeError("Source changed while taking the snapshot.")
        write_candidate(board, result)
        if checked_objects(board, uuid) != expected:
            raise RuntimeError("Candidate route inventory changed unexpectedly.")
        qa = verify_candidate(args.eda, pending / entries[0].name, uuid)
        if checked_objects(board, uuid) != expected:
            raise RuntimeError("EDA readback changed a retained primitive.")
        again = plan(board, args.net, args.keep_id)
        if again["remove"] or any("skipped" in entry for entry in again["nets"].values()):
            raise RuntimeError("Saved candidate did not pass the route cleanup readback.")
        try:
            pending.rename(output)
        except PermissionError:
            # On Windows the editor can retain a directory handle after closing the session.
            shutil.copytree(pending, output)
        if checked_objects(output / source.relative_to(root), uuid) != expected:
            raise RuntimeError("The published candidate differs from the verified file.")
    except Exception as exc:
        raise RuntimeError(f"Candidate rejected ({pending}): {exc}") from exc
    return {"state": "saved", "project": str(output / entries[0].name), "removed": result["remove"], **qa}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcb", type=Path, help="Saved native PCB .epcb2 from an offline project")
    parser.add_argument("--net", action="append", required=True, help="One authorized signal network per argument")
    parser.add_argument("--keep-id", action="append", default=[], help="Additional protected route primitive IDs")
    parser.add_argument("--apply-to", type=Path, help="Create a verified candidate in a new folder")
    parser.add_argument("--eda", type=Path, help="Path to the locally verified lceda-pro.exe")
    args = parser.parse_args()
    if args.apply_to and not args.eda:
        parser.error("--apply-to requires --eda")
    try:
        result = plan(args.pcb, list(dict.fromkeys(args.net)), args.keep_id)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        if args.apply_to:
            print(json.dumps(apply_plan(args, result), ensure_ascii=False, indent=2), flush=True)
    except (RuntimeError, Unsupported, ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
