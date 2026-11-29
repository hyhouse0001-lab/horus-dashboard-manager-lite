import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"horus_dashboard_manager"))
import device_reporting as d

class FakeApi:
    def __init__(self):
        self.configs={}
        self.states={}
        self.writes=[]
    def __call__(self,path,method="GET",document=None,missing=False):
        kind,key=path.rsplit("/",1)
        if method=="GET":
            return (self.configs if kind=="config/automation/config" else self.states).get(key)
        self.writes.append((path,document))
        if kind=="config/automation/config":
            self.configs[key]=dict(document,id=key)
            self.states["automation."+key]={"state":"on","attributes":{"id":key}}
        elif kind=="services/automation":
            self.states[document["entity_id"]]["state"]=key.removeprefix("turn_")
        return {}
class Tests(unittest.TestCase):
    def test_targets(self):
        self.assertEqual(len(d.DEVICES),5)
        self.assertEqual(len({x[-1] for x in d.DEVICES}),5)
        for dev in d.DEVICES:
            c=d.config(dev)
            self.assertEqual(c["triggers"],[{"trigger":"time_pattern","minutes":"/1"}])
            self.assertEqual(c["actions"][0]["action"],dev[-1])
            tpl=c["conditions"][0]["value_template"]
            self.assertIn("location_ts > notified and now_ts - location_ts > 3600",tpl)
            self.assertIn("battery.ts > notified and now_ts - battery.ts > 3600",tpl)
            self.assertIn(dev[2],tpl)
        self.assertEqual(d.DEVICES[3][3],["sensor.dads_ipad_battery_level"])
        self.assertEqual(len(d.DEVICES[4][3]),2)
    def test_install_idempotent_disable(self):
        a=FakeApi()
        self.assertEqual(d.set_enabled(a,True,ValueError,lambda _:None),5)
        self.assertEqual(len(a.writes),5)
        self.assertEqual(d.set_enabled(a,True,ValueError,lambda _:None),5)
        self.assertEqual(len(a.writes),5)
        self.assertEqual(d.set_enabled(a,False,ValueError,lambda _:None),5)
        self.assertTrue(all(v["state"]=="off" for v in a.states.values()))
    def test_conflict_preflight(self):
        a=FakeApi()
        a.configs[d.identity(d.DEVICES[-1])[0]]={"alias":"other"}
        with self.assertRaises(ValueError):
            d.set_enabled(a,True,ValueError,lambda _:None)
        self.assertEqual(a.writes,[])
    def test_migrate_only_exact_enabled_dad_ipad(self):
        a=FakeApi()
        dev=d.DEVICES[3]
        old=(*dev[:3],[],dev[4])
        key,entity=d.identity(dev)
        a("config/automation/config/"+key,"POST",d.config(old))
        a.writes.clear()
        a.states[entity]["state"]="off"
        self.assertEqual(d.migrate_dad_ipad(a,ValueError,lambda _:None),"not enabled; preserved")
        self.assertEqual(a.writes,[])
        a.states[entity]["state"]="on"
        self.assertEqual(d.migrate_dad_ipad(a,ValueError,lambda _:None),"updated and enabled")
        self.assertEqual(len(a.writes),1)
        self.assertEqual(a.configs[key]["conditions"],d.config(dev)["conditions"])
        self.assertEqual(d.migrate_dad_ipad(a,ValueError,lambda _:None),"already current")
        self.assertEqual(len(a.writes),1)
    def test_migration_preserves_custom_and_missing(self):
        a=FakeApi()
        key,entity=d.identity(d.DEVICES[3])
        self.assertEqual(d.migrate_dad_ipad(a,ValueError,lambda _:None),"not installed")
        a("config/automation/config/"+key,"POST",{"alias":"custom"})
        a.writes.clear()
        with self.assertRaises(ValueError):
            d.migrate_dad_ipad(a,ValueError,lambda _:None)
        self.assertEqual(a.writes,[])
if __name__=="__main__":
    unittest.main()
