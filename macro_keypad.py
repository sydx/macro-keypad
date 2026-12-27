#!/usr/bin/env python3
"""Macro Keypad: a separate DSL-driven controller built on USBWatch."""
from __future__ import annotations

import argparse
import contextlib
import csv
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parent/"vendor"))
import usbwatch as usb
import usbwatch_profiles as profiles
import usbwatch_bindings as bindings
import usbwatch_ch57x as ch
import keypad_bindings as kb
import keypad_actions as actions
import keypad_winusb as winusb

VERSION="0.1.3"

def interface_arg(value):
    try:
        n=int(value,0) if value.lower().startswith("0x") else int(value)
        if 0<=n<=255:return n
    except ValueError:pass
    raise argparse.ArgumentTypeError("Interface must be 0..255 or hex 0xNN.")

def profile_for(config,filename,override):
    ref=override or config.get("profile")
    if not ref:raise ValueError("Specify --profile or config.profile")
    path=Path(ref)
    if not path.is_absolute() and not override:
        candidate=Path(filename).resolve().parent/path
        path=candidate
    return profiles.read_profile(str(path))

def verified_map(profile):
    required={(l,c) for l in (1,2,3) for c in actions.CONTROLS}
    # Deliberately reject other report profiles for execution from this dedicated app.
    if len(profile["streams"])!=1:raise ValueError("Execution requires the exported keypad keyboard profile")
    s=profile["streams"][0]
    if (s["endpoint"],s["direction"],s["transfer"],s["event"],s["length"],s.get("prefix"))!=(130,"IN","INTERRUPT","COMPLETE",9,"01"):
        raise ValueError("Unexpected keypad report stream")
    if len(s["fields"])!=1:raise ValueError("Expected a single keyboard array field")
    f=s["fields"][0]
    if not (f["kind"]=="set" and f["offset"]==3 and f.get("count")==6 and f.get("width",1)==1 and "mask" not in f and not f.get("signed",False)):
        raise ValueError("Unexpected keypad report array")
    result={}
    for value,label in f["map"].items():
        pair=(label.get("layer"),label["control"])
        if pair not in required or pair in result:raise ValueError("Profile has ambiguous or duplicate logical actions; export a unique device map first")
        code=int(value)
        if code not in ch.KEY_CODES or code in f.get("ignore",[]) or code in f.get("invalid",[]):raise ValueError("Unsupported or ignored keypad signature")
        result[pair]=code
    if set(result)!=required or len(set(result.values()))!=54:
        raise ValueError("Execution requires 54 distinct signatures, one per physical action and layer")
    return result

class SilentTrace:
    def emit(self,*a,**kw):pass

def verify_hardware_profile(api,vendor,profile):
    logical=verified_map(profile)
    names=profiles.read_profile("ch57x-12x2")["programming"]["controls"]
    with ch.NativeVendorIO(api,vendor["path"]) as io:
        actual=kb.snapshot(io,SilentTrace(),SimpleNamespace(timeout=3.0,idle=0.4))
    for (layer,control),code in logical.items():
        if bindings.simple_code(actual[layer,names[control]])!=code:
            raise ValueError(f"Profile does not match hardware: {layer}:{control}. Run setup to check the current configuration.")
    print("Verified 54 signatures against actual stored configuration.",file=sys.stderr)

def find_setup_vendor(api):
    infos=winusb.hid_inventory(api)
    vendors=[x for x in infos if ch.is_vendor_collection(x)
             and winusb.interface_number(x["path"])==0]
    if len(vendors)!=1:
        raise ValueError("Setup requires exactly one verified 1189:8840 MI_00 vendor collection; disconnect other identical keypads.")
    vendor=vendors[0]
    parent=winusb.physical_parent(vendor["path"])
    if any(winusb.physical_parent(x["path"])!=parent for x in infos):
        raise ValueError("Multiple physical keypads detected. Disconnect the others.")
    return vendor

def backup_path(args):
    return Path(args.backup).absolute() if args.backup else Path(args.config).absolute().parent/"keypad-original-bindings.json"

def setup_paths(args,config):
    ref=config.get("profile")
    if not ref or Path(ref).suffix.lower()!=".json":
        raise ValueError("config.profile must name a generated .json file for setup.")
    output=Path(args.config).absolute().parent/Path(ref)
    backup=backup_path(args)
    if len({p.resolve() for p in (output,backup,Path(args.config))})!=3:
        raise ValueError("Config, generated profile and backup must be different files.")
    for path in (output,backup):
        if not path.parent.is_dir():raise ValueError(f"Directory does not exist: {path.parent}")
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Expected a regular file or a new filename: {path}")
    return output,backup

def make_profile(records):
    result=profiles.read_profile("ch57x-12x2")
    result["id"]="macro-keypad-unique"
    result["description"]="Verified stored signatures for the 1189:8840 macro keypad."
    mapping={}
    for layer in (1,2,3):
        for control,slot in result["programming"]["controls"].items():
            code=bindings.simple_code(records[layer,slot])
            if str(code) in mapping:raise ValueError("Stored bindings are not unique.")
            mapping[str(code)]={"control":control,"layer":layer}
    result["streams"][0]["fields"][0]["map"]=mapping
    verified_map(profiles.validate(result))
    return result

def check_profile_path(path,expected):
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Not a regular profile file: {path}")
        existing=profiles.read_profile(str(path))
        if verified_map(existing)!=verified_map(expected) or existing["streams"]!=expected["streams"]:
            raise ValueError(f"Existing profile differs: {path}. Keep it separately and choose a new profile filename in config.")
        return True
    return False

def show_plan(current,changes):
    names={slot:name for name,slot in profiles.read_profile("ch57x-12x2")["programming"]["controls"].items()}
    count=0
    for k,target in sorted(changes.items()):
        if target!=current[k]:
            old=ch.key_name(bindings.simple_code(current[k]))
            new=ch.key_name(bindings.simple_code(target))
            print(f"Layer {k[0]} {names[k[1]]}: {old} -> {new}")
            count+=1
    print(f"{count} changed, {len(changes)-count} unchanged physical bindings.")
    return count

def setup(args):
    config,_=actions.load_config(args.config)
    output,backup=setup_paths(args,config)
    api=winusb.WindowsHID()
    vendor=find_setup_vendor(api)
    ident=ch.collection_id(vendor["path"])
    args.new_file=usb.new_file
    args.backup=str(backup)
    trace=SilentTrace()
    print(f"Selected Macro Keypad {ident} (1189:8840 MI_00).",flush=True)
    print("Close other keypad configuration applications; do not press buttons or unplug during setup.",flush=True)
    with ch.NativeVendorIO(api,vendor["path"],allow_programming=args.apply) as io:
        current=kb.snapshot(io,trace,args)
        saved=backup.exists()
        if saved:
            original,changes=bindings.read_backup(backup,ident)
            required={(l,s) for l in (1,2,3) for s in ch.PHYSICAL_SLOTS}
            if set(changes)!=required:
                raise ValueError("Existing backup is not a complete Macro Keypad setup transaction.")
            kb.restoration(original,changes,current)
            print("Existing original backup matches device; reusing its intended configuration.")
        else:
            changes=bindings.changes_for(current,bindings.unique_bindings(current,ch.PHYSICAL_SLOTS))
        projected=dict(current)
        projected.update(changes)
        expected=make_profile(projected)
        check_profile_path(output,expected)
        print("Read 72 records. Planned map: 54 unique signatures across 3 layers.")
        count=show_plan(current,changes)
        print(f"Backup:  {backup}")
        print(f"Profile: {output}")
        if not args.apply:
            print("Preview only. No configuration writes, no files created, no driver changes. Use setup --apply to commit.")
            return 0
        if count:
            if not saved:bindings.write_backup(args,ident,current,changes)
            kb.program(io,trace,args,current,changes)
            actual=kb.snapshot(io,trace,args)
            if actual!=projected:raise ValueError("Final configuration differs from plan; keep backup and do not run.")
        else:
            actual=current
        result=make_profile(actual)
        if not check_profile_path(output,result):
            with usb.new_file(str(output),False) as f:
                json.dump(result,f,indent=2);f.write("\n");f.flush();os.fsync(f.fileno())
            print(f"Generated {output}")
        else:print("Existing generated profile matches verified configuration.")
    print("Setup complete: all 54 signatures verified. Windows driver binding unchanged.")
    return 0

def restore(args):
    backup=backup_path(args)
    if not backup.is_file() or backup.is_symlink():
        raise ValueError(f"No regular original backup file at {backup}; nothing to restore from.")
    api=winusb.WindowsHID()
    vendor=find_setup_vendor(api)
    ident=ch.collection_id(vendor["path"])
    original,intended=bindings.read_backup(backup,ident)
    if set(intended)!={(l,s) for l in (1,2,3) for s in ch.PHYSICAL_SLOTS}:
        raise ValueError("Backup is not a complete Macro Keypad setup transaction.")
    trace=SilentTrace()
    print(f"Selected Macro Keypad {ident}. Close other keypad applications; do not press buttons or unplug.",flush=True)
    with ch.NativeVendorIO(api,vendor["path"],allow_programming=args.apply) as io:
        current=kb.snapshot(io,trace,args)
        changes=kb.restoration(original,intended,current)
        count=show_plan(current,changes)
        if not args.apply:
            print("Preview only. Use restore --apply to restore the original bindings.")
            return 0
        if count:
            kb.program(io,trace,args,current,changes)
        if kb.snapshot(io,trace,args)!=original:
            raise ValueError("Final restoration verification failed; keep the backup.")
    print("Original 72 logical binding payloads verified. Encoder header labels may differ after writes. Backup and generated profile retained.")
    print("Driver binding unchanged. Run setup again before using the controller if the original bindings differ.")
    return 0

def packet_from_winusb(payload,number):
    # Synthetic completed transfer representation, timestamped at host read.
    return usb.Packet(time.time_ns(),0,0,winusb.ENDPOINT,"IN","COMPLETE","INTERRUPT",0,0,True,len(payload),len(payload),payload,b"",None,False)

class Executor:
    def __init__(self,backend,stop):
        self.backend=backend;self.stop=stop;self.queue=queue.Queue(maxsize=64)
        self.error=None;self.thread=threading.Thread(target=self.worker,daemon=True)
        self.brightness_retry={}
    def __enter__(self):self.thread.start();return self
    def __exit__(self,*exc):
        self.stop.set();self.thread.join(timeout=10)
        if self.thread.is_alive():print("An action is still finishing; pending actions discarded.",file=sys.stderr)
    def submit(self,items):
        if not items or self.stop.is_set():return
        try:self.queue.put_nowait(items)
        except queue.Full:
            self.error=RuntimeError("Action queue full; stopping instead of executing a backlog.");self.stop.set()
    def worker(self):
        while not self.stop.is_set():
            try:items=self.queue.get(timeout=.1)
            except queue.Empty:continue
            try:
                for item in items:
                    if self.stop.is_set():break
                    brightness=item["type"]=="brightness"
                    target=item.get("display","internal") if brightness else None
                    if brightness and time.monotonic()<self.brightness_retry.get(target,0):
                        # Do not keep launching failing/slow monitor requests;
                        # dropping this sequence is explicit and bounded.
                        break
                    try:self.backend.execute(item)
                    except (OSError,ValueError,subprocess.SubprocessError) as exc:
                        if brightness:
                            self.brightness_retry[target]=time.monotonic()+10
                        notice={"kind":"action-error","action":item,"error":str(exc),
                                "continuing":True}
                        if brightness:notice["retry_after_seconds"]=10
                        print(json.dumps(notice,ensure_ascii=False),file=sys.stderr,flush=True)
                        # Abort only the current multi-action sequence. Other
                        # controls and subsequent events remain available.
                        break
            except Exception as exc:
                # Invariant/programming failures are still fatal.
                self.error=exc;self.stop.set()

def print_event(row,seq,execute,writer=None):
    data=dict(row,actions=seq,mode="execute" if execute else "preview")
    print(json.dumps(data,ensure_ascii=False),flush=True)
    if writer:writer(data)

def feed_event(decoder,packet,mapping,executor,writer=None):
    for row in decoder.feed(packet):
        layer=row["layer"];control=row["control"];event=row["event"]
        # Do not run ambiguous triggers (even if a default action is defined).
        seq=actions.resolve(mapping,layer,control,event) if layer in (1,2,3) and control in actions.CONTROLS else []
        print_event(row,seq,executor is not None,writer)
        if executor:executor.submit(seq)

def open_log(stack,path):
    if not path:return None
    f=stack.enter_context(usb.new_file(path,False))
    def write(row):
        f.write(json.dumps(row,ensure_ascii=False)+"\n");f.flush()
    return write

def validate(args):
    data,mapping=actions.load_config(args.config)
    if args.profile or data.get("profile"):
        try:profile=profile_for(data,args.config,args.profile)
        except FileNotFoundError:
            if args.profile:raise
            print("Profile not generated yet; run setup.")
        else:
            try:verified_map(profile);print("Profile: all 54 signatures unique")
            except ValueError as ex:print(f"Profile: preview only ({ex})")
    print(f"Valid DSL: {len(mapping)} control/event rules.")
    return 0

def inspect(args):
    api=winusb.WindowsHID()
    for i in winusb.hid_inventory(api):
        print(json.dumps({"kind":"hid","interface":winusb.interface_number(i.get("path","")),**i},ensure_ascii=False))
    for instance,path,num in winusb.registry_candidates(api):
        print(json.dumps({"kind":"winusb","interface":num,"instance":instance,"path":path},ensure_ascii=False))
    return 0

def run(args):
    data,mapping=actions.load_config(args.config);profile=profile_for(data,args.config,args.profile)
    decoder=profiles.Decoder(profile);stop=threading.Event()
    api=winusb.WindowsHID()
    instance,path,number=winusb.select(api,args.interface)
    # Even a dry-run here uses exclusive WinUSB input, not HID interception.
    vendor=winusb.isolation_guard(api,path)
    verify_hardware_profile(api,vendor,profile)
    if args.execute:print("Executing configured actions. Ctrl+C stops. Leave the main keyboard untouched by driver changes.",file=sys.stderr)
    else:print("Exclusive input preview; no actions executed.",file=sys.stderr)
    start=time.monotonic()
    with contextlib.ExitStack() as stack:
        writer=open_log(stack,args.log)
        device=stack.enter_context(winusb.WinUSB(api,path,number))
        executor=stack.enter_context(Executor(actions.WindowsActions(),stop)) if args.execute else None
        try:
            while not stop.is_set() and (args.duration is None or time.monotonic()-start<args.duration):
                payload=device.receive()
                if payload is None:continue
                # Other HID report types on the same interface are not actions.
                if len(payload)==9 and payload[0]==1:
                    feed_event(decoder,packet_from_winusb(payload,number),mapping,executor,writer)
        except KeyboardInterrupt:
            pass
        finally:stop.set()
        if executor and executor.error:raise RuntimeError(str(executor.error))
    return 0

def watch(args):
    data,mapping=actions.load_config(args.config);profile=profile_for(data,args.config,args.profile)
    decoder=profiles.Decoder(profile)
    target=usb.parse_target(args.target)
    # Confirm the physical target before starting USBPcap. This is preview
    # only: the native Windows keyboard still receives its original keys.
    ch.select_vendor(ch.WindowsHID(),args.target)
    backend=SimpleNamespace(target=target,backend=args.backend,snaplen=65535)
    argv,select=usb.live_command(backend)
    proc=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE)
    stop=threading.Event()
    def deadline():
        stop.set()
        with contextlib.suppress(OSError):proc.terminate()
    timer=threading.Timer(args.duration,deadline) if args.duration else None
    if timer:timer.daemon=True;timer.start()
    print("Passive preview only. The original keystrokes still reach Windows.",file=sys.stderr)
    try:
        with contextlib.ExitStack() as stack:
            writer=open_log(stack,args.log)
            reader=usb.PcapReader(proc.stdout)
            if reader.link!=249:raise ValueError("Expected USBPcap capture")
            for record in reader:
                if stop.is_set():break
                if select(record.packet):feed_event(decoder,record.packet,mapping,None,writer)
            if not stop.is_set():raise RuntimeError("Capture backend ended; no automatic reconnect")
    except KeyboardInterrupt:pass
    except usb.IncompleteCapture:
        if not stop.is_set():raise
    finally:
        stop.set()
        if timer:timer.cancel()
        if proc.poll() is None:proc.terminate()
        proc.stdout.close()
        try:proc.wait(timeout=3)
        except subprocess.TimeoutExpired:proc.kill();proc.wait()
    return 0

def test_action(args):
    data,mapping=actions.load_config(args.config)
    seq=actions.resolve(mapping,args.layer,args.control,args.event)
    if not seq:print("No action configured.");return 0
    print(json.dumps(seq,indent=2))
    if args.execute:
        out=actions.WindowsActions()
        for action in seq:out.execute(action)
    return 0

def parser():
    p=argparse.ArgumentParser(prog="macro-keypad",description="Separate JSON DSL controller; execute only through isolated WinUSB input.")
    p.add_argument("--version",action="version",version=VERSION)
    sub=p.add_subparsers(dest="command",required=True)
    s=sub.add_parser("inspect",help="list keypad HID collections and present WinUSB interfaces; no driver changes");s.set_defaults(func=inspect)
    for name,f in (("setup",setup),("restore",restore)):
        s=sub.add_parser(name,help=("discover keypad, plan unique signatures and generate profile" if name=="setup" else "restore original bindings from setup backup"))
        s.add_argument("--config",default="keypad.json")
        s.add_argument("--backup",help="original binding backup (default: beside config)")
        s.add_argument("--apply",action="store_true",help="commit after readback and safety checks; default preview")
        s.add_argument("--timeout",type=ch.timeout_arg,default=3.0)
        s.add_argument("--idle",type=ch.idle_arg,default=0.4)
        s.set_defaults(func=f)
    for name,f in (("validate",validate),("watch",watch),("run",run),("test-action",test_action)):
        s=sub.add_parser(name)
        s.add_argument("--config",default="keypad.json")
        if name in ("validate","watch","run"):s.add_argument("--profile")
        if name in ("watch","run"):
            s.add_argument("--duration",type=usb.duration_arg);s.add_argument("--log",help="new JSONL event/action log")
        if name=="watch":
            s.add_argument("target");s.add_argument("--backend")
        if name=="run":
            s.add_argument("--interface",default=1,type=interface_arg,help="verified MI number after WinUSB installation (default: 1)")
            s.add_argument("--execute",action="store_true",help="enable configured actions after verifying physical state")
        if name=="test-action":
            s.add_argument("layer",type=int,choices=(1,2,3));s.add_argument("control",choices=actions.CONTROLS)
            s.add_argument("--event",choices=("press","release"),default="press");s.add_argument("--execute",action="store_true")
        s.set_defaults(func=f)
    return p

def main():
    args=parser().parse_args()
    try:return args.func(args)
    except KeyboardInterrupt:return 130
    except (ValueError,OSError,RuntimeError,usb.MonitorError,subprocess.SubprocessError) as e:
        print("macro-keypad:",e,file=sys.stderr);return 1
if __name__=="__main__":sys.exit(main())
