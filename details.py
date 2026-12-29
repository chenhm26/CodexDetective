"""On-demand request history. Store only model metadata and counters."""

import csv
import tempfile
from datetime import datetime
from pathlib import Path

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


FIELDS = tuple(key for key, _ in COLUMNS)
PAGE_SIZE = 25


def turn_notice(turn, session, reports):
    notices = reports.turn_models(session.thread, turn) | session.reroutes.get(turn, set())
    return " / ".join(sorted(notices)) or "—"


def history_row(call, session, reports):
    return format_row(call, reports.compare(call), turn_notice(call.turn, session, reports))


def format_row(call, result, notice):
    return (
        datetime.fromtimestamp(call.at).isoformat(" ", timespec="seconds"),
        call.selected or "未知", call.requested or "未知", result.reported or (
            "未返回模型" if result.status == "未返回模型" else "未采集"),
        result.status, result.source or "—", notice,
        call.effort or "—", call.output, f"{call.rate:.1f}" if call.rate is not None else "—",
        call.inputs, call.cached, call.writes, batch_usd(call), call.response, call.turn or "",
    )


def names_differ(selected, requested, status):
    return (status in ("名称不同", "回报有差异")
            or (selected != "未知" and requested != "未知" and selected.casefold() != requested.casefold()))


def is_difference(row):
    return names_differ(row[1], row[2], row[4])


class RecordSnapshot:
    """Freeze the calls and their evidence, deferring display and CSV formatting."""

    def __init__(self, session, reports, provider, receipts=None):
        self.provider = provider
        self.calls = tuple(reversed(session.calls))
        self.matches = []
        self.notices = {}
        self.different = []
        self.missing = self.no_model = 0
        for i, call in enumerate(self.calls):
            match = reports.compare(call, receipt=receipts.get(call.response) if receipts else None)
            self.matches.append(match)
            if call.turn not in self.notices:
                self.notices[call.turn] = turn_notice(call.turn, session, reports)
            if match.status == "未知":
                self.missing += 1
            elif match.status == "未返回模型":
                self.no_model += 1
            if names_differ(call.selected or "未知", call.requested or "未知", match.status):
                self.different.append(i)

    def indices(self, differences):
        return self.different if differences else range(len(self.calls))

    def rows(self, indices):
        for i in indices:
            call = self.calls[i]
            yield format_row(call, self.matches[i], self.notices[call.turn])

    def view(self, page, differences):
        indices = self.indices(differences)
        result = {"provider": self.provider}
        if page is not None:
            pages = max(1, (len(indices) + PAGE_SIZE - 1) // PAGE_SIZE)
            if not 1 <= page <= pages:
                raise ValueError("明细页码超出范围")
            result.update(page=page, pages=pages, differences=differences, total=len(self.calls),
                          filtered=len(indices), missing=self.missing, noModel=self.no_model,
                          different=len(self.different))
            indices = indices[(page-1)*PAGE_SIZE:page*PAGE_SIZE]
        result["rows"] = [dict(zip(FIELDS, row), difference=is_difference(row)) for row in self.rows(indices)]
        return result


def export_csv(path, rows):
    def safe_row(row):
        return ["'" + value if isinstance(value, str) and value.lstrip()[:1] in {"=", "+", "-", "@"}
                else value for value in row]

    # A failure while formatting a later page must leave the destination intact.
    path = Path(path)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", newline="", encoding="utf-8-sig", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            writer = csv.writer(stream)
            writer.writerow([title for _, title in COLUMNS])
            writer.writerows(map(safe_row, rows))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
