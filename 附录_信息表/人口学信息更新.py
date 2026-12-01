"""Extract and verify Info demographics locally, then preserve the worksheet package."""
import argparse
import csv
from datetime import date
import json
from pathlib import Path
import re
import struct
import unicodedata
from zipfile import ZipFile

from lxml import etree as ET
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter

STAGE=Path(__file__).resolve().parent/"Info人口学核对"
SNAPSHOT=STAGE/"更新前备份.xlsx"
RESULT=STAGE/"MECT被试完整信息表_核验完成.xlsx"
SHEET="xl/worksheets/sheet1.xml"
TABLE="xl/tables/table1.xml"
NOTES="xl/worksheets/sheet3.xml"
NS="{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
AGE=re.compile(r"(\d+)(?:Y(\d+)M(\d+)D)?")
PROVENANCE={
    "A10":"姓名、性别与年龄",
    "B10":"按病例目录核对与原目录编号一致的 .Info 身份登记字段。年龄取首次观测日登记的周岁。"
          "同一目录记录有矛盾或登记年龄异常时，相关字段留空待复核。",
}


def info_demographics(path, number):
    b=path.read_bytes()
    def text(offset):
        value=b[offset:offset+64].decode("utf-16le").split("\0",1)[0]
        return unicodedata.normalize("NFC",value.strip())
    if b[:4]!=b"AEIH" or b[13868:13872]!=b"IPTI" or text(13872)!=number:
        raise ValueError(f"Info identity block or patient number mismatch in {path}")
    year,month,_,day=struct.unpack_from("<4H",b,13464)
    age=AGE.fullmatch(text(14128))
    if not age or (age[2] and (int(age[2])>11 or int(age[3])>31)):
        raise ValueError(f"Unrecognized age field in {path}")
    return date(year,month,day),text(14000),text(14064),int(age[1]),path.name


def extract(root, source):
    STAGE.mkdir(exist_ok=False)
    SNAPSHOT.write_bytes(source.read_bytes())
    workbook=load_workbook(SNAPSHOT,read_only=True)
    sheet=workbook["被试完整信息"]
    header=next(sheet.values)
    assert header[2:4]==("性别","年龄（岁）") and header[11]=="第1次观测日期"
    matrix=[[header[2],"被试姓名",header[3]]]
    issues=[]
    nfiles=0
    for row in sheet.iter_rows(min_row=2,values_only=True):
        case,folder,old_sex,old_age=row[:4]
        first=row[11].date()
        records=[info_demographics(p,folder.split("-",1)[0]) for p in sorted((root/folder).glob("*.Info"))]
        nfiles+=len(records)
        assert records and first==min(r[0] for r in records)
        names={r[1] for r in records if r[1]}
        sexes={r[2] for r in records if r[2]}
        by_date={}
        for day,name,sex,age,filename in records:
            by_date.setdefault(day,set()).add(age)

        def issue(field,reason,values,files):
            issues.append(dict(病例编号=case,数字编号=folder.split("-",1)[0],字段=field,原因=reason,
                               登记值概况=values,相关Info=" | ".join(files)))

        name=next(iter(names)) if len(names)==1 else None
        sex=next(iter(sexes)) if len(sexes)==1 and sexes<=set("男女") else None
        if name is None:
            issue("被试姓名","同一目录登记姓名不一致",f"{len(names)} 种登记值",[r[4] for r in records])
        if sex is None:
            issue("性别","同一目录登记性别不一致"," / ".join(sorted(sexes)),[r[4] for r in records])
        if old_sex and old_sex!=sex:
            raise ValueError(f"Existing sex conflicts with .Info: {case}")
        assert old_age is None
        age=None
        # Distinguish an ordinary birthday from a contradictory cross-visit age.
        series=[(day,next(iter(values))) for day,values in sorted(by_date.items()) if len(values)==1]
        if (len(series)==len(by_date) and all(1<=a<=120 for _,a in series)
            and all(0<=b-a<=(day2-day1).days//365+1
                    for j,(day1,a) in enumerate(series) for day2,b in series[j+1:])):
            age=series[0][1]
        else:
            values_text=" | ".join(f"{day.isoformat()}："+"/".join(map(str,sorted(v))) for day,v in sorted(by_date.items()))
            issue("年龄（岁）","登记值超出核实范围" if any(not 1<=r[3]<=120 for r in records) else "登记周岁在同日或不同访次相互矛盾",
                  values_text,[r[4] for r in records])
        matrix.append([sex,name,age])
    workbook.close()
    assert len(matrix)==749 and nfiles==3889
    (STAGE/"提取结果.json").write_text(json.dumps(matrix,ensure_ascii=False),encoding="utf8")
    with (STAGE/"待复核字段.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(issues[0]))
        writer.writeheader()
        writer.writerows(issues)
    print("Info files:",nfiles,"Filled sex, name, age:",[sum(r[i] is not None for r in matrix[1:]) for i in range(3)])


def shift_address(a):
    m=re.fullmatch(r"([A-Z]+)(\d+)",a)
    index=column_index_from_string(m[1])
    return get_column_letter(index+(index>=4))+m[2]


def merge():
    expected=json.loads((STAGE/"提取结果.json").read_text(encoding="utf8"))
    authored=load_workbook(STAGE/"新增字段草稿.xlsx",read_only=True).worksheets[0]
    values=list(authored.iter_rows(min_row=1,max_row=749,min_col=1,max_col=3,values_only=True))
    assert list(map(list,values))==expected
    with ZipFile(SNAPSHOT) as old, ZipFile(RESULT,"w") as new:
        sheet=ET.fromstring(old.read(SHEET))
        table=ET.fromstring(old.read(TABLE))
        for node in (sheet.find(NS+"dimension"),table,table.find(NS+"autoFilter")):
            assert node.get("ref")=="A1:AC749"
            node.set("ref","A1:AD749")
        columns=table.find(NS+"tableColumns")
        new_id=str(max(int(c.get("id")) for c in columns)+1)
        columns.insert(3,ET.Element(NS+"tableColumn",id=new_id,name="被试姓名"))
        columns.set("count","30")
        cols=sheet.find(NS+"cols")
        for col in cols:
            for key in ("min","max"):
                n=int(col.get(key))
                if n>=4:
                    col.set(key,str(n+1))
        cols.insert(3,ET.Element(NS+"col",min="4",max="4",width="15",customWidth="1"))
        for view in sheet.find(NS+"sheetViews").iter():
            for attr in ("topLeftCell","activeCell","sqref"):
                if attr in view.attrib:
                    view.set(attr," ".join(":".join(shift_address(x) for x in a.split(":"))
                                          for a in view.get(attr).split()))
        for row in sheet.find(NS+"sheetData"):
            n=int(row.get("r"))
            for cell in row:
                cell.set("r",shift_address(cell.get("r")))
            cells={c.get("r"):c for c in row}
            if row.get("spans")=="1:29":
                row.set("spans","1:30")
            for column,value in zip("CDE",values[n-1],strict=True):
                address=column+str(n)
                if value is None:
                    continue
                if address in cells:
                    cell=cells[address]
                    for child in list(cell):
                        cell.remove(child)
                else:
                    style=cells.get("C"+str(n))
                    if style is None:
                        style=cells["B"+str(n)]
                    cell=ET.SubElement(row,NS+"c",r=address,s=style.get("s","0"))
                if isinstance(value,str):
                    cell.set("t","inlineStr")
                    ET.SubElement(ET.SubElement(cell,NS+"is"),NS+"t").text=value
                else:
                    cell.set("t","n")
                    ET.SubElement(cell,NS+"v").text=str(value)
            row[:]=sorted(row,key=lambda c:column_index_from_string(re.match("[A-Z]+",c.get("r"))[0]))
        notes=ET.fromstring(old.read(NOTES))
        notes_row=notes.find(f".//{NS}row[@r='10']")
        for addr,value in PROVENANCE.items():
            cell=notes_row.find(f"{NS}c[@r='{addr}']")
            for child in list(cell):
                cell.remove(child)
            cell.set("t","inlineStr")
            ET.SubElement(ET.SubElement(cell,NS+"is"),NS+"t").text=value
        notes_row.set("ht","45")
        notes_row.set("customHeight","1")
        changes={part:ET.tostring(xml,encoding="UTF-8")
                 for part,xml in ((SHEET,sheet),(TABLE,table),(NOTES,notes))}
        for item in old.infolist():
            new.writestr(item,changes[item.filename] if item.filename in changes else old.read(item))
    old,new=(load_workbook(p) for p in (SNAPSHOT,RESULT))
    assert old.sheetnames==new.sheetnames
    sh=new.worksheets[0]
    assert sh.max_row==749 and sh.max_column==30 and sh.tables["MectSubjects"].ref=="A1:AD749"
    assert list(sh.tables["MectSubjects"].column_names)==[c.value for c in sh[1]]
    assert list(sh.iter_rows(min_row=1,max_row=749,min_col=3,max_col=5,values_only=True))==values
    for n,a in enumerate(old.worksheets):
        b=new.worksheets[n]
        for row in a.iter_rows():
            for cell in row:
                if not n and cell.column in (3,4):
                    continue
                other=b[shift_address(cell.coordinate) if not n else cell.coordinate]
                expected_value=PROVENANCE.get(cell.coordinate,cell.value) if a.title=="统计口径" else cell.value
                assert (other.value,other._style)==(expected_value,cell._style)
    with ZipFile(RESULT) as check:
        assert check.testzip() is None
    print("Verified 748 rows, table, all other original cells and the preserved special-event column.")


def publish(source):
    if source.read_bytes()!=SNAPSHOT.read_bytes():
        raise ValueError("The original workbook changed after the snapshot.")
    expected=RESULT.read_bytes()
    tmp=source.with_name(source.stem+"_Info更新_待替换.tmp")
    if tmp.exists():
        if tmp.read_bytes()!=expected:
            raise ValueError("An unrelated temporary file already exists.")
    else:
        with tmp.open("xb") as f:
            f.write(expected)
    tmp.replace(source)
    assert source.read_bytes()==expected
    print("Published the verified workbook.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("extract","merge","publish"))
    parser.add_argument("--root",type=Path)
    parser.add_argument("--workbook",type=Path)
    args=parser.parse_args()
    if args.action=="merge":
        merge()
    elif args.action=="extract" and args.root and args.workbook:
        extract(args.root.resolve(),args.workbook.resolve())
    elif args.action=="publish" and args.workbook:
        publish(args.workbook.resolve())
    else:
        parser.error("请指定 --workbook；extract 还需 --root")
