"""Sanitized static structural validator for the local UPI Sentinel PBIP project.

Checks TMDL tables, columns, DAX measures, lineageTag uniqueness, relationships,
Report JSON validity, PBIR field references, canvas bounds (1920x1080), and
pairwise visual overlaps. Requires the local Git-ignored `dashboard/` PBIP files.

Usage:
    python scripts/validate_pbip.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any


def validate_pbip(repo_root: Path) -> dict[str, Any]:
    dash = repo_root / "dashboard"
    sm = dash / "UPI_Sentinel.SemanticModel" / "definition"
    rpt = dash / "UPI_Sentinel.Report" / "definition"
    if not sm.exists() or not rpt.exists():
        raise FileNotFoundError(
            "Local Git-ignored PBIP folders not found under dashboard/. "
            "See README.md for local Power BI setup notes."
        )

    tables_cols: dict[str, set[str]] = {}
    tables_meas: dict[str, set[str]] = {}
    lineage_tags: list[str] = []
    bad_backticks: list[str] = []

    for tf in sorted((sm / "tables").glob("*.tmdl")):
        tname = tf.stem
        txt = tf.read_text(encoding="utf-8")
        if txt.count("```") % 2 != 0:
            bad_backticks.append(tf.name)
        cols: set[str] = set()
        meas: set[str] = set()
        for ln in txt.splitlines():
            mc = re.match(r"^\tcolumn\s+(?:'([^']+)'|(\S+))", ln)
            if mc:
                cols.add(mc.group(1) or mc.group(2))
            mm = re.match(r"^\tmeasure\s+(?:'([^']+)'|(\S+))\s*=", ln)
            if mm:
                meas.add(mm.group(1) or mm.group(2))
            ml = re.match(r"^\t+lineageTag:\s*(\S+)", ln)
            if ml:
                lineage_tags.append(ml.group(1))
        tables_cols[tname] = cols
        tables_meas[tname] = meas

    dup_lineage = len(lineage_tags) - len(set(lineage_tags))

    rel_txt = (sm / "relationships.tmdl").read_text(encoding="utf-8")
    rel_errors: list[str] = []
    rel_count = 0
    bt_ref_to_strategy = False
    for blk in rel_txt.split("relationship ")[1:]:
        rel_count += 1
        mf = re.search(r"fromColumn:\s*(\w+)\.(\w+)", blk)
        mt = re.search(r"toColumn:\s*(\w+)\.(\w+)", blk)
        if not mf or not mt:
            rel_errors.append(f"Malformed rel block: {blk[:40]}")
            continue
        ft, fc = mf.group(1), mf.group(2)
        tt, tc = mt.group(1), mt.group(2)
        if fc not in tables_cols.get(ft, set()):
            rel_errors.append(f"Missing fromColumn {ft}.{fc}")
        if tc not in tables_cols.get(tt, set()):
            rel_errors.append(f"Missing toColumn {tt}.{tc}")
        if {ft, tt} == {"Fact_BT_References", "Dim_Strategy"}:
            bt_ref_to_strategy = True

    json_errors: list[str] = []
    for jf in sorted((dash / "UPI_Sentinel.Report").rglob("*.json")):
        try:
            json.loads(jf.read_text(encoding="utf-8"))
        except Exception as exc:
            json_errors.append(f"{jf.name}: {exc}")

    pages_meta = json.loads((rpt / "pages" / "pages.json").read_text(encoding="utf-8"))
    page_order = pages_meta["pageOrder"]
    field_errors: list[str] = []
    bounds_errors: list[str] = []
    overlaps: list[str] = []
    page_inventory: list[dict[str, Any]] = []

    def _walk_fields(obj: Any, ctx: str) -> None:
        if isinstance(obj, dict):
            if "Column" in obj and isinstance(obj["Column"], dict):
                col = obj["Column"]
                ent = col.get("Expression", {}).get("SourceRef", {}).get("Entity")
                prop = col.get("Property")
                if ent and prop and prop not in tables_cols.get(ent, set()):
                    field_errors.append(f"{ctx}: missing Column {ent}.{prop}")
            if "Measure" in obj and isinstance(obj["Measure"], dict):
                ms = obj["Measure"]
                ent = ms.get("Expression", {}).get("SourceRef", {}).get("Entity")
                prop = ms.get("Property")
                if ent and prop and prop not in tables_meas.get(ent, set()):
                    field_errors.append(f"{ctx}: missing Measure {ent}.{prop}")
            for v in obj.values():
                _walk_fields(v, ctx)
        elif isinstance(obj, list):
            for item in obj:
                _walk_fields(item, ctx)

    for pid in page_order:
        pdir = rpt / "pages" / pid
        pjson = json.loads((pdir / "page.json").read_text(encoding="utf-8"))
        _walk_fields(pjson.get("filterConfig"), f"page:{pjson['displayName']}:filter")
        boxes: list[tuple[str, float, float, float, float]] = []
        vtypes: dict[str, int] = {}
        for vf in sorted((pdir / "visuals").glob("*/visual.json")):
            vj = json.loads(vf.read_text(encoding="utf-8"))
            vt = vj["visual"]["visualType"]
            vtypes[vt] = vtypes.get(vt, 0) + 1
            _walk_fields(vj, f"{pjson['displayName']}/{vt}/{vj['name'][:6]}")
            pos = vj["position"]
            x, y, w, h = pos["x"], pos["y"], pos["width"], pos["height"]
            if x < -0.1 or y < -0.1 or x + w > 1920.1 or y + h > 1080.1:
                bounds_errors.append(f"{pjson['displayName']}/{vt}: out of bounds ({x},{y},{w},{h})")
            boxes.append((f"{vt}:{vj['name'][:6]}", x, y, x + w, y + h))
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                n1, x1a, y1a, x1b, y1b = boxes[i]
                n2, x2a, y2a, x2b, y2b = boxes[j]
                if min(x1b, x2b) - max(x1a, x2a) > 1.0 and min(y1b, y2b) - max(y1a, y2a) > 1.0:
                    overlaps.append(f"{pjson['displayName']}: {n1} overlaps {n2}")
        page_inventory.append({
            "page": pjson["displayName"],
            "visual_count": len(boxes),
            "visual_types": vtypes,
        })

    return {
        "tables_count": len(tables_cols),
        "total_measures": sum(len(v) for v in tables_meas.values()),
        "measures_by_table": {k: len(v) for k, v in tables_meas.items() if v},
        "dup_lineage_tags": dup_lineage,
        "bad_tmdl_backticks": bad_backticks,
        "relationships_count": rel_count,
        "rel_errors": rel_errors,
        "fact_bt_refs_linked_to_strategy": bt_ref_to_strategy,
        "json_errors": json_errors,
        "field_errors": field_errors,
        "bounds_errors": bounds_errors,
        "overlaps": overlaps,
        "pages": page_inventory,
    }


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    result = validate_pbip(repo_root)
    print(json.dumps(result, indent=2))
    failed = any([
        result["dup_lineage_tags"] > 0,
        result["bad_tmdl_backticks"],
        result["rel_errors"],
        result["fact_bt_refs_linked_to_strategy"],
        result["json_errors"],
        result["field_errors"],
        result["bounds_errors"],
        result["overlaps"],
    ])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
