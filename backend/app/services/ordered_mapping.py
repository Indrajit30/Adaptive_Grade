"""Use the instructor's ordered-paper assumption only for missing continuation labels."""

import re
from copy import deepcopy


def apply_order(proposal, previous, allowed):
    result = deepcopy(proposal)
    if previous not in allowed or result.get("disposition") != "questions":
        return result
    regions = result.get("regions", [])
    warnings = result.get("warnings", [])
    # Explicit backwards numbering is evidence against the ordering assumption.
    for region in regions:
        qid = region.get("question_id")
        if qid in allowed and allowed.index(qid) < allowed.index(previous):
            region["uncertain"] = True
            result["warnings"] = [
                *warnings,
                "Printed question order conflicts with the ordered-paper assumption.",
            ]
            return result
    missing_label_only = bool(warnings) and all(
        re.search(r"(?:missing|no |not .*printed|continuation|association)", w, re.I)
        and not re.search(
            r"(?:illegib|unreadab|cut.?off|reorder|conflict|overlap|multiple|different question)",
            w,
            re.I,
        )
        for w in warnings
    )
    if not missing_label_only or not regions:
        return result
    if any(
        r.get("question_id") not in {None, previous} or not r.get("anchor", "").strip()
        for r in regions
    ):
        return result
    for region in regions:
        # A visible different printed question must never be overridden by this shortcut.
        match = re.search(r"(?:Question\s*|Q)(\d+)", region["anchor"], re.I)
        if match and ("Q" + match[1]).casefold() != previous.casefold():
            return result
    for region in regions:
        region.update(question_id=previous, uncertain=False, mapping_basis="ordered_continuation")
    result["warnings"] = []
    return result
