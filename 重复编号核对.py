"""Read-only check of patient fields and DAT time overlaps for duplicate folder numbers."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import timedelta
import hashlib
from itertools import combinations
from pathlib import Path
import re
import struct
import unicodedata

from EDF读取与核验 import write_table
from 本地配置 import BASE, choose_path, read_config
from DAT与配套文件解析 import frame_time


def normalized_field(data, start):
    text = data[start:start+64].decode("utf-16le").split("\0",1)[0]
    return unicodedata.normalize("NFKC", text).strip().casefold()


def dat_clock(path):
    with path.open("rb") as stream:
        first = struct.unpack("<60H",stream.read(120))
        stream.seek(-120,2)
        last = struct.unpack("<60H",stream.read(120))
    for row in (first,last):
        if (row[0],row[1],row[18],row[19])!=(0x4d48,0x434f,120,0):
            raise ValueError(f"DAT frame markers differ: {path}")
    return frame_time(first),frame_time(last)


def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for data in iter(lambda:f.read(1024*1024),b""):
            h.update(data)
    return h.hexdigest()


def main(root):
    groups=defaultdict(list)
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        groups[folder.name.split("-",1)[0]].append(folder)
    groups={n:v for n,v in groups.items() if len(v)>1}
    with (BASE/"DAT选择核对.csv").open(encoding="utf-8-sig",newline="") as f:
        winners={Path(r["DAT"]) for r in csv.DictReader(f) if r["最长"]=="True"}
    results=[]; observed=[]; folder_records=[]
    for number, folders in groups.items():
        folder_names={}
        dats=[]
        for folder in folders:
            names=Counter()
            ids1=Counter()
            ids2=Counter()
            for info in folder.glob("*.Info"):
                data=info.read_bytes()
                if data[13868:13872]!=b"IPTI":
                    raise ValueError(f"Unrecognized IPTI fields: {info.name}")
                id1,id2,name=(normalized_field(data,offset) for offset in (13872,13936,14000))
                ids1[id1]+=1;ids2[id2]+=1;names[name]+=1
            folder_names[folder]=set(names)-{""}
            numbered_suffix=folder.name.split("-",1)[1]
            folder_records.append(dict(目录=folder.name,数字编号=number,Info数=sum(ids1.values()),第一编号匹配目录次数=ids1[number],第二编号匹配目录次数=ids2[number],姓名非空数=sum(names.values())-names[""],不同姓名数=len(folder_names[folder]),目录有姓名=bool(numbered_suffix),目录姓名被Info证实=(numbered_suffix in names if numbered_suffix else "")))
            for path in folder.glob("*.dat"):
                size=path.stat().st_size
                if size:
                    start,end=dat_clock(path)
                    dats.append((path, size, start, end))
        joint_names=set().union(*folder_names.values())
        with_name=sum(bool(n) for n in folder_names.values())
        pair_count=overlap_count=winner_overlaps=identical_count=total_pairs=0
        for (a, sa, a0, a1),(b, sb, b0, b1) in combinations(dats,2):
            if a.parent==b.parent:
                continue
            total_pairs+=1
            if a0.date()!=b0.date() and (a1<b0 or b1<a0) and sa!=sb:
                continue
            # Include the last actual sample interval for adjacent millisecond timestamps.
            overlap=max(timedelta(),min(a1,b1)+timedelta(seconds=1/1024)-max(a0,b0)).total_seconds()
            identical=(sha(a)==sha(b)) if sa==sb else False
            pair_count+=a0.date()==b0.date()
            overlap_count+=overlap>0
            both_winners=a in winners and b in winners
            winner_overlaps+=overlap>0 and both_winners
            identical_count+=identical
            if a0.date()==b0.date() or identical or overlap:
                observed.append(dict(数字编号=number,目录甲=a.parent.name,DAT甲=a.name,目录乙=b.parent.name,DAT乙=b.name,起始甲=a0.isoformat(),末帧甲=a1.isoformat(),起始乙=b0.isoformat(),末帧乙=b1.isoformat(),重叠秒=overlap,字节完全相同=identical,两份均为各目录最长=both_winners))
        results.append(dict(数字编号=number,目录数=len(folders),非空DAT数=len(dats),有姓名目录数=with_name,组内不同姓名数=len(joint_names),跨目录同日DAT对数=pair_count,时间重叠对数=overlap_count,各自最长且重叠对数=winner_overlaps,跨目录完全相同DAT对数=identical_count,跨目录总对数=total_pairs))
    write_table(BASE/"重复编号_组级身份核对.csv",results)
    write_table(BASE/"重复编号_目录身份字段核对.csv",folder_records)
    write_table(BASE/"重复编号_DAT时间对照.csv",observed)
    print("groups",len(results), "Folders",len(folder_records), "nonempty",sum(x["非空DAT数"] for x in results))
    print("names",Counter((x["有姓名目录数"],x["组内不同姓名数"]) for x in results))
    print("overlaps",sum(x["时间重叠对数"] for x in results), "same day pairs",sum(x["跨目录同日DAT对数"] for x in results), "all pairs",sum(x["跨目录总对数"] for x in results), "duplicates",sum(x["跨目录完全相同DAT对数"] for x in results))
    for x in results:
        print(*x.values())


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path)
    parser.add_argument("--config",type=Path)
    args=parser.parse_args()
    main(choose_path(args.root,read_config(args.config),"root","--root"))
