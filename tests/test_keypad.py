import ctypes as C
import contextlib
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import macro_keypad as m
import keypad_actions as a
import keypad_winusb as w
import usbwatch_profiles as p
import usbwatch_ch57x as ch

ROOT=Path(__file__).resolve().parents[1]
def profile():
    d=p.read_profile("ch57x-12x2")
    d["streams"][0]["fields"][0]["map"]={str(code):{"control":c,"layer":l}
        for code,(l,c) in zip(ch.KEY_CODES,((l,c) for l in (1,2,3) for c in a.CONTROLS))}
    return d

class Tests(unittest.TestCase):
    def test_example(self):
        data,mapping=a.load_config(ROOT/"keypad.json")
        self.assertEqual(len(mapping),54)
        self.assertEqual(a.resolve(mapping,1,"upper.cw","press"),[{"type":"volume","steps":1}])
        self.assertEqual(a.resolve(mapping,1,"upper.cw","release"),[])
    def test_validation(self):
        for bad in ({"type":"run","argv":"notepad"}, {"type":"exec","command":"x"},
            {"type":"keys","keys":"CTRL+NOT_A_KEY"},{"type":"brightness","set":0},
            {"type":"volume","steps":True}, {"type":"scroll","steps":1,"axis":"diagonal"},
            {"type":"window","direction":"whatever"},{"type":"noop","extra":1}):
            with self.assertRaises(ValueError):a.validate_action(bad)
        with tempfile.TemporaryDirectory() as tmp:
            dest=Path(tmp)/"config.json"
            dest.write_text('{"schema":"macro-keypad-v1","layers":{"1":{"U1":{"type":"noop"},"U1":{"type":"noop"}}}}')
            with self.assertRaises(ValueError):a.load_config(dest)
    def test_win32_layout_and_events(self):
        self.assertEqual(C.sizeof(a.INPUT),40 if C.sizeof(C.c_void_p)==8 else 28)
        self.assertEqual(C.sizeof(w.INTERFACE_DESCRIPTOR),9)
        self.assertEqual(C.sizeof(w.PIPE_INFORMATION),12)
        inputs=a.chord_inputs(a.chord("CTRL+SHIFT+LEFT"))
        self.assertEqual([x.ki.wVk for x in inputs],[17,16,37,37,16,17])
        self.assertEqual([x.ki.dwFlags for x in inputs],[0,0,1,3,2,2])
        self.assertEqual(a.wheel_input("vertical",-2).mi.mouseData,(-240)&0xffffffff)
        self.assertEqual(a.wheel_input("horizontal",1).mi.dwFlags,0x1000)
    def test_profile_map(self):
        d=profile()
        self.assertEqual(len(m.verified_map(d)),54)
        d["streams"][0]["fields"][0]["map"].pop("4")
        with self.assertRaises(ValueError):m.verified_map(d)
        with self.assertRaises(ValueError):m.verified_map(p.read_profile("ch57x-12x2"))
    def test_dispatch_press_once_and_release(self):
        d=p.Decoder(profile())
        mapping={(1,"U1","press"):[{"type":"noop"}]}
        class Recorder:
            def __init__(self):self.items=[]
            def submit(self,seq):self.items+=seq
        r=Recorder()
        with contextlib.redirect_stdout(io.StringIO()):
            for payload in (bytes.fromhex("010000040000000000"),bytes.fromhex("010000040000000000"),bytes.fromhex("010000000000000000")):
                m.feed_event(d,m.packet_from_winusb(payload,1),mapping,r)
        self.assertEqual(r.items,[{"type":"noop"}])
    def test_ambiguous_defaults_not_executed(self):
        d=p.Decoder(p.read_profile("ch57x-12x2"))
        mapping={("*","U1","press"):[{"type":"noop"}]}
        class Recorder:
            def submit(self,seq):assert seq==[]
        with contextlib.redirect_stdout(io.StringIO()):
            m.feed_event(d,m.packet_from_winusb(bytes.fromhex("010000040000000000"),1),mapping,Recorder())
    def test_show_action(self):
        args=m.parser().parse_args(["test-action","2","upper.cw","--config",str(ROOT/"keypad.json")])
        with contextlib.redirect_stdout(io.StringIO()) as f:
            self.assertEqual(m.test_action(args),0)
        self.assertEqual(json.loads(f.getvalue()),[{"type":"brightness","delta":5}])
    def test_action_backend_dispatch(self):
        backend=object.__new__(a.WindowsActions)
        sent=[]
        backend.inject=lambda x:sent.append(x)
        backend.execute({"type":"volume","steps":-2})
        self.assertEqual([x.ki.wVk for x in sent[-1]],[0xae]*4)
        backend.execute({"type":"window","direction":"previous"})
        self.assertEqual([x.ki.wVk for x in sent[-1]],[18,16,9,9,16,18])
        backend.execute({"type":"scroll","axis":"horizontal","steps":3})
        self.assertEqual(sent[-1][0].mi.mouseData,360)
    def test_hardware_id_and_isolation(self):
        self.assertEqual(w.interface_number(r"\\?\usb#vid_1189&pid_8840&mi_01#xyz"),1)
        self.assertIsNone(w.interface_number(r"USB\VID_1189&PID_8840\abc"))
        vendor={"path":"vendor"}
        with patch.object(w,"hid_inventory",return_value=[vendor]),patch.object(ch,"is_vendor_collection",return_value=True),patch.object(w,"physical_parent",side_effect=["a","b"]):
            with self.assertRaises(OSError):w.isolation_guard(None,"winusb")
        with patch.object(w,"hid_inventory",return_value=[vendor,{"path":"keyboard"}]),patch.object(ch,"is_vendor_collection",side_effect=[True,False]):
            with self.assertRaises(OSError):w.isolation_guard(None,"winusb")
    def test_executor(self):
        received=[];done=threading.Event()
        class B:
            def execute(self,item):received.append(item);done.set()
        with m.Executor(B(),threading.Event()) as executor:
            executor.submit([{"type":"noop"}])
            self.assertTrue(done.wait(1))
        self.assertEqual(received,[{"type":"noop"}])
