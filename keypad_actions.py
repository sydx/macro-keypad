"""Validated JSON actions and native Windows action backend."""
from __future__ import annotations

import ctypes as C
import json
import os
from pathlib import Path
import subprocess
import sys
import time

CONTROLS = tuple(f"{r}{n}" for r in "UML" for n in range(1,5)) + (
    "upper.cw","upper.ccw","upper.press","lower.cw","lower.ccw","lower.press")
SCHEMA = "macro-keypad-v1"
VK = {"CTRL":0x11,"CONTROL":0x11,"SHIFT":0x10,"ALT":0x12,"WIN":0x5b,
      "ENTER":0x0d,"RETURN":0x0d,"TAB":9,"ESC":27,"ESCAPE":27,"SPACE":32,
      "BACKSPACE":8,"DELETE":0x2e,"INSERT":0x2d,"HOME":0x24,"END":0x23,
      "PAGEUP":0x21,"PAGEDOWN":0x22,"LEFT":0x25,"UP":0x26,"RIGHT":0x27,"DOWN":0x28,
      "VOLUME_UP":0xaf,"VOLUME_DOWN":0xae,"VOLUME_MUTE":0xad,
      "PLAY_PAUSE":0xb3,"MEDIA_NEXT":0xb0,"MEDIA_PREVIOUS":0xb1,
      "PLUS":0xbb,"MINUS":0xbd,"COMMA":0xbc,"PERIOD":0xbe}
VK.update({chr(n):n for n in range(65,91)})
VK.update({chr(n):n for n in range(48,58)})
VK.update({f"F{n}":0x6f+n for n in range(1,25)})
MODS = {0x10,0x11,0x12,0x5b}
EXTENDED = {0x21,0x22,0x23,0x24,0x25,0x26,0x27,0x28,0x2d,0x2e,0x5b,0xad,0xae,0xaf,0xb0,0xb1,0xb3}

def integer(value,lo,hi,name):
    if type(value) is not int or not lo<=value<=hi: raise ValueError(f"{name}: expected integer {lo}..{hi}")
    return value

def fields(obj, required, optional=()):
    if not isinstance(obj,dict) or set(required)-obj.keys() or obj.keys()-set(required)-set(optional):
        raise ValueError(f"Expected fields {', '.join(required)} (optional: {', '.join(optional)})")

def chord(value):
    names=value.split("+") if isinstance(value,str) else value
    if not isinstance(names,list) or not 1<=len(names)<=6 or any(not isinstance(x,str) for x in names):
        raise ValueError("keys must be a chord string or list of 1..6 key names")
    try: codes=[VK[x.strip().upper()] for x in names]
    except KeyError as e: raise ValueError(f"Unknown key: {e.args[0]}") from e
    if len(set(codes))!=len(codes): raise ValueError("Duplicate key in chord")
    return [x for x in codes if x in MODS]+[x for x in codes if x not in MODS]

class BrightnessUnavailable(OSError):
    """No suitable WMI display was found; no brightness write occurred."""

def validate_action(action):
    if not isinstance(action,dict): raise ValueError("Action must be an object")
    kind=action.get("type")
    if kind=="run":
        fields(action,("type","argv"),("cwd",))
        argv=action["argv"]
        if not isinstance(argv,list) or not 1<=len(argv)<=64 or any(not isinstance(x,str) or "\0" in x for x in argv) or not argv[0]:
            raise ValueError("run.argv must contain an executable and optional arguments")
        if "cwd" in action and (not isinstance(action["cwd"],str) or "\0" in action["cwd"]): raise ValueError("Invalid cwd")
    elif kind=="brightness":
        fields(action,("type",),("delta","set","display"))
        if ("delta" in action)==("set" in action): raise ValueError("brightness needs exactly one of delta/set")
        if "delta" in action: integer(action["delta"],-100,100,"brightness.delta")
        else: integer(action["set"],5,100,"brightness.set")
        if action.get("display","internal") not in ("internal","foreground-ddc","auto"): raise ValueError("Unknown brightness display")
    elif kind=="volume":
        fields(action,("type",),("steps","mute"))
        if ("steps" in action)==("mute" in action): raise ValueError("volume needs steps or mute")
        if "steps" in action: integer(action["steps"],-20,20,"volume.steps")
        elif action["mute"] is not True: raise ValueError("volume.mute must be true")
    elif kind=="scroll":
        fields(action,("type","axis","steps"))
        if action["axis"] not in ("vertical","horizontal"): raise ValueError("scroll.axis must be vertical or horizontal")
        integer(action["steps"],-100,100,"scroll.steps")
    elif kind=="keys":
        fields(action,("type","keys"))
        chord(action["keys"])
    elif kind=="window":
        fields(action,("type","direction"))
        if action["direction"] not in ("next","previous","task-view"): raise ValueError("Unknown window.direction")
    elif kind=="wait":
        fields(action,("type","ms")); integer(action["ms"],0,5000,"wait.ms")
    elif kind=="noop":
        fields(action,("type",))
    else: raise ValueError(f"Unknown action type: {kind!r}")

def sequence(value):
    if isinstance(value,dict): value=[value]
    if not isinstance(value,list) or len(value)>16: raise ValueError("Action sequence must have at most 16 actions")
    for action in value: validate_action(action)
    return value

def load_config(path):
    with open(path,encoding="utf-8-sig") as f:
        def unique_object(pairs):
            result={}
            for k,v in pairs:
                if k in result: raise ValueError(f"Duplicate JSON key {k!r}")
                result[k]=v
            return result
        data=json.load(f,object_pairs_hook=unique_object)
    fields(data,("schema","layers"),("name","profile","defaults"))
    if data["schema"]!=SCHEMA: raise ValueError("Unsupported macro keypad schema")
    if "profile" in data and not isinstance(data["profile"],str): raise ValueError("profile must be a path or name")
    if "name" in data and not isinstance(data["name"],str): raise ValueError("name must be a string")
    result={}
    def read_layer(layer,bindings):
        if not isinstance(bindings,dict): raise ValueError("Layer must be an object")
        for control,spec in bindings.items():
            if control not in CONTROLS: raise ValueError(f"Unknown control {control!r}")
            if isinstance(spec,dict) and ("press" in spec or "release" in spec):
                fields(spec,(),("press","release"))
                for event,actions in spec.items(): result[layer,control,event]=sequence(actions)
            else: result[layer,control,"press"]=sequence(spec)
    read_layer("*",data.get("defaults",{}))
    if not isinstance(data["layers"],dict): raise ValueError("layers must be an object")
    for layer,bindings in data["layers"].items():
        if layer not in ("1","2","3"): raise ValueError(f"Unknown layer {layer!r}")
        read_layer(int(layer),bindings)
    return data,result

def resolve(mapping,layer,control,event):
    return mapping.get((layer,control,event),mapping.get(("*",control,event),[]))

U32=C.c_uint32; I32=C.c_int32; U16=C.c_uint16; PTR=C.c_void_p; UPTR=C.c_size_t
class KEYBDINPUT(C.Structure):
    _fields_=[("wVk",U16),("wScan",U16),("dwFlags",U32),("time",U32),("dwExtraInfo",UPTR)]
class MOUSEINPUT(C.Structure):
    _fields_=[("dx",I32),("dy",I32),("mouseData",U32),("dwFlags",U32),("time",U32),("dwExtraInfo",UPTR)]
class HARDWAREINPUT(C.Structure):
    _fields_=[("uMsg",U32),("wParamL",U16),("wParamH",U16)]
class INPUT_UNION(C.Union):
    _fields_=[("ki",KEYBDINPUT),("mi",MOUSEINPUT),("hi",HARDWAREINPUT)]
class INPUT(C.Structure):
    _anonymous_=("u",)
    _fields_=[("type",U32),("u",INPUT_UNION)]

def key_input(code,up=False):
    x=INPUT();x.type=1;x.ki=KEYBDINPUT(code,0,(2 if up else 0)|(1 if code in EXTENDED else 0),0,0);return x

def chord_inputs(codes):return [key_input(k) for k in codes]+[key_input(k,True) for k in reversed(codes)]

def wheel_input(axis,steps):
    x=INPUT();x.type=0;x.mi=MOUSEINPUT(0,0,(steps*120)&0xffffffff,0x800 if axis=="vertical" else 0x1000,0,0);return x

def bind(dll,name,ret,*types):
    f=getattr(dll,name);f.restype=ret;f.argtypes=list(types);return f

class WindowsActions:
    def __init__(self):
        if sys.platform!="win32": raise OSError("Action execution requires Windows")
        self.user=C.WinDLL("user32.dll",use_last_error=True,winmode=0x800)
        self.send=bind(self.user,"SendInput",U32,U32,C.POINTER(INPUT),I32)
        self.ps=str(Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe")
    def inject(self,values):
        if not values:return
        arr=(INPUT*len(values))(*values)
        n=self.send(len(arr),arr,C.sizeof(INPUT))
        if n!=len(arr):
            # Clean up only key-down events in the prefix reported as inserted.
            held=[]
            for x in values[:n]:
                if x.type==1:
                    if x.ki.dwFlags&2:
                        if x.ki.wVk in held:held.remove(x.ki.wVk)
                    else: held.append(x.ki.wVk)
            if held:
                release=(INPUT*len(held))(*(key_input(k,True) for k in reversed(held)))
                self.send(len(release),release,C.sizeof(INPUT))
            raise OSError(f"SendInput accepted {n}/{len(arr)} events (possibly foreground privilege restrictions)")
    def brightness_internal(self,action):
        relative="delta" in action; value=action.get("delta",action.get("set"))
        expr=f"([int]$b.CurrentBrightness + ({value}))" if relative else str(value)
        # Only validated integers enter this fixed PowerShell script.
        # Exit 23 is reserved for failure to discover a usable display,
        # before any brightness write. Never fall back after a write failure.
        script=("$ErrorActionPreference='Stop'; "
                "try { "
                "$bs=@(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness | Where-Object Active); "
                "$ms=@(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods | Where-Object Active); "
                "if($bs.Count -ne 1){throw ('Expected one active WMI brightness display; found '+$bs.Count)}; $b=$bs[0]; "
                "$m=@($ms | Where-Object InstanceName -eq $b.InstanceName); if($m.Count -ne 1){throw 'No matching brightness method'}; "
                "} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 23 }; "
                f"$v=[byte][Math]::Min(100,[Math]::Max(5,{expr})); "
                "$r=Invoke-CimMethod -InputObject $m[0] -MethodName WmiSetBrightness -Arguments @{Timeout=[uint32]0;Brightness=$v}; "
                "if($r.ReturnValue -ne 0){throw ('WmiSetBrightness returned '+$r.ReturnValue)}")
        try:
            result=subprocess.run([self.ps,"-NoProfile","-NonInteractive","-Command",script],
                check=False,timeout=8,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                text=True,errors="replace",creationflags=0x08000000)
        except subprocess.TimeoutExpired as exc:
            raise OSError("WMI brightness request timed out after 8 seconds; no fallback attempted") from exc
        if result.returncode:
            detail=(result.stderr or result.stdout or "No diagnostic returned").strip()
            # Avoid dumping the whole script or an arbitrarily long trace.
            detail=" ".join(detail.split())[:700]
            if result.returncode==23:
                raise BrightnessUnavailable(f"WMI brightness unavailable: {detail}")
            raise OSError(f"WMI brightness failed (exit {result.returncode}): {detail}")

    def brightness(self,action):
        display=action.get("display","internal")
        if display=="foreground-ddc":
            self.brightness_ddc(action)
        elif display=="internal":
            self.brightness_internal(action)
        else: # Explicit opt-in auto mode.
            try:self.brightness_internal(action)
            except BrightnessUnavailable as wmi:
                try:self.brightness_ddc(action)
                except OSError as ddc:
                    raise OSError(f"Auto brightness: {wmi}; DDC: {ddc}") from ddc
    def brightness_ddc(self,action):
        # Explicit opt-in DDC mode: select the foreground window's monitor,
        # require exactly one physical panel and advertised brightness support.
        class PHYSICAL(C.Structure):
            _fields_=[("handle",PTR),("description",C.c_wchar*128)]
        dll=C.WinDLL("dxva2.dll",use_last_error=True,winmode=0x800)
        get_fg=bind(self.user,"GetForegroundWindow",PTR)
        get_mon=bind(self.user,"MonitorFromWindow",PTR,PTR,U32)
        get_n=bind(dll,"GetNumberOfPhysicalMonitorsFromHMONITOR",I32,PTR,C.POINTER(U32))
        get_p=bind(dll,"GetPhysicalMonitorsFromHMONITOR",I32,PTR,U32,C.POINTER(PHYSICAL))
        destroy=bind(dll,"DestroyPhysicalMonitors",I32,U32,C.POINTER(PHYSICAL))
        caps=bind(dll,"GetMonitorCapabilities",I32,PTR,C.POINTER(U32),C.POINTER(U32))
        get_b=bind(dll,"GetMonitorBrightness",I32,PTR,C.POINTER(U32),C.POINTER(U32),C.POINTER(U32))
        set_b=bind(dll,"SetMonitorBrightness",I32,PTR,U32)
        hwnd=get_fg()
        mon=get_mon(hwnd,0) if hwnd else None
        n=U32()
        if not mon or not get_n(mon,C.byref(n)) or n.value!=1:raise OSError("DDC requires one physical monitor at the foreground window")
        arr=(PHYSICAL*n.value)()
        if not get_p(mon,n,arr):raise C.WinError(C.get_last_error())
        try:
            h=arr[0].handle; c=U32();temp=U32()
            if not caps(h,C.byref(c),C.byref(temp)) or not c.value&2:raise OSError("Monitor does not advertise DDC brightness")
            lo=U32();cur=U32();hi=U32()
            if not get_b(h,C.byref(lo),C.byref(cur),C.byref(hi)) or hi.value<=lo.value:raise OSError("Cannot read DDC brightness range")
            pct=(cur.value-lo.value)*100/(hi.value-lo.value)
            val=action.get("set",pct+action.get("delta",0))
            value=round(lo.value+(hi.value-lo.value)*min(100,max(5,val))/100)
            if not set_b(h,value):raise C.WinError(C.get_last_error())
        finally:destroy(n,arr)
    def execute(self,action):
        validate_action(action)
        kind=action["type"]
        if kind=="run":
            argv=action["argv"]
            if Path(argv[0]).suffix.lower() in (".cmd",".bat"):
                raise ValueError("Use an executable (or explicitly invoke cmd.exe with arguments)")
            subprocess.Popen(argv,cwd=action.get("cwd"),shell=False)
        elif kind=="brightness":
            self.brightness(action)
        elif kind=="volume":
            steps=action.get("steps",0)
            code=0xad if action.get("mute") else 0xaf if steps>0 else 0xae
            self.inject(chord_inputs([code])*(1 if action.get("mute") else abs(steps)))
        elif kind=="scroll":
            if action["steps"]:self.inject([wheel_input(action["axis"],action["steps"])])
        elif kind=="keys":self.inject(chord_inputs(chord(action["keys"])))
        elif kind=="window":
            keys={"next":"ALT+TAB","previous":"ALT+SHIFT+TAB","task-view":"WIN+TAB"}[action["direction"]]
            self.inject(chord_inputs(chord(keys)))
        elif kind=="wait":time.sleep(action["ms"]/1000)
