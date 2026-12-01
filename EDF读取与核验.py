"""Read-only EDF+ audit helpers."""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path
import re
import csv
import numpy as np

EEG = re.compile(r"EEG\s+\w+-(AV|AAV|A1|A2)", re.IGNORECASE)

ANNOTATION = "EDF Annotations"

FIELDS = (16, 80, 8, 8, 8, 8, 8, 80, 8, 32)

@dataclass
class Edf:
    path: Path
    tag: str
    start: datetime
    header: int
    count: int
    seconds_per_record: Fraction
    fields: tuple
    offsets: np.ndarray
    samples: np.memmap
    annotation_indices: tuple
    signal_names: dict
    eeg_names: tuple
    first_onset: Fraction
    regular_clock: bool

    @property
    def duration(self):
        return self.count * self.seconds_per_record

    def sample_rate(self, channel):
        return int(self.fields[8][channel]) / self.seconds_per_record

    def physical_signal(self, label):
        index = self.signal_names[label]
        unit = self.fields[2][index].lower().replace("µ", "u").replace("μ", "u")
        multiplier = {"uv": 1, "mv": 1000, "v": 1000000}.get(unit)
        if multiplier is None:
            raise ValueError(f"Unsupported EEG physical unit: {unit!r}")
        pmin, pmax, dmin, dmax = (float(self.fields[i][index]) for i in (3, 4, 5, 6))
        scale = (pmax - pmin) * multiplier / (dmax - dmin)
        values = self.samples[:, self.offsets[index]:self.offsets[index+1]].ravel().astype(float)
        return (values - dmin) * scale + pmin * multiplier

    @classmethod
    def read(cls, path):
        with path.open("rb") as file:
            fixed = file.read(256)
            version = fixed[:8].strip()
            if version != b"0":
                raise ValueError("EDF+ comparison expected 16-bit EDF format version 0")
            start = datetime.strptime(fixed[168:184].decode("ascii"), "%d.%m.%y%H.%M.%S")
            header, count = int(fixed[184:192]), int(fixed[236:244])
            seconds_per_record = Fraction(fixed[244:252].decode("ascii").strip())
            signals = int(fixed[252:256])
            tag = fixed[192:236].decode("ascii").strip()
            if not (header == 256*(signals+1) and count > 0 and seconds_per_record > 0):
                raise ValueError("EDF header or record count is invalid")
            variable = file.read(header-256)
        fields, position = [], 0
        for width in FIELDS:
            fields.append(tuple(
                variable[position+i*width:position+(i+1)*width].decode("latin-1").strip()
                for i in range(signals)
            ))
            position += signals*width
        offsets = np.r_[0, np.cumsum([int(value) for value in fields[8]])]
        if path.stat().st_size != header + 2*count*int(offsets[-1]):
            raise ValueError("EDF byte length differs from header and record sizes")
        samples = np.memmap(path, mode="r", dtype="<i2", offset=header, shape=(count, int(offsets[-1])))
        labels = fields[0]
        annotations = tuple(i for i, label in enumerate(labels) if label == ANNOTATION)
        signal_names = {label: i for i, label in enumerate(labels) if i not in annotations}
        if len(signal_names) != signals - len(annotations):
            raise ValueError("Repeated non-annotation channel label")
        eeg_names = tuple(label for label in signal_names if EEG.fullmatch(label))
        if not eeg_names:
            raise ValueError("No EEG labels with a supported reference suffix")
        first_onset, regular = Fraction(0), True
        if annotations:
            index = annotations[0]
            onsets = [
                Fraction(row.tobytes().split(b"\x14", 1)[0].decode("ascii"))
                for row in samples[:, offsets[index]:offsets[index+1]]
            ]
            first_onset = onsets[0]
            regular = all(t == first_onset + i*seconds_per_record for i,t in enumerate(onsets))
        return cls(path, tag, start, header, count, seconds_per_record, tuple(fields),
                   offsets, samples, annotations, signal_names, eeg_names, first_onset, regular)

def score(a, b):
    if a.size < 2:
        return (np.nan, np.nan)
    difference = b - a
    ac, bc = a-a.mean(), b-b.mean()
    denom = np.sqrt(np.sum(ac*ac)*np.sum(bc*bc))
    r = np.clip(np.sum(ac*bc)/denom, -1, 1) if denom else np.nan
    return (r, np.sqrt(np.mean(difference*difference)))

def write_table(path, rows):
    if not rows:
        return
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({
                key: (round(float(value), 8) if np.isfinite(value) else "") if isinstance(value, (float, np.floating)) else value
                for key, value in row.items()
            })
