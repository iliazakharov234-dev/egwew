# -*- coding: utf-8 -*-
"""Чистые функции показателей, сводок и временных корзин (FR-23, FR-26—FR-28)."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from .models import ResponseTimeStats, TimeInterval, format_utc, parse_utc

CHART_BUCKET_SIZES: tuple[int, ...] = (
    60,
    300,
    900,
    1800,
    3600,
    7200,
    21600,
    43200,
    86400,
    604800,
)


def nearest_rank_percentile(values: Sequence[float], p: float) -> float | None:
    """Перцентиль по методу ближайшего ранга: элемент № ceil(p*n) (1-based)."""
    data = [float(v) for v in values]
    n = len(data)
    if n == 0:
        return None
    if p <= 0:
        return float(min(data))
    if p >= 1:
        return float(max(data))
    ordered = sorted(data)
    rank = math.ceil(round(p * n, 9))
    if rank < 1:
        rank = 1
    if rank > n:
        rank = n
    return float(ordered[rank - 1])


def response_stats(values: Sequence[float]) -> ResponseTimeStats:
    """Статистика времени ответа по успешным измерениям."""
    data = [float(v) for v in values if v is not None]
    count = len(data)
    if count == 0:
        return ResponseTimeStats(count=0, min_ms=None, avg_ms=None, max_ms=None, p95_ms=None)
    return ResponseTimeStats(
        count=count,
        min_ms=min(data),
        avg_ms=sum(data) / count,
        max_ms=max(data),
        p95_ms=nearest_rank_percentile(data, 0.95),
    )


def availability(total_runs: int, successful_runs: int) -> float | None:
    """Доступность A = S / T * 100 %, округление до 2 знаков; None при T = 0."""
    total = int(total_runs)
    if total <= 0:
        return None
    success = max(0, min(int(successful_runs), total))
    return round(success * 100.0 / total, 2)


def build_hourly_summaries(entries: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Строит часовые сводки из элементов (target_id, kind, bucket_start, success, value_ms)."""
    groups: dict[tuple[int, str, str], list[Mapping[str, Any]]] = {}
    for entry in entries:
        key = (
            int(entry["target_id"]),
            str(entry["kind"]),
            str(entry["bucket_start"]),
        )
        groups.setdefault(key, []).append(entry)

    summaries: list[dict[str, Any]] = []
    for (target_id, kind, bucket_start), items in groups.items():
        total = len(items)
        failed = sum(1 for item in items if not bool(item.get("success")))
        successful_values: list[float] = []
        for item in items:
            if bool(item.get("success")):
                value = item.get("value_ms")
                if value is not None:
                    successful_values.append(float(value))
        stats = response_stats(successful_values)
        summaries.append(
            {
                "target_id": target_id,
                "kind": kind,
                "bucket_start": bucket_start,
                "total_count": total,
                "failure_count": failed,
                "rtt_min_ms": stats.min_ms,
                "rtt_avg_ms": stats.avg_ms,
                "rtt_max_ms": stats.max_ms,
                "rtt_p95_ms": stats.p95_ms,
            }
        )
    summaries.sort(key=lambda row: (row["bucket_start"], row["target_id"], row["kind"]))
    return summaries


def chart_buckets(from_utc: str, to_utc: str, max_points: int) -> tuple[int, list[str]]:
    """Выбирает размер корзины и список начал корзин, выровненных по UTC."""
    from_dt = parse_utc(from_utc, field="from")
    to_dt = parse_utc(to_utc, field="to")
    from_epoch = int(from_dt.timestamp())
    to_epoch = int(to_dt.timestamp())
    if to_epoch < from_epoch:
        raise ValueError("to_utc must not be less than from_utc")
    limit = max(1, int(max_points))

    def bucket_count(size: int) -> int:
        first = math.floor(from_epoch / size) * size
        last = math.floor(to_epoch / size) * size
        return (last - first) // size + 1

    size = CHART_BUCKET_SIZES[-1]
    for candidate in CHART_BUCKET_SIZES:
        if bucket_count(candidate) <= limit:
            size = candidate
            break
    else:
        span = max(0, to_epoch - from_epoch)
        multiplier = max(1, math.ceil(span / (CHART_BUCKET_SIZES[-1] * limit))) if span else 1
        size = CHART_BUCKET_SIZES[-1] * multiplier

    first = math.floor(from_epoch / size) * size
    last = math.floor(to_epoch / size) * size
    starts: list[str] = []
    epoch = first
    while epoch <= last:
        dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
        starts.append(format_utc(dt))
        epoch += size
    return int(size), starts


def merge_intervals(
    intervals: Iterable[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """Объединяет пересекающиеся/смежные интервалы [начало, конец]."""
    ordered = sorted(
        ((start, end) for start, end in intervals if end > start),
        key=lambda item: (item[0], item[1]),
    )
    merged: list[tuple[datetime, datetime]] = []
    for start, end in ordered:
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            prev_start, prev_end = merged[-1]
            if end > prev_end:
                merged[-1] = (prev_start, end)
    return merged


def no_data_intervals(
    from_utc: str,
    to_utc: str,
    coverage: Iterable[tuple[datetime, datetime]],
) -> list[TimeInterval]:
    """Разность [from, to] и покрытия monitor_intervals."""
    from_dt = parse_utc(from_utc, field="from")
    to_dt = parse_utc(to_utc, field="to")
    if to_dt <= from_dt:
        return []
    clipped: list[tuple[datetime, datetime]] = []
    for start, end in coverage:
        s = max(start, from_dt)
        e = min(end, to_dt)
        if e > s:
            clipped.append((s, e))
    merged = merge_intervals(clipped)
    gaps: list[TimeInterval] = []
    cursor = from_dt
    for start, end in merged:
        if start > cursor:
            gaps.append(TimeInterval(from_utc=format_utc(cursor), to_utc=format_utc(start)))
        if end > cursor:
            cursor = end
    if cursor < to_dt:
        gaps.append(TimeInterval(from_utc=format_utc(cursor), to_utc=format_utc(to_dt)))
    return gaps


def stats_from_summary_and_raw(
    summary_rows: Sequence[Mapping[str, Any]],
    raw_values: Sequence[float],
) -> ResponseTimeStats:
    """Объединяет статистику сводных строк и точных сырых значений.

    Для сводной части среднее взвешивается по числу успешных элементов,
    p95 — максимум часовых p95 (консервативная оценка); для сырых — точный p95.
    """
    raw = [float(v) for v in raw_values if v is not None]
    raw_stats = response_stats(raw)

    success_total = 0
    weighted_sum = 0.0
    weighted_count = 0
    mins: list[float] = []
    maxs: list[float] = []
    p95s: list[float] = []

    for row in summary_rows:
        total_count = int(_row_get(row, "total_count", 0) or 0)
        failure_count = int(_row_get(row, "failure_count", 0) or 0)
        succ = max(0, total_count - failure_count)
        if succ <= 0:
            continue
        rtt_min = _row_get(row, "rtt_min_ms")
        rtt_avg = _row_get(row, "rtt_avg_ms")
        rtt_max = _row_get(row, "rtt_max_ms")
        rtt_p95 = _row_get(row, "rtt_p95_ms")
        success_total += succ
        if rtt_min is not None:
            mins.append(float(rtt_min))
        if rtt_max is not None:
            maxs.append(float(rtt_max))
        if rtt_avg is not None:
            weighted_sum += float(rtt_avg) * succ
            weighted_count += succ
        if rtt_p95 is not None:
            p95s.append(float(rtt_p95))

    raw_count = len(raw)
    count = success_total + raw_count
    if count == 0:
        return ResponseTimeStats(count=0, min_ms=None, avg_ms=None, max_ms=None, p95_ms=None)

    if raw_stats.min_ms is not None:
        mins.append(raw_stats.min_ms)
    if raw_stats.max_ms is not None:
        maxs.append(raw_stats.max_ms)
    if raw_stats.p95_ms is not None:
        p95s.append(raw_stats.p95_ms)
    weighted_sum += sum(raw)
    weighted_count += raw_count

    return ResponseTimeStats(
        count=count,
        min_ms=min(mins) if mins else None,
        avg_ms=(weighted_sum / weighted_count) if weighted_count else None,
        max_ms=max(maxs) if maxs else None,
        p95_ms=max(p95s) if p95s else None,
    )


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default
