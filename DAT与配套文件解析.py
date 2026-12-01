import struct,re
from datetime import datetime
from pathlib import Path
import numpy as np
FS=1024
EEG_LABEL=re.compile(r"EEG (\w+)-(AV|AAV|A1|A2)")
AUX={"EEG ECG":"X1","EEG EMG":"X2"}

def select_pat_labels(path):
    data = path.read_bytes()
    if len(data) != 13992:
        raise ValueError(f"Unexpected PAT size: {path}")
    labels = []
    for start in range(340, len(data)-339, 340):
        name = data[start+52:start+116].decode("utf-16le", errors="replace").split("\0", 1)[0]
        label = f"EEG {name}"
        if not (EEG_LABEL.fullmatch(label) or label in AUX):
            continue
        enabled = data[start+130]
        if enabled not in (0, 1):
            raise ValueError(f"Unsupported PAT channel flag for {label}: {path}")
        if enabled:
            labels.append(label)
    if not labels or len(set(labels)) != len(labels):
        raise ValueError(f"Empty or duplicate PAT montage: {path}")
    return tuple(labels)

def read_amp(path):
    data = path.read_bytes()
    slots, refs = {}, {}
    for marker in re.finditer(rb"EIF[RV]", data):
        pos = marker.start()
        name = data[pos+8:pos+72].decode("utf-16le").split("\0", 1)[0]
        if marker.group() == b"EIFR":
            index = struct.unpack_from("<i", data, pos+4)[0]
            if 0 <= index < 40:
                slots[name] = index
        elif name in ("AV", "AAV"):
            n = struct.unpack_from("<I", data, pos+72)[0]
            refs[name] = struct.unpack_from(f"<{n}I", data, pos+76)
    if len(refs.get("AV", ())) != 16 or refs.get("AAV") != (slots.get("A1"), slots.get("A2")):
        raise ValueError(f"Unexpected AMP references: {path}")
    if any(slot >= 40 for indices in refs.values() for slot in indices):
        raise ValueError(f"AMP refers to a slot outside the DAT frame: {path}")
    return slots, refs

def frame_time(frame):
    y, m, _, d, hh, mm, ss, ms = map(int, frame[10:18])
    return datetime(y, m, d, hh, mm, ss, 1000*ms)

def referenced_eeg(labels, raw, slots, refs):
    reference = {"AV": raw[:, refs["AV"]].mean(axis=1), "AAV": raw[:, refs["AAV"]].mean(axis=1),
                 "A1": raw[:, slots["A1"]], "A2": raw[:, slots["A2"]]}
    values = []
    for label in labels:
        electrode, base = EEG_LABEL.fullmatch(label).groups()
        values.append(raw[:, slots[electrode]]-reference[base])
    return np.column_stack(values)

def field(value, width):
    value = str(value).encode("ascii")
    if len(value) > width:
        raise ValueError(f"EDF field exceeds {width} bytes: {value!r}")
    return value.ljust(width)
def info_metadata(info, *, allow_repeated=False):
    data = info.read_bytes()
    if data[:4] != b'AEIH' or data[26544:26548] != b'FILL':
        raise ValueError(f'Unsupported Info layout: {info.name}')
    year, month, _, day, hh, mm, ss, _ = struct.unpack_from('<8H',data,13464)
    start = datetime(year,month,day,hh,mm,ss)
    count = struct.unpack_from('<H',data,26548)[0]
    paths = []
    for i in range(count):
        pos = 26550 + 256*i
        name = data[pos:pos+256].decode('utf-16le',errors='replace').split('\0')[0]
        path = info.parent/name
        if not name or Path(name).name != name or path.suffix.lower() != '.dat' or not path.is_file():
            raise ValueError(f'Invalid DAT list in {info.name}: {name!r}')
        paths.append(path)
    if not paths or (len(set(paths)) != count and not allow_repeated):
        raise ValueError('Empty or repeated DAT segments')
    return start, tuple(dict.fromkeys(paths))
