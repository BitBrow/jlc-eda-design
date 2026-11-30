"""Audit declared center-aligned pad exits and optional T-junctions without editing a PCB."""
import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path

from pcb_native import MIL_TO_MM, Unsupported, component_attributes, read_documents, top_smd_pad
from shapely.geometry import LineString


POSITION_TOLERANCE = 0.002 / MIL_TO_MM
DIRECTION_TOLERANCE = 0.002


@dataclass(frozen=True)
class ExitCheck:
    pad: str
    angle_deg: float
    min_outside_mm: float
    pad_id: str | None
    junction_mm: tuple[float, float] | None
    end_mm: tuple[float, float] | None


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def read_checks(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list) or not data:
        raise ValueError("Pad exit manifest must be a nonempty JSON array.")
    checks = []
    allowed = {"pad", "angle_deg", "min_outside_mm", "pad_id", "junction_mm", "end_mm"}
    for number, row in enumerate(data, 1):
        if not isinstance(row, dict) or row.keys() - allowed:
            raise ValueError(f"Pad exit {number}: expected an object with known fields.")
        pad, angle = row.get("pad"), row.get("angle_deg")
        minimum = row.get("min_outside_mm", 0)
        pad_id = row.get("pad_id")
        if not isinstance(pad, str) or not pad.strip() or not is_number(angle):
            raise ValueError(f"Pad exit {number}: provide a pad reference and finite angle_deg.")
        if not is_number(minimum) or minimum < 0:
            raise ValueError(f"Pad exit {number}: min_outside_mm must be a nonnegative number.")
        if pad_id is not None and (not isinstance(pad_id, str) or not pad_id):
            raise ValueError(f"Pad exit {number}: pad_id must be a nonempty string.")
        junction, endpoint = row.get("junction_mm"), row.get("end_mm")
        if junction is not None and endpoint is not None:
            raise ValueError(f"Pad exit {number}: provide only one of junction_mm and end_mm.")
        for name, point in (("junction_mm", junction), ("end_mm", endpoint)):
            if point is None:
                continue
            if not isinstance(point, list) or len(point) != 2 or not all(map(is_number, point)):
                raise ValueError(f"Pad exit {number}: {name} must contain two finite coordinates.")
        checks.append(ExitCheck(pad, angle % 360, minimum, pad_id,
                                tuple(junction) if junction is not None else None,
                                tuple(endpoint) if endpoint is not None else None))
    identities = {(row.pad, row.angle_deg, row.pad_id) for row in checks}
    if len(identities) != len(checks):
        raise ValueError("Each declared pad and direction must be unique.")
    return checks


def centered_span(tracks, center, direction, target):
    dx, dy = direction
    intervals = []
    for identifier, endpoints in tracks.items():
        a, b = [(x - center[0], y - center[1]) for x, y in endpoints]
        if max(abs(dx * y - dy * x) for x, y in (a, b)) > POSITION_TOLERANCE:
            continue
        (near, _), (far, far_point) = sorted(
            (x * dx + y * dy, point) for (x, y), point in zip((a, b), endpoints)
        )
        if far > 0:
            intervals.append((near, far, identifier, far_point))
    distance, end, ids = 0.0, center, []
    # Greedily extend contiguous, collinear copper without retaining duplicate segments.
    while distance < target:
        candidates = [
            (far, identifier, point) for near, far, identifier, point in intervals
            if near <= distance + POSITION_TOLERANCE and far > distance
        ]
        if not candidates:
            break
        distance, identifier, end = max(candidates)
        ids.append(identifier)
    return distance, end, ids


def touching_endpoints(tracks, point):
    connections = {}
    for identifier, (a, b) in tracks.items():
        if math.dist(a, point) <= POSITION_TOLERANCE:
            connections[identifier] = b
        elif math.dist(b, point) <= POSITION_TOLERANCE:
            connections[identifier] = a
    return connections


def chain_to(tracks, start, lead_ids, target):
    current, incoming = start, lead_ids[-1]
    path_ids = set(lead_ids)
    while math.dist(current, target) > POSITION_TOLERANCE:
        outgoing = touching_endpoints(tracks, current)
        outgoing.pop(incoming, None)
        if len(outgoing) != 1:
            raise ValueError("the centered exit does not follow one continuous route to the declared endpoint")
        (incoming, current), = outgoing.items()
        if incoming in path_ids:
            raise ValueError("routing loops before the declared endpoint")
        path_ids.add(incoming)
    return path_ids


def junction_branches(tracks, junction):
    incident = touching_endpoints(tracks, junction)
    if len(incident) != 3:
        raise ValueError("expected exactly three native track endpoints at the declared junction")
    directions = []
    for point in incident.values():
        dx, dy = point[0] - junction[0], point[1] - junction[1]
        length = math.hypot(dx, dy)
        if length <= POSITION_TOLERANCE:
            raise ValueError("degenerate branch at the declared junction")
        directions.append((dx / length, dy / length))
    pairs = [(a, b) for i, a in enumerate(directions) for b in directions[i + 1:]]
    if any(math.dist(a, b) <= DIRECTION_TOLERANCE for a, b in pairs):
        raise ValueError("overlapping branches at the declared junction")
    if not any(math.hypot(a[0] + b[0], a[1] + b[1]) <= DIRECTION_TOLERANCE for a, b in pairs):
        raise ValueError("declared T-junction lacks a straight through route")

    return incident.keys()


def audit_board(board, documents, checks):
    attributes = component_attributes(board)
    pad_keys = defaultdict(list)
    tracks_by_net = defaultdict(dict)
    for (kind, identifier), obj in board.items():
        if kind == "PAD_NET":
            _, comp_id, number, pad_id = json.loads(identifier)
            ref = attributes.get((comp_id, "Designator"), comp_id)
            pad_keys[f"{ref}.{number}"].append((identifier, pad_id, obj["padNet"]))
        elif kind == "LINE" and obj["layerId"] == 1 and obj["width"] > 0:
            a = obj["startX"], obj["startY"]
            b = obj["endX"], obj["endY"]
            if math.dist(a, b) > POSITION_TOLERANCE:
                tracks_by_net[obj.get("netName", "")][identifier] = (a, b)
    results, keep_ids = [], set()
    for check in checks:
        row = {"pad": check.pad, "angle_deg": check.angle_deg, "layer": 1}
        results.append(row)
        matches = [r for r in pad_keys[check.pad] if check.pad_id in (None, r[1])]
        if len(matches) != 1:
            row.update(status="unverified", reason="pad reference missing or ambiguous; supply pad_id if ambiguous")
            continue
        key, pad_id, net = matches[0]
        row.update(net=net, pad_id=pad_id)
        try:
            _, center, shape = top_smd_pad(board, documents, key, attributes)
        except (Unsupported, KeyError) as exc:
            row.update(status="unverified", reason=str(exc))
            continue
        if not net:
            row.update(status="unverified", reason="pad has no named network")
            continue
        angle = math.radians(check.angle_deg)
        dx, dy = math.cos(angle), math.sin(angle)
        x1, y1, x2, y2 = shape.bounds
        reach = max(x2 - x1, y2 - y1) + 1.0
        ray = LineString([center, (center[0] + dx * reach, center[1] + dy * reach)])
        edge = ray.intersection(shape).length
        tracks = tracks_by_net[net]
        minimum = check.min_outside_mm / MIL_TO_MM
        target = edge + max(minimum - 1e-6, 1e-6)
        distance, endpoint, ids = centered_span(tracks, center, (dx, dy), target)
        outside = (distance - edge) * MIL_TO_MM
        row.update(center_mm=[round(v * MIL_TO_MM, 6) for v in center],
                   axial_outside_mm=round(outside, 6), min_outside_mm=check.min_outside_mm)
        if distance < target:
            row.update(status="failed", reason="no continuous centered straight segment reaches the required distance past the copper edge")
            continue
        protection = set(ids)
        if check.junction_mm is not None or check.end_mm is not None:
            coordinate_key = "junction_mm" if check.junction_mm is not None else "end_mm"
            coordinate = check.junction_mm if check.junction_mm is not None else check.end_mm
            row[coordinate_key] = coordinate
            target_point = tuple(v / MIL_TO_MM for v in coordinate)
            try:
                protection = chain_to(tracks, endpoint, ids, target_point)
                if check.junction_mm is not None:
                    protection.update(junction_branches(tracks, target_point))
            except ValueError as exc:
                row.update(status="failed", reason=str(exc))
                continue
        row.update(status="passed", keep_ids=sorted(protection))
        keep_ids.update(protection)
    return {"passed": all(row["status"] == "passed" for row in results),
            "keep_ids": sorted(keep_ids), "checks": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcb", type=Path, help="Saved native PCB .epcb2 from an offline project")
    parser.add_argument("checks", type=Path, help="JSON file with the expected pad exits")
    args = parser.parse_args()
    try:
        checks = read_checks(args.checks)
        docs = read_documents(args.pcb)
        [(uuid, board)] = [(uuid, board) for (kind, uuid), board in docs.items() if kind == "PCB"]
        report = {"pcbUuid": uuid, **audit_board(board, docs, checks)}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not report["passed"]:
            parser.exit(2)
    except (KeyError, OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
