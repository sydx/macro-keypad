"""Read-only native WinUSB transport for the verified keypad keyboard endpoint.

No driver installation, driver changes, firmware or USB output writes.
"""
from __future__ import annotations

import ctypes as C
import re
import sys
import uuid
from usbwatch_hid import WindowsHID, GUID, path_vid_pid, bind, U8, U16, U32, I32, PTR, INVALID_HANDLE

VID_PID="1189:8840"
ENDPOINT=0x82
ERROR_SEM_TIMEOUT=121
PIPE_TRANSFER_TIMEOUT=3

class INTERFACE_DESCRIPTOR(C.Structure):
    _fields_=[(k,U8) for k in ("bLength","bDescriptorType","bInterfaceNumber","bAlternateSetting","bNumEndpoints","bInterfaceClass","bInterfaceSubClass","bInterfaceProtocol","iInterface")]
class PIPE_INFORMATION(C.Structure):
    _fields_=[("PipeType",I32),("PipeId",U8),("MaximumPacketSize",U16),("Interval",U8)]

def interface_number(path):
    m=re.search(r"&mi_([0-9a-f]{2})(?:[&#\\]|$)",path,re.I)
    return int(m[1],16) if m else None

def list_paths(api, instance, guid):
    g=GUID.from_buffer_copy(uuid.UUID(guid.strip("{}")).bytes_le)
    for _ in range(4):
        size=U32()
        code=api.list_size(C.byref(size),C.byref(g),instance,0)
        if code or size.value>1000000:raise OSError(f"Cannot enumerate interface GUID: {code}")
        if size.value==0:return []
        buf=C.create_unicode_buffer(size.value)
        code=api.list_interfaces(C.byref(g),instance,buf,size.value,0)
        if code==0:return [x for x in buf[:].split("\0") if x]
        if code!=0x1a:raise OSError(f"Cannot enumerate interface GUID: {code}")
    raise OSError("USB topology changed during enumeration.")

def registry_candidates(api):
    import winreg as w
    base=r"SYSTEM\CurrentControlSet\Enum\USB"
    def subkeys(k):
        i=0
        while True:
            try: name=w.EnumKey(k,i)
            except OSError:return
            i+=1;yield name
    found={}
    with w.OpenKey(w.HKEY_LOCAL_MACHINE,base) as root:
        for name in subkeys(root):
            if path_vid_pid(name)!=VID_PID or interface_number(name) is None:continue
            with w.OpenKey(root,name) as group:
                for inst in subkeys(group):
                    try:
                        with w.OpenKey(group,inst) as node:
                            service=w.QueryValueEx(node,"Service")[0]
                            if service.casefold()!="winusb":continue
                            with w.OpenKey(node,"Device Parameters") as params:
                                guids=[]
                                for value in ("DeviceInterfaceGUIDs","DeviceInterfaceGUID"):
                                    try:
                                        v=w.QueryValueEx(params,value)[0]
                                        guids.extend(v if isinstance(v,list) else [v])
                                    except FileNotFoundError:pass
                    except FileNotFoundError:continue
                    instance=f"USB\\{name}\\{inst}"
                    for guid in set(guids):
                        for path in list_paths(api,instance,guid):
                            if path_vid_pid(path)==VID_PID and interface_number(path)==interface_number(name):
                                found[path.casefold()]=(instance,path,interface_number(name))
    return list(found.values())

def select(api,number):
    found=[c for c in registry_candidates(api) if c[2]==number]
    if len(found)!=1:
        raise OSError(f"Expected exactly one present WinUSB keypad interface MI_{number:02X}; found {len(found)}. Do not replace another driver.")
    return found[0]

def hid_inventory(api):
    return [api.describe_one(path) for path in api.paths() if path_vid_pid(path)==VID_PID]

def physical_parent(path):
    # Resolve actual PnP ancestry, not just the VID/PID string on a path.
    from usbwatch_topology import WindowsTopology
    topo=WindowsTopology()
    cfg=C.WinDLL("cfgmgr32.dll",use_last_error=True,winmode=0x800)
    get_id=bind(cfg,"CM_Get_Device_IDW",U32,U32,C.c_wchar_p,U32,U32)
    dev=topo.devnode(path)
    seen=set()
    while dev and dev not in seen:
        seen.add(dev)
        buf=C.create_unicode_buffer(2048)
        if get_id(dev,buf,len(buf),0):
            raise OSError("Cannot identify keypad parent devnode")
        ident=buf.value
        if re.match(r"USB\\VID_1189&PID_8840\\",ident,re.I):
            return ident.casefold()
        parent=U32()
        if topo.parent(C.byref(parent),dev,0):break
        dev=parent.value
    raise OSError("Cannot establish exact physical keypad parent")

def isolation_guard(api,path):
    # Conservative guard: a vendor collection must remain, but no other
    # collection for this model may remain visible to Windows HID.
    infos=hid_inventory(api)
    from usbwatch_ch57x import is_vendor_collection
    vendors=[x for x in infos if is_vendor_collection(x)]
    if len(vendors)!=1 or len(infos)!=1:
        detail=", ".join(str(x.get("collection","?")) for x in infos)
        raise OSError("Isolation not established: expected one remaining vendor HID collection and no normal HID collections for 1189:8840. Found "+detail)
    if physical_parent(path)!=physical_parent(vendors[0]["path"]):
        raise OSError("WinUSB interface and vendor HID collection belong to different physical devices.")
    return vendors[0]

class WinUSB:
    def __init__(self,api,path,interface):
        self.api=api;self.path=path;self.interface=interface
        self.file=None;self.handle=PTR();self.packet_size=0
    def __enter__(self):
        dll=C.WinDLL("winusb.dll",use_last_error=True,winmode=0x800)
        init=bind(dll,"WinUsb_Initialize",I32,PTR,C.POINTER(PTR))
        self.free=bind(dll,"WinUsb_Free",I32,PTR)
        desc=bind(dll,"WinUsb_GetDescriptor",I32,PTR,U8,U8,U16,PTR,U32,C.POINTER(U32))
        iface=bind(dll,"WinUsb_QueryInterfaceSettings",I32,PTR,U8,C.POINTER(INTERFACE_DESCRIPTOR))
        pipe=bind(dll,"WinUsb_QueryPipe",I32,PTR,U8,U8,C.POINTER(PIPE_INFORMATION))
        policy=bind(dll,"WinUsb_SetPipePolicy",I32,PTR,U8,U32,U32,PTR)
        self.read=bind(dll,"WinUsb_ReadPipe",I32,PTR,U8,PTR,U32,C.POINTER(U32),PTR)
        # WinUSB requires generic read/write access and FILE_FLAG_OVERLAPPED;
        # the only device data transfer exposed by this app is ReadPipe.
        file=self.api.create(self.path,0xc0000000,3,None,3,0x40000000,None)
        if file is None or file==INVALID_HANDLE:raise C.WinError(C.get_last_error())
        self.file=file
        try:
            if not init(file,C.byref(self.handle)):raise C.WinError(C.get_last_error())
            buf=(U8*18)();n=U32()
            if not desc(self.handle,1,0,0,buf,len(buf),C.byref(n)):raise C.WinError(C.get_last_error())
            raw=bytes(buf)
            if n.value!=18 or raw[1]!=1 or raw[8:12]!=bytes.fromhex("89114088"):
                raise OSError("Unexpected physical device descriptor; refusing to read.")
            info=INTERFACE_DESCRIPTOR()
            if not iface(self.handle,0,C.byref(info)):raise C.WinError(C.get_last_error())
            if info.bInterfaceNumber!=self.interface or info.bInterfaceClass!=3 or info.bAlternateSetting!=0:
                raise OSError("Selected WinUSB node is not the expected HID keyboard interface.")
            matches=[]
            for i in range(info.bNumEndpoints):
                p=PIPE_INFORMATION()
                if not pipe(self.handle,0,i,C.byref(p)):raise C.WinError(C.get_last_error())
                if p.PipeId==ENDPOINT and p.PipeType==3:matches.append(p.MaximumPacketSize)
            if len(matches)!=1 or not 9<=matches[0]<=1024:raise OSError("Expected exactly one interrupt-IN endpoint 0x82 with room for a 9-byte report.")
            self.packet_size=matches[0]
            ms=U32(250)
            if not policy(self.handle,ENDPOINT,PIPE_TRANSFER_TIMEOUT,C.sizeof(ms),C.byref(ms)):raise C.WinError(C.get_last_error())
        except BaseException:
            self.__exit__(None,None,None);raise
        return self
    def __exit__(self,*exc):
        if self.handle.value:self.free(self.handle);self.handle=PTR()
        if self.file is not None:self.api.close(self.file);self.file=None
    def receive(self):
        buf=(U8*self.packet_size)();n=U32()
        if not self.read(self.handle,ENDPOINT,buf,len(buf),C.byref(n),None):
            err=C.get_last_error()
            if err==ERROR_SEM_TIMEOUT:return None
            raise C.WinError(err)
        if n.value>len(buf):raise OSError("Invalid WinUSB read length")
        return bytes(buf[:n.value])
