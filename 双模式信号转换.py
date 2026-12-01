"""DAT/AMP/PAT/Info/EVT to continuous EDF+. Standard causal IIR filters at 1024 Hz."""
import csv
from pathlib import Path
import numpy as np
from scipy import signal
from DAT与配套文件解析 import (FS,EEG_LABEL,AUX,read_amp,select_pat_labels,referenced_eeg,info_metadata,field,frame_time)

def sections(mode,kind):
    high,low={'EEG':(.53,35 if mode else 511),'ECG':(.053,15),'EMG':(1,60)}[kind]
    filters=[]
    if mode or kind!='EEG':
        filters.append(signal.butter(2 if kind=='EMG' else 1,high,'highpass',fs=FS,output='sos'))
    filters.append(signal.butter(2,low,'lowpass',fs=FS,output='sos'))
    if mode:
        filters.append(signal.butter(4,[48,52],'bandstop',fs=FS,output='sos'))
    return np.vstack(filters)

def dat_frames(paths):
    frames=[]
    for path in paths:
        if not path.stat().st_size or path.stat().st_size%120:raise ValueError(f'Invalid DAT size {path}')
        data=np.memmap(path,mode='r',dtype='<u2').reshape(-1,60)
        if any(not np.all(data[:,i]==v) for i,v in [(0,0x4d48),(1,0x434f),(18,120),(19,0)]):raise ValueError('Invalid DAT frame markers')
        frames.append(data)
    if any(frame_time(a[-1])>frame_time(b[0]) for a,b in zip(frames,frames[1:])):raise ValueError('Info segment order overlaps')
    return frames

def onset_text(seconds):
    text=f'{seconds:+.6f}'
    return text.rstrip('0').rstrip('.')


def annotations(info,frames,records,allowed_unmapped,start):
    fraction=start.microsecond/1_000_000
    events=[]
    skipped=[]
    evt=info.with_suffix('.evt')
    if evt.is_file():
        data=evt.read_bytes()
        if len(data)%244:raise ValueError('Unknown EVT size')
        for pos in range(0,len(data),244):
            row=data[pos:pos+244]
            if row[:4]!=b'EVTM':raise ValueError('Unknown EVT type')
            name=row[16:80].decode('utf-16le').split('\0')[0]
            at=np.frombuffer(row[80:96],'<u2'); hits=[]; offset=0
            for part in frames:
                hits.extend(offset+np.flatnonzero(np.all(part[:,10:18]==at,axis=1)));offset+=len(part)
            if not hits and name in ('File Create','File Change'):continue
            if not hits and name in allowed_unmapped:
                timestamp=frame_time([0]*10+at.tolist())
                first,last=frame_time(frames[0][0]),frame_time(frames[-1][-1])
                if not timestamp<first and not timestamp>last:
                    raise ValueError(f'Event {name} is inside DAT times but cannot be mapped')
                skipped.append(dict(label=name,time=timestamp.isoformat(),first=first.isoformat(),last=last.isoformat()))
                continue
            if len(hits)!=1:raise ValueError(f'Cannot locate event {name}')
            if hits[0] < records * FS:
                events.append((onset_text(fraction+hits[0]/FS),name))
    events.extend([(onset_text(fraction),'Recording starts'),(onset_text(fraction+records),'Recording ends')])
    if len(events)>records*10:raise ValueError('Too many EDF+ events')
    notes=[]
    for sec in range(records):
        blocks=[]
        for index in range(10):
            block=f'{onset_text(sec+fraction)}\x14\x14\0'.encode() if index==0 else b''
            n=10*sec+index
            if n<len(events):
                onset,name=events[n];block+=f'{onset}\x14{name}\x14\0'.encode('utf8')
            if len(block)>120:raise ValueError('EDF annotation overflow')
            blocks.append(block.ljust(120,b'\0'))
        notes.append(b''.join(blocks))
    return notes, skipped

def header(start,labels,records,mode):
    size=len(labels); n=size+10
    fixed=[(0,8),('X X X X',80),('Startdate '+start.strftime('%d-%b-%Y').upper()+' X X Independent',80),
           (start.strftime('%d.%m.%y'),8),(start.strftime('%H.%M.%S'),8),(256*(n+1),8),('EDF+C',44),(records,8),(1,8),(n,4)]
    pre=[]
    for l in labels:
        if l in AUX:
            base='HP:0.053 Hz LP:15 Hz' if l=='EEG ECG' else 'HP:1 Hz LP:60 Hz'
        else:base='HP:0.53 Hz LP:35 Hz' if mode else 'LP:511 Hz'
        pre.append(base+(' N:50' if mode else ' N:OFF'))
    columns=[(list(labels)+['EDF Annotations']*10,16),(['']*n,80),(['uV']*size+['']*10,8),
             ([-15000]*size+[-1]*10,8),([15000]*size+[1]*10,8),([-32767]*size+[-32768]*10,8),
             ([32767]*n,8),(pre+['']*10,80),([FS]*size+[60]*10,8),(['']*n,32)]
    return b''.join(field(v,w) for v,w in fixed)+b''.join(field(v,w) for col,w in columns for v in col)

def convert_both(info, dat, destinations, *, repeated=False, allowed_unmapped=()):
    start,paths=info_metadata(info,allow_repeated=repeated)
    if dat not in paths:
        raise ValueError(f'Selected DAT is not referenced by {info}')
    frames=dat_frames((dat,))
    if dat != paths[0]:
        start=frame_time(frames[0][0])
    samples=len(frames[0])
    records,discarded=divmod(samples,FS)
    if not records:
        raise ValueError(f'No complete one-second record in {info}')
    raw=frames[0][:records*FS,20:].astype(float)
    raw-=32768
    labels=select_pat_labels(info.with_suffix('.pat'));slots,refs=read_amp(info.with_suffix('.amp'))
    eeg=[l for l in labels if EEG_LABEL.fullmatch(l)]
    active={slots[EEG_LABEL.fullmatch(l)[1]] for l in eeg}
    refs=dict(refs,AV=tuple(i for i in refs['AV'] if i in active))
    x=referenced_eeg(eeg,raw,slots,refs)
    x-=x[0].copy()
    aux={label: raw[:,slots[name]]-raw[0,slots[name]] for label,name in AUX.items() if label in labels}
    del raw
    notes, skipped=annotations(info,frames,records,allowed_unmapped,start)
    result={}
    for mode,destination in destinations.items():
        if mode not in (0,1):
            raise ValueError('mode must be 0 or 1')
        waves=dict(zip(eeg,signal.sosfilt(sections(mode,'EEG'),x,axis=0).T))
        for label,values in aux.items():
            waves[label]=signal.sosfilt(sections(mode,label.split()[-1]),values)
        uv=np.column_stack([waves[label] for label in labels])
        clipped=int(np.count_nonzero(np.abs(uv)>10000))
        np.clip(uv,-10000,10000,out=uv)
        uv*=32767
        uv/=15000
        code=uv.astype('<i2')
        destination.parent.mkdir(parents=True,exist_ok=True)
        file_header=header(start,labels,records,mode)
        with destination.open('xb') as f:
            f.write(file_header)
            for record,note in zip(code.reshape(records,FS,len(labels)),notes,strict=True):
                f.write(record.T.tobytes())
                f.write(note)
        result[mode]=dict(clipped=clipped, expected_bytes=len(file_header)+records*(len(labels)*FS*2+1200))
    return start,samples,discarded,labels,skipped,result
