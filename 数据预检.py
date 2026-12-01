"""Read-only selection audit for the full DAT archive."""
import argparse
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path
import re

import openpyxl

from DAT与配套文件解析 import AUX, EEG_LABEL, info_metadata, read_amp, select_pat_labels
from EDF读取与核验 import write_table
from 本地配置 import choose_path, info_key, read_config

BASE = Path(__file__).resolve().parent
DAT_DATE = re.compile(r"^(\d{4}_\d{2}_\d{2})_")


def main(root, workbook, config):
    book = openpyxl.load_workbook(workbook, read_only=True, data_only=True)
    main_rows = book["被试完整信息"].iter_rows(values_only=True)
    headings = list(next(main_rows))
    case, folder, effective = (headings.index(name) for name in ("病例编号", "F盘病例文件夹名", "有效DAT文件数"))
    references = {row[folder]: (row[case], row[effective]) for row in main_rows if row[folder]}
    repeats = book["同日重复DAT明细"].iter_rows(values_only=True)
    headings = list(next(repeats))
    folder, dat, chosen = (headings.index(name) for name in ("F盘病例文件夹名", "DAT文件名", "是否选定"))
    spreadsheet_winners = {(row[folder], row[dat]) for row in repeats if row[chosen] == "是"}
    book.close()
    folders = sorted(p for p in root.iterdir() if p.is_dir())
    issues, selected, audit = [], [], []
    counts = Counter()
    candidate_sessions = defaultdict(list)
    summaries = []
    unknown_montages = Counter()
    repeats = set(config.get("allow_repeated_info", []))

    def issue(kind, folder, path, detail):
        issues.append(dict(问题=kind, 目录=folder.name, 路径=str(path), 详情=str(detail)))

    for folder in folders:
        days = defaultdict(list)
        files = [p for p in folder.rglob("*") if p.is_file()]
        data = sorted(p for p in files if p.suffix.lower() == ".dat")
        infos = [p for p in files if p.suffix.lower() == ".info"]
        linked = defaultdict(list)
        for info in infos:
            try:
                start, paths = info_metadata(info, allow_repeated=info_key(root, info) in repeats)
            except (ValueError, OSError) as exc:
                counts["info_errors"] += 1
                issue("Info无法解析", folder, info, exc)
                continue
            for path in paths:
                linked[path].append((info, start, paths))
            if len(paths) > 1:
                issue("一份Info列出多段DAT", folder, info, " | ".join(p.name for p in paths))
        for dat in data:
            size = dat.stat().st_size
            counts["dat"] += 1
            if not size:
                counts["empty"] += 1
                continue
            found = DAT_DATE.match(dat.name)
            if not found:
                issue("无法从DAT文件名确定日期", folder, dat, size)
                continue
            day = date.fromisoformat(found[1].replace("_", "-"))
            days[day].append((size, dat))
            candidate_sessions[folder.name.partition("-")[0], day].append((folder, size, dat))
            if size % 120:
                issue("非空DAT不是完整120字节帧", folder, dat, size)
        expected = references.get(folder.name)
        directory_matches = expected is not None and expected[1] == len(days)
        if not directory_matches:
            issue("与信息表的目录或有效DAT数不一致", folder, folder, f"表中 {expected}; 实测 {len(days)}")
        folder_winners = 0
        for day, candidates in sorted(days.items()):
            candidates.sort(reverse=True)
            size, dat = candidates[0]
            winners = [p for n,p in candidates if n==size]
            if len(winners) != 1:
                issue("同日最长并列", folder, dat, " | ".join(x.name for x in winners))
                continue
            counts["winner"] += 1
            folder_winners += 1
            winner_matches = len(candidates)==1 or (folder.name,dat.name) in spreadsheet_winners
            if not winner_matches:
                issue("与信息表的同日最长选择不一致", folder, dat, day)
            for n,p in candidates:
                audit.append(dict(目录=folder.name, 日期=day, DAT=str(p), 字节=n, 帧数=n//120, 同日非空数=len(candidates), 最长=(p==dat)))
            key = len(issues)
            matches = linked[dat]
            if len(matches) != 1:
                issue("最长DAT没有唯一引用它的Info", folder, dat, f"{len(matches)} 个")
                continue
            info, start, paths = matches[0]
            if start.date() != day:
                issue("Info采集日与DAT日期不一致", folder, info, f"{start.date()} / {day}")
            if size < 120*1024:
                issue("非空但不足一整秒", folder, dat, size//120)
            try:
                pat = info.with_suffix(".pat")
                labels = select_pat_labels(pat)
                raw_pat = pat.read_bytes()
                unknown = set()
                for pos in range(340, len(raw_pat)-339, 340):
                    label = "EEG " + raw_pat[pos+52:pos+116].decode("utf-16le", errors="replace").split("\0", 1)[0]
                    if raw_pat[pos+130] == 1 and label not in labels:
                        unknown.add(label)
                for name in unknown:
                    unknown_montages[name] += 1
                if unknown:
                    issue("PAT有旧代码未处理的启用通道", folder, pat, sorted(unknown))
                slots, refs = read_amp(info.with_suffix(".amp"))
                eeg = [EEG_LABEL.fullmatch(label) for label in labels if label not in AUX]
                if not eeg or any(m[1] not in slots for m in eeg) or any(AUX[l] not in slots for l in labels if l in AUX):
                    issue("AMP/PAT导联或槽位无法对应", folder, info, labels)
            except (ValueError, OSError, IndexError) as exc:
                issue("最长DAT配套文件无法使用", folder, info, exc)
            evt = info.with_suffix(".evt")
            if evt.exists() and evt.stat().st_size%244:
                issue("EVT长度不符合已验证格式", folder, evt, evt.stat().st_size)
            selected.append(dict(folder=folder.name, case=expected[0] if expected else "", date=str(day),
                                 dat=str(dat), info=str(info), info_key=info_key(root, info),
                                 info_paths=[str(p) for p in paths], frames=size//120,
                                 complete_frames=size%120==0, metadata_ok=len(issues)==key and directory_matches and winner_matches))
        summaries.append(dict(目录=folder.name, DAT数=len(data), 非空日期数=len(days), 最长选中数=folder_winners))
    for (prefix, day), candidates in candidate_sessions.items():
        folders_for_day = {folder.name for folder,_,_ in candidates}
        if len(folders_for_day) > 1:
            folder = candidates[0][0]
            issue("相同目录数字编号跨目录同日", folder, folder, f"{prefix} {day}: "+" | ".join(f"{f.name}/{p.name} ({n//120} 帧)" for f,n,p in candidates))
    write_table(BASE/"异常待确认.csv", issues)
    write_table(BASE/"DAT选择核对.csv", audit)
    write_table(BASE/"目录盘点.csv", summaries)
    (BASE/"selection.json").write_text(json.dumps(selected, ensure_ascii=False, indent=2), encoding="utf8")
    print("counts", counts, "issues", Counter(x["问题"] for x in issues), "unknown montage", unknown_montages)
    print("selected", len(selected), "mapped bytes", sum(x["frames"] for x in selected)*120)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path)
    parser.add_argument("--workbook",type=Path)
    parser.add_argument("--config",type=Path)
    args=parser.parse_args()
    config=read_config(args.config)
    root=choose_path(args.root,config,"root","--root")
    workbook=choose_path(args.workbook,config,"workbook","--workbook")
    main(root,workbook,config)
