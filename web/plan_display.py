from reverse_trip.models import AccumulatedCost
from reverse_trip.services.presentation import WAIT_NOTE


def departure_order(nodes):
    if not nodes:
        return
    total = nodes[-1].accumulated_cost
    for index in range(len(nodes) - 1, -1, -1):
        # The engine's cumulative costs include the current node and its downstream nodes.
        downstream = nodes[index - 1].accumulated_cost if index else AccumulatedCost()
        yield nodes[index], total.model_copy(update={
            "known_low": total.known_low - downstream.known_low,
            "known_high": total.known_high - downstream.known_high,
            "unverified_node_ids": tuple(reversed(total.unverified_node_ids[len(downstream.unverified_node_ids):])),
        })


def profile_text(steady, tight):
    """Keep each note attached to the timing that produced it."""
    return tuple(note if note in steady and note in tight else f"{'稳妥' if note in steady else '紧凑'} · {note}"
                 for note in dict.fromkeys((*steady, *tight)))


def node_details(node):
    details = node.model_dump(exclude={"id", "latest_arrival", "downstream_deadline", "duration_range",
                                       "planned_minutes", "pickup_wait_buffer_minutes", "source", "uncertainty",
                                       "evidence", "evidence_status", "presentation"})
    unknown = details["accumulated_cost"].pop("unverified_node_ids")
    details["accumulated_cost"]["unverified_count"] = len(unknown)
    details["sources"] = tuple(source.model_dump(exclude={"retrieved_at"}) for source in node.source
                               if not (source.provider == "planner" and source.tool.startswith("buffer_policy:")))
    details["precision"] = node.uncertainty.precision
    details["flags"] = node.uncertainty.flags
    details["reasons"] = tuple(reason for reason in node.uncertainty.reasons
                               if reason != "通勤高峰路况可能波动" and not reason.startswith("实际叫车等待未核实，"))
    details["evidence_status"] = {trigger: status for trigger, status in node.evidence_status.items()
                                  if trigger != "transfer_risk"}
    details["evidence"] = tuple(item for item in node.evidence if item.trigger != "transfer_risk")
    presentation = node.presentation
    details["presentation"] = presentation.model_dump(exclude={"notes"}, exclude_defaults=True) if presentation else {}
    details["notes"] = tuple(note for note in (presentation.notes if presentation else ()) if note != WAIT_NOTE)
    return details


def can_merge(steady, tight):
    if not (steady and tight and steady.latest_departure and tight.latest_departure):
        return False
    if (steady.mode, steady.status, steady.issues, len(steady.nodes)) != (
            tight.mode, tight.status, tight.issues, len(tight.nodes)):
        return False
    for first, second in zip(steady.nodes, tight.nodes):
        if first.layer == "local" and not first.route_id:
            return False
        if node_details(first) != node_details(second):
            return False
        # An extra transfer-risk lookup may be triggered by only one profile's time window.
        if "transfer_risk" in first.evidence_status and "transfer_risk" in second.evidence_status:
            if first.evidence_status["transfer_risk"] != second.evidence_status["transfer_risk"]:
                return False
            if tuple(hit for hit in first.evidence if hit.trigger == "transfer_risk") != tuple(
                    hit for hit in second.evidence if hit.trigger == "transfer_risk"):
                return False
    return bool(steady.nodes)


def time_range(first, second):
    earlier, later = sorted((first, second))
    if earlier == later:
        return f"{earlier:%m-%d %H:%M}"
    right = f"{later:%H:%M}" if earlier.date() == later.date() else f"{later:%m-%d %H:%M}"
    return f"{earlier:%m-%d %H:%M}–{right}"


def rail_arrival_comparison(steady, tight):
    first, second = (next((node.service for node in variant.nodes if node.service and node.service.mode == "rail"), None)
                     for variant in (steady, tight))
    if not (first and second) or first.id == second.id:
        return None
    minutes = int(abs((first.scheduled_arrival - second.scheduled_arrival).total_seconds()) // 60)
    hours, remainder = divmod(minutes, 60)
    difference = f"{hours} 小时 {remainder} 分钟" if hours else f"{remainder} 分钟"
    return (f"计划到站　稳妥 {first.number} · {first.destination.name} {first.scheduled_arrival:%m-%d %H:%M} / "
            f"紧凑 {second.number} · {second.destination.name} {second.scheduled_arrival:%m-%d %H:%M}"
            f"　相差 {difference}")
