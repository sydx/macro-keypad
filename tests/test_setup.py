import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import macro_keypad as m
import usbwatch_ch57x as ch
import usbwatch_bindings as b
import usbwatch_profiles as p
import keypad_bindings as kb
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]

class Device:
    def __init__(self):
        self.records={}
        for layer,slot in sorted(b.ALL):
            if slot in ch.PHYSICAL_SLOTS:
                code=({16:32,17:31,18:30,19:35,20:34,21:33}[slot] if slot>=16 else ch.KEY_CODES[slot-1])
                if slot==1 and layer in (2,3):code=ch.key_code("X" if layer==2 else "Y")
                self.records[layer,slot]=ch.simple_key_record(layer,slot,code)
            else:
                self.records[layer,slot]=bytes((3,250,slot,layer)).ljust(65,b'\0')
        self.writes=[]
        self.fail_after=None
        self.original=dict(self.records)
        self.raw=dict(self.records)
    def open(self,api,path,allow_programming=False):
        self.allowed=allow_programming
        return contextlib.nullcontext(self)
    def layout(self,*args):return SimpleNamespace(raw=b.LAYOUT)
    def read_layer(self,io,trace,layer,timeout,idle):
        reports=[self.raw[layer,s] for s in kb.ORDER]
        return reports,{r[2] for r in reports},True
    def program_key(self,layer,slot,code,*args):
        assert self.allowed
        if self.fail_after is not None and len(self.writes)>=self.fail_after:
            raise OSError("Simulated interruption")
        self.writes.append((layer,slot,code))
        logical=kb.ORDER[slot-1]
        self.raw[layer,logical]=ch.simple_key_record(layer,slot,code)
        self.records[layer,logical]=ch.simple_key_record(layer,logical,code)

class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir=Path(self.tmp.name)
        self.config=self.dir/"keypad.json"
        self.config.write_bytes((ROOT/"keypad.json").read_bytes())
        self.backup=self.dir/"keypad-original-bindings.json"
        self.profile=self.dir/"keypad-unique.json"
        self.dev=Device()
        for obj,name,kwargs in [
            (m.winusb,"WindowsHID",{"return_value":None}),
            (m,"find_setup_vendor",{"return_value":{"path":"test-device"}}),
            (ch,"NativeVendorIO",{"side_effect":self.dev.open}),
            (ch,"layout_exchange",{"side_effect":self.dev.layout}),
            (ch,"read_layer",{"side_effect":self.dev.read_layer}),
        ]:
            patcher=patch.object(obj,name,**kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
    def command(self,cmd,*extra):
        args=m.parser().parse_args([cmd,"--config",str(self.config),*extra])
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            return args.func(args)
    def test_preview_apply_idempotency_restore(self):
        self.command("setup")
        self.assertFalse(self.profile.exists())
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.dev.writes)
        self.command("setup","--apply")
        self.assertEqual(len(self.dev.writes),34)
        backup=self.backup.read_bytes()
        profile=self.profile.read_bytes()
        original,intended=b.read_backup(self.backup,ch.collection_id("test-device"))
        self.assertEqual(original,self.dev.original)
        expected=dict(original);expected.update(intended)
        self.assertEqual(expected,self.dev.records)
        self.assertEqual(len(m.verified_map(p.read_profile(str(self.profile)))),54)
        self.command("setup","--apply")
        self.assertEqual(len(self.dev.writes),34)
        self.assertEqual(backup,self.backup.read_bytes())
        self.command("restore")
        self.assertEqual(expected,self.dev.records)
        self.command("restore","--apply")
        self.assertEqual(self.dev.original,self.dev.records)
        self.assertEqual(backup,self.backup.read_bytes())
        self.assertEqual(profile,self.profile.read_bytes())
        self.command("setup","--apply")
        self.assertEqual(expected,self.dev.records)
        self.assertEqual(backup,self.backup.read_bytes())
    def test_resume_partial_transaction(self):
        self.dev.fail_after=4
        with self.assertRaises(OSError):self.command("setup","--apply")
        self.assertTrue(self.backup.exists())
        self.assertFalse(self.profile.exists())
        backup=self.backup.read_bytes()
        self.dev.fail_after=None
        self.command("setup","--apply")
        self.assertEqual(len(self.dev.writes),34)
        self.assertEqual(backup,self.backup.read_bytes())
    def test_recover_exact_legacy_failure(self):
        # 0.1.1 programmed eleven keys correctly, then wrote Z at address
        # 16 (logical counterclockwise slot 18), giving two slot-16 labels.
        original=dict(self.dev.original)
        intended=b.changes_for(original,b.unique_bindings(original,ch.PHYSICAL_SLOTS))
        args=SimpleNamespace(backup=str(self.backup),new_file=m.usb.new_file)
        b.write_backup(args,ch.collection_id("test-device"),original,intended)
        self.dev.allowed=True
        for key in [(2,i) for i in range(2,13)]+[(2,16)]:
            self.dev.program_key(*key,b.simple_code(intended[key]))
        self.assertEqual(self.dev.raw[2,18][2],16)
        self.assertEqual(self.dev.raw[2,16][2],16)
        self.assertEqual(b.simple_code(self.dev.records[2,18]),ch.key_code("Z"))
        before=self.backup.read_bytes()
        self.command("setup","--apply")
        expected=dict(original);expected.update(intended)
        self.assertEqual(self.dev.records,expected)
        self.assertEqual(self.backup.read_bytes(),before)
        self.assertEqual(len(self.dev.writes),35) # one extra legacy write
        self.assertEqual(len(m.verified_map(p.read_profile(str(self.profile)))),54)
        self.command("restore","--apply")
        self.assertEqual(self.dev.records,original)
    def test_bad_readback_order_rejected(self):
        self.dev.raw[1,1],self.dev.raw[1,2]=self.dev.raw[1,2],self.dev.raw[1,1]
        with self.assertRaises(ValueError):self.command("setup","--apply")
        self.assertFalse(self.dev.writes)
    def test_refuse_unexpected_edits(self):
        self.command("setup","--apply")
        self.dev.raw[1,1]=self.dev.records[1,1]=ch.simple_key_record(1,1,ch.key_code("Z"))
        before=len(self.dev.writes)
        for cmd in ("setup","restore"):
            with self.assertRaises(ValueError):self.command(cmd,"--apply")
        self.assertEqual(len(self.dev.writes),before)
    def test_refuse_existing_incompatible_profile(self):
        self.profile.write_text("{}")
        with self.assertRaises(ValueError):self.command("setup","--apply")
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.dev.writes)
    def test_already_unique_no_write(self):
        self.dev.records.update(b.changes_for(self.dev.records,b.unique_bindings(self.dev.records,ch.PHYSICAL_SLOTS)))
        self.dev.raw=dict(self.dev.records)
        self.command("setup","--apply")
        self.assertTrue(self.profile.exists())
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.dev.writes)
    def test_refuse_backup_profile_same_path(self):
        with self.assertRaises(ValueError):self.command("setup","--apply","--backup",str(self.profile))
        self.assertFalse(self.dev.writes)
if __name__=="__main__":unittest.main()
