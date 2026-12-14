import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import dashboard_experience_upgrade as e

class Install(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        p=patch.object(e,'BACKUP',Path(self.tmp.name)/'backup.json');p.start();self.addCleanup(p.stop)
        self.scripts={};self.calls=[]
        def script(k,method='GET',document=None):
            self.calls.append((k,method))
            if method=='POST':self.scripts[k]=copy.deepcopy(document)
            if method=='DELETE':self.scripts.pop(k,None)
            return copy.deepcopy(self.scripts.get(k))
        self.script=script
        self.entry={'before':e.PRIOR['sha256'],'old':e.assets.desired(e.PRIOR),'item':e.ASSET['files'][0]}
    def test_collision_refused_before_write(self):
        key=next(iter(e.presets()));self.scripts[key]={'alias':'Owner script'}
        with patch.object(e,'phase',return_value='new'),patch.object(e.assets,'plan',return_value=[self.entry]):
            with self.assertRaisesRegex(ValueError,'already exists'):e.apply(None,None,self.script,lambda:None)
        self.assertFalse(e.BACKUP.exists());self.assertTrue(all(m=='GET' for _,m in self.calls))
    def test_failure_rolls_back_scripts(self):
        with patch.object(e,'phase',return_value='new'),patch.object(e.assets,'plan',return_value=[self.entry]),patch.object(e.assets,'install',side_effect=ValueError('hash mismatch')):
            with self.assertRaisesRegex(ValueError,'hash mismatch'):e.apply(None,None,self.script,lambda:self.fail('refresh after failure'))
        self.assertEqual(self.scripts,{});self.assertEqual(e.record()['status'],'rolled_back')
    def test_install_and_rollback(self):
        refresh=[]
        with patch.object(e,'phase',return_value='new'),patch.object(e.assets,'plan',return_value=[self.entry]),patch.object(e.assets,'install',return_value='journal'),patch.object(e.assets,'verify'),patch.object(e.assets,'finish'):
            e.apply(None,None,self.script,lambda:refresh.append(True))
        self.assertEqual(e.record()['status'],'installed');self.assertEqual(len(self.scripts),7);self.assertEqual(refresh,[True])
        self.assertTrue(all(m in ('GET','POST') for _,m in self.calls))
        with patch.object(e.assets,'check_restore'),patch.object(e.assets,'restore'):e.restore(None,self.script)
        self.assertEqual(self.scripts,{})
    def test_external_edit_blocks_rollback(self):
        key=next(iter(e.presets()));self.scripts[key]={'alias':'Owner edited'}
        e.save({'ref':e.REF,'status':'installed','journal':None})
        with self.assertRaisesRegex(ValueError,'changed outside'):e.restore(None,self.script)
        self.assertEqual(self.scripts[key],{'alias':'Owner edited'})
    def test_fixed_explicit_shared_scripts(self):
        import json
        scripts=e.presets();self.assertEqual(len(scripts),7)
        for key,doc in scripts.items():
            if not key.endswith('_tv_power'):continue
            self.assertEqual(doc['mode'],'restart');self.assertEqual(doc['trace']['stored_traces'],20)
            data=json.dumps(doc)
            for forbidden in ('toggle','KEY_POWER','remote.send_command','homepod','alexa'):self.assertNotIn(forbidden,data)
            for required in ('request_id','last_reported','repeat.index <= 6'):self.assertIn(required,data)
