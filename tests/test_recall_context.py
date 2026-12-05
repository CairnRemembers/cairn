"""Synthetic safety and generalization checks; no live DB/model/network."""
import hashlib,json,os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'candidate' if (ROOT/'candidate').is_dir() else ROOT.parent))
from cairn import vault,recall_context as rc,retrieve,registry,project_review as pr,garden,triage

class ContextTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='recall-context-');self.addCleanup(self.temp.cleanup)
        env=patch.dict(os.environ,{'USERPROFILE':self.temp.name,'HOME':self.temp.name,'CAIRN_CAPTURE':'0'});env.start();self.addCleanup(env.stop)
        projects=patch.dict(garden.PROJECTS,{},clear=True);projects.start();self.addCleanup(projects.stop)
        self.v=vault.Vault(db_path=Path(self.temp.name)/'test.db');self.addCleanup(self.v.conn.close)
        self.v.conn.executemany('INSERT INTO sessions(id,account,started_at) VALUES(?,?,?)',[(s,a,'2026-10-01T00:00:00Z') for s,a in [('owner','A'),('other','B'),('registry','R'),('project-review','R')]])
        self.shown=[]
        self.v.record_shown=lambda ids,**kw:self.shown.append((ids,kw))
        self.v.query_episodic=lambda query,k,**kw:[dict(r) for r in self.v.conn.execute("SELECT * FROM nodes WHERE status != 'void' ORDER BY id LIMIT ?",(k,))]
        self.node('old','Seed Library original shelves are built.',day=1)
        self.node('rejected','Owner rejected outside pickup boxes.',day=2)
        self.node('new','Seed Library indoor labels are a tested prototype, not deployed.',day=3)
        self.node('homonym','The seed library in another city is unrelated.',day=4)
        self.node('reference-a','Seed Library reference only.',day=1,session='other')
        self.node('reference-b','Seed Library old benchmark.',day=1,session='other')
        self.review()
        self.proposal('seed-library','Seed Library')
        self.v.conn.commit()

    def node(self,nid,text,day=5,tags=None,session='owner',kind='decision'):
        self.v.conn.execute('INSERT INTO nodes(id,session,kind,query,output_preview,episodic_text,timestamp,tags,speaker) VALUES(?,?,?,?,?,?,?,?,?)',
            (nid,session,kind,text,text,text,f'2026-10-{day:02d}T00:00:00+00:00',json.dumps(tags if tags is not None else ['seed-library']),'user'))

    def proposal(self,slug,name,status='proposed',aliases=None,*,suffix='',day=7):
        blob=dict(slug=slug,name=name,status=status,aliases=aliases or [],review={'family':'seed-library'})
        self.node('registry-'+slug+suffix,'REGISTRY\n<registry-json>'+json.dumps(blob)+'</registry-json>',day=day,tags=['registry-row'],session='registry')

    def review(self):
        idx=triage._Index(self.v);fam=triage._families(idx)['seed-library']
        entries=pr.evidence(self.v,['old','rejected','new','homonym','reference-a','reference-b'])
        for e,role in zip(entries,['history','history','member','excluded','reference','reference']):e['disposition']=role
        packet=dict(schema=pr.SCHEMA,family='seed-library',family_signature=hashlib.sha256(pr.canonical(sorted(fam['ids']))).hexdigest(),evidence=entries)
        item={**packet,'reviewer':'fixture-agent','packet_sha256':hashlib.sha256(pr.canonical(packet)).hexdigest()}
        self.node('review',json.dumps(item),day=6,tags=['project-review-row'],session='project-review',kind='procedure')

    def context(self,q='Seed Library state',**scope):return rc.project_context(self.v,q,rc.scope_clause(**scope),as_of=scope.get('as_of'))

    def test_proposed_and_history_are_not_owner_confirmation(self):
        c=self.context();s=rc.render_context(c,4000)
        self.assertIn('PROPOSED',s);self.assertIn('not current truth or owner confirmation',s)
        self.assertIn('[rejected] reviewer disposition=history',s)
        self.assertNotIn('another city',s);self.assertNotIn('registry-seed-library] ',s)

    def test_bare_emerging_topic_does_not_trigger(self):
        self.node('emerging','Astral Garden new idea',tags=['astral-garden'])
        self.assertEqual(self.context('Astral Garden state'),{})

    def test_whole_word_homonyms_and_multiple_projects(self):
        self.assertEqual(self.context('seed libraryish state'),{})
        self.proposal('birch-workshop','Birch Workshop')
        self.assertIn('Ambiguous',self.context('Seed Library versus Birch Workshop')['notice'])

    def test_common_alias_needs_disambiguation(self):
        self.proposal('other-seed','Other Seed',aliases=['work'])
        self.assertIn('Ambiguous',self.context('my work')['notice'])

    def test_passed_project_is_not_active(self):
        self.proposal('seed-library','Seed Library',status='passed',suffix='-passed',day=8)
        self.assertEqual(self.v.conn.execute("SELECT COUNT(*) FROM nodes WHERE id LIKE 'registry-seed-library%'").fetchone()[0],2)
        self.assertEqual(self.context(),{})

    def test_stale_family_detected_without_membership_inference(self):
        self.node('later','Seed Library failed the latest bench check.',day=8)
        c=self.context();self.assertTrue(c['signature_changed']);self.assertEqual(c['new_evidence_count'],1)
        latest=c['chronology'][0];self.assertEqual(latest['row']['id'],'later');self.assertEqual('family-tagged, not reviewed',latest['disposition'])
        self.assertIn('rejected',[e['row']['id'] for e in c['evidence']])

    def test_stale_source_is_fail_closed(self):
        self.v.conn.execute("UPDATE sessions SET account='Changed provenance' WHERE id='owner'")
        self.assertIn('changed since review',self.context()['notice'])

    def test_explicit_scopes_do_not_expose_global_review(self):
        for scope in ({'account':'B'},{'session_id':'other'},{'project':'other'}):
            c=self.context(**scope);s=rc.render_context(c,3000)
            self.assertNotIn('Seed Library',s);self.assertNotIn('fixture-agent',s)
        self.node('private','Secret Seed Library account B',session='other')
        p=retrieve.fetch_pack('Seed Library',vault=self.v,account='B',max_bytes=3000)
        s=retrieve.render_pack(p);self.assertIn('Secret Seed Library',s)
        self.assertNotIn('original shelves',s);self.assertNotIn('fixture-agent',s)

    def test_historical_scope_hides_future_evidence_and_registry(self):
        p=retrieve.fetch_pack('Seed Library',vault=self.v,as_of='2026-10-02T01:00:00Z',max_bytes=3000)
        s=retrieve.render_pack(p);self.assertNotIn('tested prototype',s);self.assertNotIn('PROPOSED',s)
        self.assertIn('rejected outside',s)

    def test_caller_is_not_retrieval_scope_and_receipts_include_context(self):
        p=retrieve.fetch_pack('Seed Library',vault=self.v,session='caller-not-owner',max_bytes=4800)
        self.assertIn('original shelves',retrieve.render_pack(p))
        self.assertEqual(self.shown[-1][1]['session'],'caller-not-owner')
        self.assertTrue(set(p['context_source_ids'])<=set(self.shown[-1][0]))
        self.assertIn('review',p['context_source_ids'])

    def test_unicode_budget_includes_all_headers_and_context(self):
        self.node('unicode','Seed Library 🌱 '+('é界🌱'*500),day=8)
        for cap in (0,40,350,900,2400,4800):
            p=retrieve.fetch_pack('Seed Library 🌱',vault=self.v,max_bytes=cap)
            self.assertLessEqual(len(retrieve.render_pack(p).encode()),cap)
            self.assertLessEqual(len(p['project_context'].encode()),int(cap*.4))

    def test_coordination_remains_available_and_urgent_query_preserves_rank(self):
        self.node('000-relay','PROTOCOL: CAIRN_RELAY_V0_6\nSeed Library repair failed. Must keep held.',tags=['cloud-bridge'])
        p=retrieve.fetch_pack('Seed Library status',vault=self.v,max_bytes=6000)
        self.assertIn('000-relay',[r['id'] for r in p['results']]);self.assertNotEqual(p['results'][0]['id'],'000-relay')
        p=retrieve.fetch_pack('Seed Library repair',vault=self.v,max_bytes=6000)
        self.assertEqual(p['results'][0]['id'],'000-relay')

    def test_fetch_does_not_modify_sources_or_add_relations(self):
        before=list(self.v.conn.iterdump())
        retrieve.fetch_pack('Seed Library state',vault=self.v)
        self.assertEqual(before,list(self.v.conn.iterdump()))

    def test_long_text_mention_cannot_crowd_out_reviewed_member(self):
        self.node('long-mention','Seed Library was mentioned during another project. '+('Unrelated bridge details. '*500),day=9,tags=['bridge'])
        c=self.context();s=rc.render_context(c,2300)
        self.assertIn('Seed Library indoor labels are a tested prototype, not deployed.',s)
        self.assertIn('text mention, not membership',s)
        self.assertLess(s.count('Unrelated bridge details.'),20)
        self.assertLess(s.index('[long-mention]'),s.index('[new] 2026'))

    def test_allowed_mask_applies_before_semantic_and_fallback_limits(self):
        import struct
        del self.v.query_episodic
        self.assertEqual([r['id'] for r in self.v.query_episodic('Seed Library',k=1,allowed_ids={'old'})],['old'])
        vector=struct.pack('384f',1,*([0]*383))
        self.v._embedder=type('Fixed',(),{'dim':384,'encode_one':lambda self,q:vector})()
        self.v.conn.execute('UPDATE nodes SET embedding=?',(vector,))
        self.v.conn.commit()
        self.assertEqual([r['id'] for r in self.v.query_episodic('Seed Library',k=1,allowed_ids={'old'})],['old'])
        with patch.object(self.v,'_query_fast',return_value=None):
            self.assertEqual([r['id'] for r in self.v.query_episodic('Seed Library',k=1,allowed_ids={'old'})],['old'])
        self.assertEqual(self.v.query_episodic('Seed Library',k=1,allowed_ids=set()),[])

    def test_mcp_default_calibration_preserves_explicit_small_budget(self):
        from cairn import mcp_server as m
        with patch.object(m,'_vault',return_value=self.v),patch.object(m,'_session',return_value='caller'):
            default=m._tool_fetch({'query':'Seed Library'})
            small=m._tool_fetch({'query':'Seed Library','budget_tokens':100})
        self.assertLessEqual(len(default.encode()),10000)
        self.assertLessEqual(len(small.encode()),400)
        self.assertGreater(len(default.encode()),len(small.encode()))
        self.assertEqual(retrieve.fetch_pack('Seed Library',vault=self.v)['budget_bytes'],10000)
        schema=next(t for t in m.TOOLS if t['name']=='cairn_fetch')
        self.assertEqual(schema['inputSchema']['properties']['budget_tokens']['default'],2500)

    def test_fallback_scope_beyond_sqlite_variable_limit(self):
        import sqlite3,struct
        del self.v.query_episodic
        self.v.conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER,32766)
        allowed=['old']+['absent-'+str(i) for i in range(33000)]
        self.assertEqual([r['id'] for r in self.v.query_episodic('Seed Library',k=1,allowed_ids=allowed)],['old'])
        vector=struct.pack('384f',1,*([0]*383))
        self.v._embedder=type('Fixed',(),{'dim':384,'encode_one':lambda self,q:vector})()
        self.v.conn.execute('UPDATE nodes SET embedding=?',(vector,));self.v.conn.commit()
        with patch.object(self.v,'_query_fast',return_value=None):
            self.assertEqual([r['id'] for r in self.v.query_episodic('Seed Library',k=1,allowed_ids=allowed)],['old'])

if __name__=='__main__':unittest.main(verbosity=2)
