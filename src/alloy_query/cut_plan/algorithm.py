from decimal import Decimal

from .contracts import CutPlan

SEARCH_NODE_LIMIT = 200_000


def fmt(amount: Decimal) -> str:
    """以十进制字符串输出精确毫米数，去掉无意义的尾零。"""
    normalized = amount.normalize()
    if normalized == 0:
        normalized = Decimal(0)
    return format(normalized, "f")


def screen_stock(request: CutPlan) -> tuple[list[dict], list[dict]]:
    eligible, screened = [], []
    for row in request.mill_stock:
        if row["grade"] != request.grade or row["temper"] != request.temper:
            reason = "grade-temper-mismatch"
        elif row["shape"] != request.shape:
            reason = "profile-mismatch"
        else:
            eligible.append(row)
            continue
        screened.append({"sku": row["sku"], "reason": reason})
    return eligible, screened


def reconcile_cuts(request: CutPlan, eligible: list[dict]) -> tuple[dict, list, list]:
    """按车间下锯记录对账。

    返回每根料的剩余可用长度、已由记录满足的段、以及不可退库的废料。
    已切下的料（含锯缝）从账面库存中永久扣减，即使对应段已被改掉。
    """
    demanded = {segment["ref"]: segment["mm"] for segment in request.segments}
    usable = {row["sku"] for row in eligible}
    available = {row["sku"]: row["mm"] for row in eligible}
    already_cut, waste = [], []
    for record in request.cut_log:
        sku, ref, cut_mm = record["sku"], record["ref"], record["mm"]
        if sku in available:
            available[sku] -= cut_mm + request.kerf_mm
            if available[sku] < 0:
                raise ValueError(f"下锯记录超出库存料长: {sku}")
        if sku not in usable:
            waste.append(
                {"ref": ref, "sku": sku, "mm": fmt(cut_mm), "reason": "spec-mismatch"}
            )
        elif ref not in demanded:
            waste.append(
                {"ref": ref, "sku": sku, "mm": fmt(cut_mm), "reason": "segment-removed"}
            )
        elif cut_mm < demanded[ref]:
            waste.append(
                {"ref": ref, "sku": sku, "mm": fmt(cut_mm), "reason": "undersized-cut"}
            )
        else:
            already_cut.append({"ref": ref, "sku": sku, "mm": fmt(cut_mm)})
    return available, already_cut, waste


def pack_segments(
    segments: list[dict],
    available: dict[str, Decimal],
    prior: dict[str, str],
    kerf: Decimal,
) -> dict[str, str]:
    """把待切分段套裁到库存料上。

    目标依次是：切出的段数最多（备得齐优先）、沿用的旧预留最多、
    占用库存料的账面总长最小（余料最少）。全部比较用十进制精确进行，
    段长加一次锯缝后超出可用长度的组合一律不得放行。
    """
    ordered = sorted(segments, key=lambda s: (-s["mm"], s["ref"]))
    skus = sorted(available)
    remaining = dict(available)
    current: dict[str, str] = {}
    best = {"score": None, "assign": None}
    has_prior = [segment["ref"] in prior for segment in ordered]
    suffix_prior = [0] * (len(ordered) + 1)
    for index in range(len(ordered) - 1, -1, -1):
        suffix_prior[index] = suffix_prior[index + 1] + has_prior[index]
    nodes = [0]

    def candidates(ref: str, need: Decimal) -> list[str]:
        fits = [sku for sku in skus if remaining[sku] >= need]
        fits.sort(key=lambda sku: (remaining[sku] - need, sku))
        reserved = prior.get(ref)
        if reserved in fits:
            fits.remove(reserved)
            fits.insert(0, reserved)
        return fits

    def search(index: int, assigned: int, kept: int, used_stock: Decimal) -> None:
        nodes[0] += 1
        if nodes[0] > SEARCH_NODE_LIMIT:
            return
        if best["score"] is not None:
            best_assigned, best_kept, _ = best["score"]
            if assigned + len(ordered) - index < best_assigned:
                return
            if (
                assigned + len(ordered) - index == best_assigned
                and kept + suffix_prior[index] < best_kept
            ):
                return
        if index == len(ordered):
            score = (assigned, kept, -used_stock)
            if best["score"] is None or score > best["score"]:
                best["score"] = score
                best["assign"] = dict(current)
            return
        segment = ordered[index]
        ref, need = segment["ref"], segment["mm"] + kerf
        for sku in candidates(ref, need):
            fresh = remaining[sku] == available[sku]
            remaining[sku] -= need
            current[ref] = sku
            search(
                index + 1,
                assigned + 1,
                kept + (prior.get(ref) == sku),
                used_stock + (available[sku] if fresh else Decimal(0)),
            )
            del current[ref]
            remaining[sku] += need
        search(index + 1, assigned, kept, used_stock)

    search(0, 0, 0, Decimal(0))
    return best["assign"] or {}


def calculate(request: CutPlan) -> dict:
    eligible, screened = screen_stock(request)
    available, already_cut, waste = reconcile_cuts(request, eligible)
    cut_refs = {record["ref"] for record in already_cut}
    pending = [s for s in request.segments if s["ref"] not in cut_refs]
    prior = {
        entry["ref"]: entry["sku"]
        for entry in request.prior_plan
        if entry["ref"] in {s["ref"] for s in pending}
    }
    assignment = pack_segments(pending, available, prior, request.kerf_mm)

    by_sku: dict[str, list[dict]] = {}
    for segment in pending:
        if segment["ref"] in assignment:
            by_sku.setdefault(assignment[segment["ref"]], []).append(segment)
    prep_list = []
    for sku in sorted(by_sku):
        cuts = sorted(by_sku[sku], key=lambda s: (-s["mm"], s["ref"]))
        used = sum((s["mm"] for s in cuts), Decimal(0)) + request.kerf_mm * len(cuts)
        prep_list.append(
            {
                "sku": sku,
                "cuts": [{"ref": s["ref"], "mm": fmt(s["mm"])} for s in cuts],
                "used_mm": fmt(used),
                "trim_mm": fmt(available[sku] - used),
            }
        )
    shortages = [
        {"ref": s["ref"], "mm": fmt(s["mm"])}
        for s in request.segments
        if s["ref"] not in assignment and s["ref"] not in cut_refs
    ]

    placement = {**assignment}
    for record in already_cut:
        placement[record["ref"]] = record["sku"]
    kept, released = [], []
    for entry in request.prior_plan:
        ref, sku = entry["ref"], entry["sku"]
        if ref not in {s["ref"] for s in request.segments}:
            released.append({"ref": ref, "sku": sku, "reason": "segment-removed"})
        elif placement.get(ref) == sku:
            kept.append({"ref": ref, "sku": sku})
        elif ref in cut_refs:
            released.append({"ref": ref, "sku": sku, "reason": "cut-elsewhere"})
        elif sku not in available:
            released.append({"ref": ref, "sku": sku, "reason": "sku-unavailable"})
        else:
            released.append({"ref": ref, "sku": sku, "reason": "replanned"})

    return {
        "order": request.order,
        "status": "ready" if not shortages else "short",
        "kerf_mm": fmt(request.kerf_mm),
        "prep_list": prep_list,
        "already_cut": sorted(already_cut, key=lambda r: r["ref"]),
        "shortages": shortages,
        "kept_reservations": sorted(kept, key=lambda r: r["ref"]),
        "released_reservations": sorted(released, key=lambda r: r["ref"]),
        "waste": sorted(waste, key=lambda r: (r["ref"], r["sku"])),
        "screened": sorted(screened, key=lambda r: r["sku"]),
    }


def make_cut_plan_receipt(request: CutPlan, output: dict) -> dict:
    demanded = {segment["ref"] for segment in request.segments}
    planned = {cut["ref"] for bar in output["prep_list"] for cut in bar["cuts"]}
    cut = {record["ref"] for record in output["already_cut"]}
    short = {entry["ref"] for entry in output["shortages"]}
    accounted = planned | cut | short
    if not (accounted == demanded and len(accounted) == len(planned) + len(cut) + len(short)):
        raise ValueError("cut_plan 结果无法与业务输入对账")
    kerf = request.kerf_mm
    for bar in output["prep_list"]:
        stock = next(row for row in request.mill_stock if row["sku"] == bar["sku"])
        consumed = sum(Decimal(c["mm"]) for c in bar["cuts"]) + kerf * len(bar["cuts"])
        if not (Decimal(bar["used_mm"]) == consumed):
            raise ValueError("cut_plan 结果无法与业务输入对账")
        if not (Decimal(bar["trim_mm"]) >= 0 and consumed <= stock["mm"]):
            raise ValueError("cut_plan 结果无法与业务输入对账")
    return {
        "order": output["order"],
        "ready": output["status"] == "ready",
        "segment_count": len(request.segments),
        "planned_segments": len(planned),
        "pre_cut_segments": len(cut),
        "short_segments": len(short),
        "bars_used": len(output["prep_list"]),
        "kept_reservations": len(output["kept_reservations"]),
        "released_reservations": len(output["released_reservations"]),
        "waste_pieces": len(output["waste"]),
        "screened_stock": len(output["screened"]),
        "total_trim_mm": fmt(
            sum((Decimal(bar["trim_mm"]) for bar in output["prep_list"]), Decimal(0))
        ),
    }
