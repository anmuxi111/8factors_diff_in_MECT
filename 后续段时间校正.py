"""Correct the clocks of EDFs exported from a later DAT, keeping waveform bytes exactly."""
import argparse
import csv
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil

import numpy as np

from 重复编号核对 import dat_clock
from EDF读取与核验 import Edf, write_table
from 全量批处理 import entries, file_check
from 本地配置 import BASE, choose_path, read_config
from DAT与配套文件解析 import field, info_metadata

STAGE=BASE/"后续段时间校正"
MANIFEST="逐访次核验.csv"
JOURNAL="核验进度.jsonl"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def shifted_note(block, offset):
    parts=[]
    for tal in block.split(b"\0"):
        if not tal:
            continue
        timing, annotation=tal.split(b"\x14",1)
        onset, separator, duration=timing.partition(b"\x15")
        t=Decimal(onset.decode("ascii"))+offset
        parts.append(format(t.normalize(),"+f").encode("ascii")+separator+duration+b"\x14"+annotation+b"\0")
    result=b"".join(parts)
    if len(result)>len(block):
        raise ValueError("Shifted annotation exceeds its original block size")
    return result.ljust(len(block),b"\0")


def rebase(source, destination, start, mode):
    original=source.read_bytes()
    e=Edf.read(source)
    if e.first_onset!=0 or e.start.date()!=start.date():
        raise ValueError(f"Unexpected original clock: {source}")
    data=bytearray(original)
    data[88:168]=field("Startdate "+start.strftime("%d-%b-%Y").upper()+" X X Independent",80)
    data[168:184]=start.strftime("%d.%m.%y%H.%M.%S").encode("ascii")
    offset=Decimal(start.microsecond)/1_000_000
    stride=2*int(e.offsets[-1])
    for record in range(e.count):
        position=e.header+record*stride
        for i in e.annotation_indices:
            left=position+2*int(e.offsets[i])
            right=position+2*int(e.offsets[i+1])
            data[left:right]=shifted_note(data[left:right],offset)
    destination.parent.mkdir(parents=True,exist_ok=True)
    destination.write_bytes(data)
    file_check(destination,start,e.count,tuple(e.signal_names),mode,len(original))
    compare=Edf.read(destination)
    wave_words=e.offsets[e.annotation_indices[0]]
    if e.fields!=compare.fields or not np.array_equal(e.samples[:,:wave_words],compare.samples[:,:wave_words]):
        raise ValueError(f"Waveform changed when correcting clock: {source}")
    return sha(original),sha(data)


def stage(target, config):
    STAGE.mkdir(exist_ok=False)
    with (target/MANIFEST).open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    records=entries(config)
    assert len(rows)==len(records)
    by_dat={r["所选DAT"]:r for r in rows}
    corrections=[]
    for record in records:
        dat,info=Path(record["dat"]),Path(record["info"])
        visit,paths=info_metadata(info,allow_repeated=record["info_key"] in config.get("allow_repeated_info", []))
        if dat==paths[0]:
            continue
        real,_=dat_clock(dat)
        row=by_dat[str(dat)]
        if datetime.fromisoformat(row["EDF起点"])==real:
            continue
        assert datetime.fromisoformat(row["EDF起点"])==visit
        row["EDF起点"]=real.isoformat()
        c=dict(病例目录=record["folder"],DAT=dat.name,Info=info.name,原Info起点=visit.isoformat(),
               校正后首样点=real.isoformat(),原起点提前秒=(real-visit).total_seconds())
        for mode in (0,1):
            source=Path(row[f"filter_{mode}"])
            relative=source.relative_to(target)
            before,after=rebase(source,STAGE/"EDF"/relative,real,mode)
            c[f"filter_{mode}"]=str(relative)
            c[f"原filter_{mode}_SHA256"]=before
            c[f"新filter_{mode}_SHA256"]=after
        corrections.append(c)
        print(f"Verified {len(corrections)} corrected visits",flush=True)
    if not corrections:
        print("没有需要校正起点的 EDF。")
        return
    write_table(STAGE/"后续段时间校正清单.csv",corrections)
    write_table(STAGE/MANIFEST,rows)
    times={r["所选DAT"]:r["EDF起点"] for r in rows}
    with (STAGE/JOURNAL).open("w",encoding="utf8") as f:
        for line in (target/JOURNAL).read_text(encoding="utf8").splitlines():
            row=json.loads(line)
            row["EDF起点"]=times[row["所选DAT"]]
            f.write(json.dumps(row,ensure_ascii=False)+"\n")


def publish(output_root):
    with (STAGE/"后续段时间校正清单.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    assert rows
    pending=[]
    for c in rows:
        for mode in (0,1):
            relative=Path(c[f"filter_{mode}"])
            target=output_root/relative
            source=STAGE/"EDF"/relative
            assert target.resolve().is_relative_to(output_root)
            assert sha(target.read_bytes())==c[f"原filter_{mode}_SHA256"]
            assert sha(source.read_bytes())==c[f"新filter_{mode}_SHA256"]
            pending.append((source,target))
    for name in (MANIFEST,JOURNAL):
        pending.append((STAGE/name,output_root/name))
    pending.append((STAGE/"后续段时间校正清单.csv",output_root/"后续段时间校正清单.csv"))
    for source,target in pending:
        temporary=target.with_name(target.name+".clock.new")
        with temporary.open("xb") as f:
            with source.open("rb") as original:
                shutil.copyfileobj(original,f)
        temporary.replace(target)
        assert sha(target.read_bytes())==sha(source.read_bytes())
    print(f"Published {len(rows)*2} clock corrections and the two updated manifests.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("stage","publish"))
    parser.add_argument("--out",type=Path)
    parser.add_argument("--config",type=Path)
    args=parser.parse_args()
    config=read_config(args.config)
    out=choose_path(args.out,config,"output","--out")
    if args.action=="stage":
        stage(out,config)
    else:
        publish(out)
