import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'horus_dashboard_manager'))
import dashboard_experience_upgrade as e
import manager

ORIGINAL = manager.nursery_awake_config()
HELPER_ONLY = e.authority.helper_only(ORIGINAL)


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        p=patch.object(e,'BACKUP',Path(self.tmp.name)/'backup.json');p.start();self.addCleanup(p.stop)
        self.scripts={};self.calls=[];self.automation=copy.deepcopy(HELPER_ONLY);self.enabled='on';self.nursery={'state':'verified','attributes':{'component_version':'1.0.1'}};self.fail_delete=False;self.reloading=0
        p=patch.object(e.time,'sleep');p.start();self.addCleanup(p.stop)
        self.entry={'before':e.PRIOR['sha256'],'old':e.assets.desired(e.PRIOR),'item':e.ASSET['files'][0]}

    def script(self,k,method='GET',document=None):
        self.calls.append((k,method))
        if method=='DELETE' and self.fail_delete:raise OSError('script API unavailable')
        if method=='POST':self.scripts[k]=copy.deepcopy(document)
        if method=='DELETE':self.scripts.pop(k,None)
        return copy.deepcopy(self.scripts.get(k))

    def api(self,path,method='GET',document=None,missing=False):
        if path.startswith('states/'):
            if path=='states/'+e.authority.NURSERY_SENSOR:return self.nursery
            self.assertEqual(path,'states/'+e.authority.ENTITY)
            if self.reloading:self.reloading-=1;return None
            return {'state':self.enabled,'attributes':{'id':e.authority.AUTOMATION_ID}}
        self.assertEqual(path,'config/automation/config/horus_nursery_nanit_awake_shutdown')
        if method=='POST':
            self.calls.append(('automation','POST'));self.automation=copy.deepcopy(document);self.reloading=self.reload_after_post;return {}
        return None if self.automation is None else {'id':'horus_nursery_nanit_awake_shutdown',**copy.deepcopy(self.automation)}

    reload_after_post=0
    def patched(self,**assets):
        stack=ExitStack()
        stack.enter_context(patch.object(e,'phase',return_value='new'))
        for name,kw in {'plan':{'return_value':[self.entry]},'verify':{},'finish':{},'pending':{'return_value':[]},'check_restore':{},'restore':{},'install':{'return_value':'journal'},**assets}.items():
            stack.enter_context(patch.object(e.assets,name,**kw))
        return stack

    def apply(self,refresh=lambda:None):
        return e.apply(None,None,self.script,self.api,refresh,ORIGINAL)

    def writes(self):
        return [c for c in self.calls if c[1]!='GET']

    def test_install_and_exact_rollback_from_both_known_predecessors(self):
        for before in (HELPER_ONLY,ORIGINAL):
            self.automation=copy.deepcopy(before);self.scripts={};refreshed=[]
            with self.patched():
                self.apply(lambda:refreshed.append('apply'))
                self.assertEqual(e.record()['status'],'installed');self.assertEqual(set(self.scripts),set(e.presets()))
                self.assertEqual(self.automation,e.awake.config());self.assertEqual(refreshed,['apply'])
                e.restore(None,self.script,self.api,lambda:refreshed.append('rollback'))
            self.assertEqual(self.scripts,{});self.assertEqual(self.automation,before)
            self.assertEqual(e.record()['status'],'rolled_back');self.assertEqual(refreshed,['apply','rollback'])

    def test_waits_for_the_automation_reload_then_gives_up_safely(self):
        self.reload_after_post=4
        with self.patched():self.apply()
        self.assertEqual(e.record()['status'],'installed')
        e.BACKUP.unlink();self.scripts={};self.automation=copy.deepcopy(HELPER_ONLY);self.reload_after_post=99;self.reloading=0
        with self.patched(),self.assertRaisesRegex(ValueError,'not running'):self.apply()
        self.assertEqual((self.scripts,self.automation),({},HELPER_ONLY))

    def test_stabilization_migration_never_overwrites_the_shared_stop(self):
        # nursery_authority.complete() runs at every DBM start; it must leave this release's automation alone
        # whether or not its own migration had already happened.
        for before in (HELPER_ONLY,ORIGINAL):
            with tempfile.TemporaryDirectory() as backup:
                self.automation=copy.deepcopy(ORIGINAL);self.reloading=0
                self.assertEqual(e.authority.snapshot(self.api,backup,ORIGINAL),'recorded')
                self.automation=copy.deepcopy(before);self.scripts={}
                with self.patched():self.apply()
                self.calls.clear()
                self.assertEqual(e.authority.complete(self.api,backup),'skipped_owner_modified')
                with self.assertRaises(e.authority.AuthorityError):e.authority.restore(self.api,backup)
                self.assertEqual(self.automation,e.awake.config());self.assertEqual(self.writes(),[])
                with self.patched():e.restore(None,self.script,self.api)
                self.assertEqual(self.automation,before)

    def test_every_script_collision_refused_before_any_write(self):
        for key in e.presets():
            self.scripts={key:{'alias':'Owner script'}}
            with self.patched(),self.assertRaisesRegex(ValueError,'already exists'):self.apply()
        self.assertFalse(e.BACKUP.exists());self.assertEqual(self.writes(),[])

    def test_edited_removed_or_disabled_automation_is_preserved(self):
        for value,enabled,message in (({**HELPER_ONLY,'mode':'single'},'on','edited or removed'),(None,'on','edited or removed'),(HELPER_ONLY,'off','not enabled')):
            self.automation,self.enabled=copy.deepcopy(value),enabled
            with self.patched(),self.assertRaisesRegex(ValueError,message):self.apply()
            self.assertEqual(self.automation,value)
        self.assertFalse(e.BACKUP.exists());self.assertEqual(self.writes(),[])

    def test_refused_without_the_controller_that_turns_the_ac_off(self):
        for before in (HELPER_ONLY,ORIGINAL):
            for sensor in (None,{'state':'verified','attributes':{}},{'state':'unavailable','attributes':{'component_version':'1.0.1'}}):
                self.automation,self.nursery=copy.deepcopy(before),sensor
                with self.patched(),self.assertRaisesRegex(ValueError,'horus_nursery is not running'):self.apply()
                self.assertEqual(self.automation,before)
        self.assertFalse(e.BACKUP.exists());self.assertEqual(self.writes(),[])

    def test_manager_routes_in_every_phase(self):
        allowed={'new':{'-apply'},'installed':{'-rollback'},'recovery_required':{'-rollback'},'superseded':set(),'waiting':set()}
        for phase,ok in allowed.items():
            with patch.object(manager,'experience_phase',return_value=phase),patch.object(manager,'veritas_nanit_phase',return_value='waiting'):
                for suffix in ('-apply','-rollback'):
                    if suffix in ok:manager.require_current_advanced_action('/dashboard-experience'+suffix)
                    else:
                        with self.assertRaises(manager.BridgeError):manager.require_current_advanced_action('/dashboard-experience'+suffix)
                if phase in ('installed','recovery_required','superseded'):
                    with self.assertRaisesRegex(manager.BridgeError,'first'):manager.require_current_advanced_action('/stabilization-rollback')

    def test_malformed_record_fails_closed(self):
        e.BACKUP.write_text('[]')
        with patch.object(e.assets,'pending',return_value=[]):self.assertEqual(manager.experience_phase(),'recovery_required')

    def test_frontend_goes_last_and_its_failure_restores_everything(self):
        def install(*a,**k):
            self.assertEqual(set(self.scripts),set(e.presets()));self.assertEqual(self.automation,e.awake.config())
            raise ValueError('hash mismatch')
        with self.patched(install={'side_effect':install}),self.assertRaisesRegex(ValueError,'hash mismatch'):
            self.apply(lambda:self.fail('refresh after failure'))
        self.assertEqual(self.scripts,{});self.assertEqual(self.automation,HELPER_ONLY);self.assertEqual(e.record()['status'],'rolled_back')

    def test_external_edits_block_rollback_without_partial_changes(self):
        # An addition alone is an owner edit too.
        key=next(iter(e.presets()));self.assertTrue(e.same_script(e.presets()[key],e.presets()[key]))
        self.assertFalse(e.same_script({**e.presets()[key],'icon':'mdi:television'},e.presets()[key]))
        for key in [*e.presets(),'automation']:
            e.save({'ref':e.REF,'status':'installed','journal':'j','automation':HELPER_ONLY})
            self.scripts=copy.deepcopy(e.presets());self.automation=e.awake.config()
            if key=='automation':self.automation={'alias':'Owner edited'}
            else:self.scripts[key]={'alias':'Owner edited'}
            state=(copy.deepcopy(self.scripts),copy.deepcopy(self.automation))
            with patch.object(e.assets,'restore',side_effect=AssertionError('asset touched')),self.assertRaisesRegex(ValueError,'changed outside'):
                e.restore(None,self.script,self.api)
            self.assertEqual((self.scripts,self.automation),state)

    def test_recovers_own_pending_asset_journal_after_install_raises(self):
        pending=[]
        def broken(*args,**kwargs):
            pending.append('journal');raise ValueError('mid install')
        with self.patched(install={'side_effect':broken},pending={'side_effect':lambda:list(pending)},
                load={'return_value':{'context':{'operation':e.OPERATION},'entries':[{'item':e.ASSET['files'][0]}]}},
                restore={'side_effect':lambda *a:pending.clear()}),self.assertRaisesRegex(ValueError,'mid install'):
            self.apply(lambda:self.fail('refresh after failure'))
        self.assertEqual(e.record()['journal'],'journal');self.assertEqual(e.record()['status'],'rolled_back');self.assertFalse(self.scripts)

    def test_lost_record_after_the_frontend_install_still_restores_it_first(self):
        # The frontend is live but our record could not be written (full disk), or DBM stopped right there.
        for crash in (False,True):
            live=[];pending=[];order=[];self.scripts={};self.automation=copy.deepcopy(HELPER_ONLY)
            if e.BACKUP.exists():e.BACKUP.unlink()
            def install(*a,**k):live.append(1);pending.append('journal');return 'journal'
            def restored(*a):
                self.assertEqual(set(self.scripts),set(e.presets()),'scripts outlive the frontend that calls them')
                live.clear();pending.clear();order.append('frontend')
            save=e.save
            def failing(data):
                if live and data.get('journal') and not order:raise KeyboardInterrupt if crash else OSError('disk full')
                save(data)
            plan=lambda *a:[{**self.entry,'before':e.ASSET['files'][0]['sha256'] if live else e.PRIOR['sha256']}]
            with self.patched(install={'side_effect':install},pending={'side_effect':lambda:list(pending)},plan={'side_effect':plan},
                    load={'return_value':{'context':{'operation':e.OPERATION},'entries':[{'item':e.ASSET['files'][0]}]}},
                    restore={'side_effect':restored}),patch.object(e,'save',failing):
                with self.assertRaises(KeyboardInterrupt if crash else OSError):self.apply(lambda:self.fail('refresh after failure'))
                if crash:
                    self.assertEqual((e.record()['status'],e.record()['journal']),('staging',None));self.assertTrue(live)
                    e.restore(None,self.script,self.api)
            self.assertEqual((order,self.scripts,self.automation,e.record()['status']),(['frontend'],{},HELPER_ONLY,'rolled_back'))

    def test_scripts_are_never_removed_while_the_release_frontend_is_live(self):
        e.save({'ref':e.REF,'status':'staging','journal':None,'automation':HELPER_ONLY})
        self.scripts=copy.deepcopy(e.presets());self.automation=e.awake.config()
        with self.patched(plan={'return_value':[{**self.entry,'before':e.ASSET['files'][0]['sha256']}]}),self.assertRaisesRegex(ValueError,'still live'):
            e.restore(None,self.script,self.api)
        self.assertEqual((self.scripts,self.automation,self.writes()),(e.presets(),e.awake.config(),[]))

    def test_failure_at_every_script_and_at_the_automation_restores_everything(self):
        keys=list(e.presets())
        for bad in keys:
            self.scripts={};self.automation=copy.deepcopy(HELPER_ONLY);real=self.script
            def script(k,method='GET',document=None,bad=bad):
                if k==bad and method=='POST':return None        # accepted, never stored
                return real(k,method,document)
            with self.patched(install={'side_effect':AssertionError('frontend reached')}),patch.object(self,'script',script),self.assertRaisesRegex(ValueError,'script installation did not verify'):self.apply()
            self.assertEqual((self.scripts,self.automation,e.record()['status']),({},HELPER_ONLY,'rolled_back'))
        # Home Assistant stored something else for the automation: not ours to overwrite, so stop and say so.
        api=self.api
        def altered(path,method='GET',document=None,missing=False):
            return api(path,method,{**document,'mode':'queued'} if method=='POST' else document,missing)
        with self.patched(install={'side_effect':AssertionError('frontend reached')}),patch.object(self,'api',altered),self.assertRaisesRegex(ValueError,'rollback requires recovery'):self.apply()
        self.assertEqual(e.record()['status'],'recovery_required');self.assertEqual(self.automation['mode'],'queued')

    def test_original_and_recovery_errors_are_retained(self):
        self.fail_delete=True
        with self.patched(install={'side_effect':ValueError('asset failure')}),self.assertRaisesRegex(ValueError,'rollback requires recovery') as error:self.apply()
        self.assertIsInstance(error.exception.__cause__,ValueError)
        self.assertEqual([e.record()[k] for k in ('status','original_error','recovery_error')],['recovery_required','ValueError','OSError'])

    def phase(self,sha,registered,status=None):
        if status:e.save({'ref':e.REF,'status':status,'journal':'j','automation':HELPER_ONLY})
        entry={'before':sha,'old':registered,'item':e.ASSET['files'][0]}
        with patch.object(e.assets,'pending',return_value=[]),patch.object(e.assets,'plan',return_value=[entry]),patch.object(e.assets,'verify'):
            return e.phase(None,self.script,self.api)

    def test_phases(self):
        new,live=e.ASSET['files'][0],e.PRIOR
        self.assertEqual(self.phase(live['sha256'],e.assets.desired(live)),'new')
        self.assertEqual(self.phase('0'*64,e.assets.desired(live)),'waiting')
        self.assertEqual(self.phase(live['sha256'],{'url':'/local/horus/other.js','type':'module'}),'waiting')
        self.assertEqual(self.phase(new['sha256'],e.assets.desired(new)),'recovery_required','asset without a record')
        self.scripts=copy.deepcopy(e.presets())
        self.assertEqual(self.phase(new['sha256'],e.assets.desired(new),'installed'),'recovery_required','automation missing')
        self.automation=e.awake.config()
        self.assertEqual(self.phase(new['sha256'],e.assets.desired(new),'installed'),'installed')
        self.assertEqual(self.phase('1'*64,None,'installed'),'superseded')
        self.assertEqual(self.phase(live['sha256'],e.assets.desired(live),'rolled_back'),'new')
        self.assertEqual(self.phase(live['sha256'],e.assets.desired(live),'staging'),'recovery_required')

    def test_manager_survives_an_unreachable_script_api(self):
        with patch.object(manager.dashboard_experience_upgrade,'phase',side_effect=manager.BridgeError('unreachable')):
            self.assertEqual(manager.experience_phase(),'waiting')
            e.save({'ref':e.REF,'status':'installed'});self.assertEqual(manager.experience_phase(),'recovery_required')
            e.save({'ref':e.REF,'status':'rolled_back'});self.assertEqual(manager.experience_phase(),'waiting')

    def test_fixed_explicit_shared_scripts(self):
        scripts=e.presets();self.assertEqual(len(scripts),7)
        for key,doc in scripts.items():
            if not key.endswith('_tv_power'):continue
            self.assertEqual(doc['mode'],'restart');self.assertEqual(doc['trace']['stored_traces'],20)
            data=json.dumps(doc)
            for forbidden in ('toggle','homepod','alexa','KEY_POWER"'):self.assertNotIn(forbidden,data)
            for required in ('request_id','last_reported','repeat.index <= 6'):self.assertIn(required,data)

    def test_awake_stop_only_ever_stops_the_hatch(self):
        actions=set()
        def walk(node):
            if isinstance(node,dict):
                if 'action' in node:actions.add((node['action'],json.dumps(node.get('target') or node.get('data'))))
                for v in node.values():walk(v)
            elif isinstance(node,list):
                for v in node:walk(v)
        walk(e.awake.config()['actions'])
        hatch=e.awake.HATCH
        self.assertEqual(actions,{('media_player.media_stop',json.dumps({'entity_id':hatch})),('input_boolean.turn_off',json.dumps({'entity_id':e.awake.HELPER})),
            ('homeassistant.update_entity',json.dumps({'entity_id':[hatch]}))})
        self.assertEqual((e.awake.AUTOMATION_ID,e.awake.NANIT,e.awake.HELPER,hatch),(manager.NURSERY_AWAKE_ID,manager.NURSERY_STATUS,manager.NURSERY_HELPER,manager.NURSERY_HATCH))
        self.assertIn(e.awake.AWAKE_SCRIPT.removeprefix('script.'),manager.preset_scripts())


if __name__=='__main__':
    unittest.main()
