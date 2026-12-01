"""Keep the workbook intact and transfer only the authored special-event column."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
from zipfile import ZipFile

from lxml import etree as ET
from openpyxl import load_workbook

STAGE=Path(__file__).resolve().parent/"信息表"
ORIGINAL=STAGE/"原表.xlsx"
READY=STAGE/"MECT被试完整信息表_特殊事件.xlsx"
SHEET="xl/worksheets/sheet1.xml"
TABLE="xl/tables/table1.xml"
NS="{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

def snapshot(source, events):
    STAGE.mkdir(exist_ok=True)
    if ORIGINAL.exists():
        raise FileExistsError(ORIGINAL)
    shutil.copyfile(source,ORIGINAL)
    w=load_workbook(ORIGINAL,read_only=True)
    sheet=w["被试完整信息"]
    assert sheet.max_column==28
    updates={"AC1":"特殊事件"}
    for i,row in enumerate(sheet.iter_rows(min_row=2,min_col=2,max_col=2,values_only=True),2):
        if row[0] in events:
            updates[f"AC{i}"]=events[row[0]]
    assert len(updates)==len(events)+1
    (STAGE/"事件单元格.json").write_text(json.dumps(updates,ensure_ascii=False,indent=2),encoding="utf8")
    (STAGE/"原表SHA256.txt").write_text(hashlib.sha256(ORIGINAL.read_bytes()).hexdigest(),encoding="ascii")


def merge():
    updates=json.loads((STAGE/"事件单元格.json").read_text(encoding="utf8"))
    authored=load_workbook(STAGE/"新增列草稿.xlsx",read_only=True).worksheets[0]
    assert all(authored[k].value==v for k,v in updates.items())
    with ZipFile(ORIGINAL) as old, ZipFile(READY,"w") as new:
        ws=ET.fromstring(old.read(SHEET))
        table=ET.fromstring(old.read(TABLE))
        dimension=ws.find(NS+"dimension")
        assert dimension.get("ref")==table.get("ref")=="A1:AB749"
        for node in (dimension,table,table.find(NS+"autoFilter")):
            node.set("ref","A1:AC749")
        columns=table.find(NS+"tableColumns")
        assert len(columns)==28
        columns.set("count","29")
        ET.SubElement(columns,NS+"tableColumn",id="29",name=updates["AC1"])
        ET.SubElement(ws.find(NS+"cols"),NS+"col",min="29",max="29",width="52",customWidth="1")
        for row in ws.find(NS+"sheetData"):
            address="AC"+row.get("r")
            if address not in updates:
                continue
            style_source=("AB" if address=="AC1" else "J")+row.get("r")
            style=next(c.get("s") for c in row if c.get("r")==style_source)
            cell=ET.SubElement(row,NS+"c",r=address,s=style,t="inlineStr")
            ET.SubElement(ET.SubElement(cell,NS+"is"),NS+"t").text=authored[address].value
            if address!="AC1":
                row.set("ht","52")
                row.set("customHeight","1")
        patched={SHEET:ET.tostring(ws,encoding="UTF-8"),TABLE:ET.tostring(table,encoding="UTF-8")}
        for item in old.infolist():
            new.writestr(item,patched[item.filename] if item.filename in patched else old.read(item))
    with ZipFile(READY) as archive:
        assert archive.testzip() is None
    a,b=(load_workbook(x) for x in (ORIGINAL,READY))
    assert a.sheetnames==b.sheetnames
    for old,new in zip(a.worksheets,b.worksheets):
        for cells in old.iter_rows():
            for c in cells:
                assert (c.value,c._style)==(new[c.coordinate].value,new[c.coordinate]._style)
    sheet=b["被试完整信息"]
    assert sheet.tables["MectSubjects"].ref=="A1:AC749"
    assert sheet.tables["MectSubjects"].tableColumns[-1].name=="特殊事件"
    assert {c.coordinate:c.value for c in sheet["AC"] if c.value is not None}==updates
    print("Verified cells:",list(updates))


def publish(source, manifest, events, expected_visits):
    with manifest.open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    assert len(rows)==expected_visits and {r["病例目录"] for r in rows if r["区间外事件"]}==set(events)
    assert all(Path(r[m]).stat().st_size==int(r["每份EDF字节"]) for r in rows for m in ("filter_0","filter_1"))
    if source.read_bytes()==READY.read_bytes():
        print("Workbook already matches the verified copy.")
        return
    expected=(STAGE/"原表SHA256.txt").read_text(encoding="ascii")
    if hashlib.sha256(source.read_bytes()).hexdigest()!=expected:
        raise ValueError("The workbook was changed since the verified snapshot.")
    temporary=source.with_name(source.stem+"_特殊事件_待替换.tmp")
    with temporary.open("xb") as f:
        f.write(READY.read_bytes())
    temporary.replace(source)
    assert source.read_bytes()==READY.read_bytes()
    print("Updated original workbook. Snapshot retained.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("snapshot","merge","publish"))
    parser.add_argument("--workbook",type=Path)
    parser.add_argument("--event-notes",type=Path)
    parser.add_argument("--manifest",type=Path)
    parser.add_argument("--expected-visits",type=int)
    args=parser.parse_args()
    if args.action=="merge":
        merge()
    else:
        if not args.workbook or not args.event_notes:
            parser.error("请指定 --workbook 和 --event-notes")
        events=json.loads(args.event_notes.read_text(encoding="utf-8-sig"))
        if args.action=="snapshot":
            snapshot(args.workbook.resolve(),events)
        elif args.manifest and args.expected_visits:
            publish(args.workbook.resolve(),args.manifest.resolve(),events,args.expected_visits)
        else:
            parser.error("publish 还需 --manifest 和 --expected-visits")
