"""Device-specific encoder addressing and verified recovery.

Readback order is 1..15, 18/17/16, 21/20/19, 24/23/22.
The firmware writes by physical *position*, retaining the supplied label.
Keep the old profile's logical slot ids and normalize only the label byte.
"""
from __future__ import annotations
import sys
import usbwatch_bindings as b
import usbwatch_ch57x as ch

ORDER=tuple(range(1,16))+(18,17,16,21,20,19,24,23,22)
ADDRESS={slot:pos for pos,slot in enumerate(ORDER,1)}

class Snapshot(dict):
    def __init__(self):
        super().__init__()
        self.raw={}

def relabel(record,slot):
    return record[:2]+bytes([slot])+record[3:]

def snapshot(io,trace,args):
    layout=ch.layout_exchange(io,trace,1,args.timeout)
    if layout is None or layout.raw!=b.LAYOUT:
        raise ValueError("Unexpected keypad layout; refusing programming.")
    result=Snapshot()
    for layer in (1,2,3):
        reports,_,ended=ch.read_layer(io,trace,layer,args.timeout,args.idle)
        if not ended or len(reports)!=24:
            raise ValueError(f"Incomplete readback for layer {layer}; expected 24 sequential records.")
        for pos,(slot,record) in enumerate(zip(ORDER,reports),1):
            allowed={slot}
            if slot in ch.PHYSICAL_SLOTS:allowed.add(pos)
            if (len(record)!=65 or record[:2]!=b"\x03\xfa"
                or record[3]!=layer or record[2] not in allowed):
                raise ValueError(f"Unexpected readback order/label at layer {layer}, position {pos}; no further writes.")
            key=layer,slot
            result.raw[key]=record
            result[key]=relabel(record,slot)
    return result

def restoration(original,intended,current):
    # Accept only original or intended payloads. The single exact known
    # 0.1.1 interruption is the layer-2 write to slot 16 (Z), which reached
    # physical position 16, hence logical 18. Check both records and the
    # preceding writes before making this narrow exception.
    wrong=(2,18);source=(2,16)
    legal_current=dict(current)
    if current[wrong] not in (original[wrong],intended[wrong]):
        allowed=(current.raw[wrong]==intended[source]
                 and current[source]==original[source]
                 and all(current[(2,s)]==intended[(2,s)] for s in range(1,13))
                 and all(current[k]==original[k] for k in b.ALL
                         if k[0]!=2 or k[1] not in set(range(1,13))|{18}))
        if not allowed:
            raise ValueError("Unexpected encoder state; cannot safely resume.")
        # Only for the old backup's observed legacy fault, no other mismatch.
        if (b.simple_code(original[wrong]),b.simple_code(original[source]),
            b.simple_code(intended[source]))!=(ch.key_code("1"),ch.key_code("3"),ch.key_code("Z")):
            raise ValueError("Unexpected legacy encoder transaction.")
        legal_current[wrong]=original[wrong]
        print("Recognized interrupted 0.1.1 upper-encoder write; recovering using physical addresses.",flush=True)
    return b.restoration(original,intended,legal_current)

def program(io,trace,args,initial,changes):
    expected=dict(initial)
    raw=dict(initial.raw)
    for key,target in sorted(changes.items(),key=lambda item:(item[0][0],ADDRESS[item[0][1]])):
        layer,slot=key
        if expected[key]==target:continue
        addr=ADDRESS[slot]
        code=b.simple_code(target)
        print(f"Programming layer {layer}, logical slot {slot} (write address {addr}); verifying 72 records.",file=sys.stderr)
        try:
            io.program_key(layer,addr,code,args.timeout,trace)
            expected[key]=target
            raw[key]=relabel(target,addr)
            actual=snapshot(io,trace,args)
            if actual!=expected or actual.raw!=raw:
                differences=[f"{l}:{s}" for l,s in sorted(b.ALL)
                             if actual[(l,s)]!=expected[(l,s)] or actual.raw[(l,s)]!=raw[(l,s)]]
                raise ValueError("Readback differs from expected at "+", ".join(differences))
        except BaseException:
            print("Stopped during programming or verification; keep the original backup.",file=sys.stderr)
            raise
        print(f"Verified layer {layer}, logical slot {slot}; other records unchanged.",file=sys.stderr)
