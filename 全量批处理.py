"""Convert the approved longest DAT per source directory/date into two EDF+C archives."""
import argparse
import csv
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from fractions import Fraction
import json
from pathlib import Path
import shutil
import time

from EDF读取与核验 import Edf, write_table
from 双模式信号转换 import convert_both, onset_text
from DAT与配套文件解析 import FS, info_metadata, select_pat_labels
from 本地配置 import choose_path, read_config

BASE = Path(__file__).resolve().parent


def entries(config):
    entries = json.loads((BASE / "selection.json").read_text(encoding="utf8"))
    with (BASE / "DAT选择核对.csv").open(encoding="utf-8-sig", newline="") as f:
        chosen = {Path(r["DAT"]) for r in csv.DictReader(f) if r["最长"] == "True"}
    if not chosen or chosen != {Path(entry["dat"]) for entry in entries}:
        raise ValueError("Selected records differ from the approved inventory")
    expected = config.get("expected_visits")
    if expected is not None and len(entries) != expected:
        raise ValueError("Selected record count differs from expected_visits")
    issues=BASE/"异常待确认.csv"
    if issues.is_file():
        blocking={"同日最长并列","无法从DAT文件名确定日期","与信息表的目录或有效DAT数不一致"}
        with issues.open(encoding="utf-8-sig",newline="") as f:
            if any(r["问题"] in blocking for r in csv.DictReader(f)):
                raise ValueError("请先检查异常待确认.csv 中的筛选问题")
    if any(not r["metadata_ok"] or not r["complete_frames"] for r in entries):
        raise ValueError("Selection contains an unapproved format exception")
    if len({(r["folder"], r["date"]) for r in entries}) != len(entries):
        raise ValueError("Output contains a duplicate directory/date")
    return sorted(entries, key=lambda r:(r["folder"], r["date"]))


def file_check(path, start, seconds, labels, mode, size):
    e=Edf.read(path)
    fractional_start=Fraction(start.microsecond,1_000_000)
    if (e.tag!="EDF+C" or e.start!=start.replace(microsecond=0) or e.duration!=seconds or e.seconds_per_record!=1
        or e.first_onset!=fractional_start or not e.regular_clock or tuple(e.signal_names)!=labels
        or len(e.annotation_indices)!=10 or any(e.fields[8][i]!="60" for i in e.annotation_indices)
        or any(e.sample_rate(i)!=FS for i in e.signal_names.values())
        or path.stat().st_size!=size):
        raise ValueError(f"Generated EDF verification failed: {path}")
    i=e.signal_names[e.eeg_names[0]]
    if e.fields[7][i] != ("HP:0.53 Hz LP:35 Hz N:50" if mode else "LP:511 Hz N:OFF"):
        raise ValueError(f"Wrong filter marking in {path}")
    end=f"{onset_text(seconds+float(fractional_start))}\x14Recording ends\x14\0".encode("ascii")
    if not any(end in e.samples[0,e.offsets[j]:e.offsets[j+1]].tobytes() for j in e.annotation_indices):
        raise ValueError(f"Recording ends does not agree with the EDF count: {path}")


def one(entry, out, completed, config):
    info,dat=Path(entry["info"]),Path(entry["dat"])
    final={mode:out/f"filter_{mode}"/entry["folder"]/(dat.stem+".edf") for mode in (1,0)}
    if final[0].exists() or final[1].exists():
        if str(dat) not in completed or not all(p.is_file() for p in final.values()):
            raise FileExistsError(f"Existing output without a complete journal entry: {dat}")
        row=completed[str(dat)]
        start=datetime.fromisoformat(row["EDF起点"])
        labels=select_pat_labels(info.with_suffix(".pat"))
        for mode,path in final.items():
            file_check(path,start,row["EDF整秒"],labels,mode,row["每份EDF字节"])
        return row
    partial={mode:p.with_suffix(".edf.partial") for mode,p in final.items()}
    if any(p.exists() for p in partial.values()):
        raise FileExistsError(f"Temporary result already exists for {dat}")
    created=[]
    try:
        start,n,drop,labels,skipped,meta=convert_both(
            info,dat,partial,repeated=entry["info_key"] in config.get("allow_repeated_info", []),
            allowed_unmapped=config.get("allow_outside_events", {}).get(entry["info_key"], []),
        )
        if n != entry["frames"]:
            raise ValueError(f"DAT size changed since inventory: {dat}")
        for mode,p in partial.items():
            file_check(p,start,n//FS,labels,mode,meta[mode]["expected_bytes"])
        for mode,p in partial.items():
            p.rename(final[mode])
            created.append(final[mode])
    except Exception:
        for p in [*created,*partial.values()]:
            p.unlink(missing_ok=True)
        raise
    return {"病例目录":entry["folder"],"日期":entry["date"],"所选DAT":str(dat),"Info":str(info),
            "EDF起点":start.isoformat(),"DAT帧数":n,"裁去真实尾点":drop,"EDF整秒":n//FS,
            "波形通道数":len(labels),"注释块数":10*(n//FS),"每份EDF字节":meta[0]["expected_bytes"],
            "filter_1限幅点数":meta[1]["clipped"],"filter_0限幅点数":meta[0]["clipped"],
            "filter_1":str(final[1]),"filter_0":str(final[0]),
            "区间外事件":json.dumps(skipped,ensure_ascii=False) if skipped else ""}


def estimate(records):
    total=0
    for entry in records:
        labels=select_pat_labels(Path(entry["info"]).with_suffix(".pat"))
        sec=entry["frames"]//FS
        total+=2*(256*(len(labels)+11)+sec*(len(labels)*2048+1200))
    return total


def run(records,out,workers,config):
    started=time.perf_counter()
    out.mkdir(parents=True,exist_ok=True)
    journal=out/"核验进度.jsonl"
    completed={}
    if journal.is_file():
        for line in journal.read_text(encoding="utf8").splitlines():
            row=json.loads(line)
            completed[row["所选DAT"]]=row
    rows=[]; failures=[]; pending={}; it=iter(records)
    with journal.open("a",encoding="utf8") as f, ThreadPoolExecutor(max_workers=workers) as executor:
        def schedule():
            entry=next(it,None)
            if entry is not None:
                pending[executor.submit(one,entry,out,completed,config)]=entry
        for _ in range(workers):
            schedule()
        while pending:
            done,_=wait(pending,return_when=FIRST_COMPLETED)
            for task in done:
                entry=pending.pop(task)
                try:
                    row=task.result()
                except Exception as error:
                    failures.append(dict(目录=entry["folder"],DAT=entry["dat"],异常=str(error)))
                    print(f"PAUSE: {entry['folder']} {Path(entry['dat']).name}: {error}",flush=True)
                    continue
                rows.append(row)
                if row["所选DAT"] not in completed:
                    f.write(json.dumps(row,ensure_ascii=False)+"\n")
                if len(rows)%50==0 or len(rows)==len(records):
                    f.flush()
                    print(f"{len(rows)}/{len(records)} visits verified ({time.perf_counter()-started:.1f}s)",flush=True)
            if not failures:
                for _ in done:
                    schedule()
    write_table(out/"逐访次核验.csv",sorted(rows,key=lambda r:(r["病例目录"],r["日期"])))
    if failures:
        write_table(out/"待确认异常.csv",failures)
        raise SystemExit(2)
    actual={str(p) for p in out.glob("filter_*/*/*.edf")}
    assert actual=={r[key] for r in rows for key in ("filter_0","filter_1")}
    print(f"Complete: {len(rows)} visits, {len(actual)} EDF files",flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path)
    parser.add_argument("--config",type=Path)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--estimate",action="store_true")
    options=parser.parse_args()
    if options.workers<1:
        parser.error("--workers must be at least 1")
    config=read_config(options.config)
    records=entries(config)
    if options.estimate:
        print("Visits",len(records),"Output bytes",estimate(records))
    else:
        out=choose_path(options.out,config,"output","--out")
        if config.get("root") and out.is_relative_to(Path(config["root"]).resolve()):
            parser.error("输出目录应放在数据源目录之外")
        print("Archival target",out,"Free bytes",shutil.disk_usage(out.anchor).free,flush=True)
        run(records,out,options.workers,config)
