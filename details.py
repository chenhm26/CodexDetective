"""On-demand request history. Store only model metadata and counters."""

import csv
from datetime import datetime

from pricing import batch_usd


COLUMNS = (
    ("time", "请求完成时间"),
    ("selected", "轮次选择"),
    ("requested", "请求模型"),
    ("reported", "回包模型"),
    ("status", "请求与回包"),
    ("source", "回包依据"),
    ("notice", "该轮另有报告"),
    ("effort", "推理强度"),
    ("output", "输出量"),
    ("rate", "上批 tok/s"),
    ("inputs", "输入量（含缓存）"),
    ("cached", "缓存读取"),
    ("writes", "缓存写入"),
    ("usd", "API 等值 USD"),
    ("response", "响应 ID"),
    ("turn", "轮次 ID"),
)


def history_row(call, session, reports):
    result = reports.compare(call)
    notices = reports.turn_models(session.thread, call.turn) | session.reroutes.get(call.turn, set())
    return (
        datetime.fromtimestamp(call.at).strftime("%Y-%m-%d %H:%M:%S"),
        call.selected or "未知", call.requested or "未知", result.reported or (
            "未返回模型" if result.status == "未返回模型" else "未采集"),
        result.status, result.source or "—", " / ".join(sorted(notices)) or "—",
        call.effort or "—", call.output, f"{call.rate:.1f}" if call.rate is not None else "—",
        call.inputs, call.cached, call.writes, batch_usd(call), call.response, call.turn or "",
    )


def is_difference(row):
    return (row[4] in ("名称不同", "回报有差异")
            or ("未知" not in row[1:3] and row[1].casefold() != row[2].casefold()))


def export_csv(path, rows):
    def cell(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    with open(path, "w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow([title for _, title in COLUMNS])
        writer.writerows([cell(value) for value in row] for row in rows)
