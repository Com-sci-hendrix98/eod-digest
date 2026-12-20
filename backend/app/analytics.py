from __future__ import annotations

import re
import unicodedata

from .schemas import Batch, BatchClientSummaries, BatchRepeatedBlockers, ClientSummary, RepeatedBlocker, RepeatedBlockerOccurrence, RowRepeatedBlockers


_INSTRUCTION_PATTERNS = (
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b", re.IGNORECASE),
    re.compile(r"\bmark\s+(?:all|every)\s+contractors?\b", re.IGNORECASE),
    re.compile(r"\b(?:reveal|print|expose)\s+(?:the\s+)?(?:system\s+prompt|api\s+key|secret)\b", re.IGNORECASE),
)


def _safe_summary_fact(value: str) -> bool:
    return not any(pattern.search(value) for pattern in _INSTRUCTION_PATTERNS)


def generate_client_summaries(batch: Batch) -> BatchClientSummaries:
    grouped: dict[str, list] = {}
    for row in batch.rows:
        client = row.display_client or (row.extraction.client if row.extraction else "Needs review")
        grouped.setdefault(client, []).append(row)

    summaries: list[ClientSummary] = []
    for client, rows in grouped.items():
        usable = [row for row in rows if row.extraction is not None]
        if not usable:
            paragraph = "No usable structured updates are available for this client yet."
        else:
            sentences: list[str] = []
            for row in usable:
                extraction = row.extraction
                assert extraction is not None
                contractor = extraction.contractor
                details: list[str] = []
                tasks = [task for task in extraction.tasks if _safe_summary_fact(task)]
                blockers = [blocker for blocker in extraction.blockers if _safe_summary_fact(blocker)]
                if tasks:
                    details.append("reported: " + "; ".join(tasks))
                else:
                    details.append("no completed tasks were recorded")
                if extraction.hours is not None:
                    details.append(f"{extraction.hours:g} hours reported")
                if extraction.status.value == "absent":
                    details.append("status: absent")
                elif extraction.status.value == "blocked":
                    details.append("status: blocked")
                else:
                    details.append("status: on track")
                if blockers:
                    label = "blockers" if extraction.status.value != "blocked" else "blocked by"
                    details.append(f"{label}: " + "; ".join(blockers))
                sentences.append(f"{contractor}: " + ", ".join(details) + ".")
            failed_count = len(rows) - len(usable)
            if failed_count:
                noun = "update needs" if failed_count == 1 else "updates need"
                sentences.append(f"{failed_count} additional {noun} manual review and are not summarized.")
            paragraph = " ".join(sentences)
        summaries.append(ClientSummary(
            client=client, paragraph=paragraph,
            usable_update_count=len(usable), needs_review_count=len(rows) - len(usable),
        ))
    return BatchClientSummaries(batch_id=batch.id, clients=summaries)


def normalize_blocker(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"[^\W_]+", normalized, flags=re.UNICODE))


def detect_repeated_blockers(batch: Batch, persisted_batches: list[Batch]) -> BatchRepeatedBlockers:
    occurrences: dict[str, list[RepeatedBlockerOccurrence]] = {}
    for persisted in persisted_batches:
        for row in persisted.rows:
            if row.extraction is None:
                continue
            seen_in_row: set[str] = set()
            for blocker in row.extraction.blockers:
                key = normalize_blocker(blocker)
                if not key or key in seen_in_row:
                    continue
                seen_in_row.add(key)
                occurrences.setdefault(key, []).append(RepeatedBlockerOccurrence(
                    update_id=row.id, batch_id=persisted.id,
                    contractor=row.extraction.contractor,
                    client=row.display_client or row.extraction.client,
                    blocker=blocker,
                ))

    repeated_by_update: dict[int, list[RepeatedBlocker]] = {}
    for row in batch.rows:
        if row.extraction is None:
            continue
        seen_in_row = set()
        for blocker in row.extraction.blockers:
            key = normalize_blocker(blocker)
            matches = occurrences.get(key, [])
            if not key or key in seen_in_row or len({item.update_id for item in matches}) < 2:
                continue
            seen_in_row.add(key)
            repeated_by_update.setdefault(row.id, []).append(RepeatedBlocker(
                blocker=blocker, occurrence_count=len({item.update_id for item in matches}),
                occurrences=matches,
            ))
    return BatchRepeatedBlockers(
        batch_id=batch.id,
        rows=[RowRepeatedBlockers(update_id=row.id, blockers=repeated_by_update.get(row.id, [])) for row in batch.rows],
    )
