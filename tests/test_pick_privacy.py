"""Verify the Thursday release with disposable data, no live writes."""
from datetime import datetime
import json
import os
import tempfile
import unittest

import bcrypt

MODULE_DB = tempfile.TemporaryDirectory()
os.environ['DATA_DIR'] = MODULE_DB.name
os.environ['RUN_COLLECTOR'] = '0'
os.environ['SECURE_COOKIES'] = '0'

from portal.server import create_app, picks_reveal_at


def ts(s):
    return datetime.fromisoformat(s).timestamp()


RID = '2026-REG-14'
A = 'qa-open-game'
B = 'qa-later-game'
OPEN = '2026-12-08T00:00:00-06:00'
CLOSE = '2026-12-10T18:00:00-06:00'
REVEAL = '2026-12-10T19:30:00-06:00'


class PickPrivacyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = ts('2026-12-10T17:00:00-06:00')
        self.app = create_app({'DATA_DIR': self.temp.name, 'SECURE_COOKIES': False, 'NOW': lambda: self.now})
        ph = bcrypt.hashpw(b'Test-only-Quiniela-1234', bcrypt.gensalt(rounds=4)).decode()
        with self.app.qf['db']() as db:
            db.executemany("""INSERT INTO users(id,username,name,aliases,password_hash,role,must_change,active,created_at)
               VALUES(?,?,?,'[]',?, 'participant',0,1,?)""",
               [('tester-a','tester-a','Persona A',ph,OPEN),('tester-b','tester-b','Persona B',ph,OPEN),
                ('tester-c','tester-c','Persona C',ph,OPEN)])
            assert len({r[0] for r in db.execute("SELECT id FROM users WHERE id LIKE 'tester-%'")}) == 3
            db.execute("INSERT OR IGNORE INTO rounds(id,season,phase,week,fee,created_at) VALUES(?,2026,'REG',14,0,?)",(RID,OPEN))
            db.execute("DELETE FROM games WHERE round_id=?",(RID,))
            for g,away,home,date in [(A,'MIN','NE','2026-12-11T01:15:00+00:00'), (B,'KC','CIN','2026-12-13T18:00:00+00:00')]:
                db.execute("""INSERT INTO games(id,round_id,away,home,start,venue,neutral,status,away_score,home_score,payload,checked_at)
                   VALUES(?,?,?,?,?,'Campo de prueba',0,'scheduled',NULL,NULL,'{}',?)""",(g,RID,away,home,date,OPEN))
            db.executemany("INSERT INTO picks VALUES(?,?,?,?)", [('tester-a', A, 'NE', OPEN),('tester-a', B, 'KC', OPEN),('tester-b', A, 'MIN', OPEN)])
            self.app.qf['cache_set'](db,'round_deadline:'+RID,CLOSE)
            self.app.qf['record'](db,self.app.qf['state'](db,RID))
        self.a, self.b, self.c = (self.login(f'tester-{key}') for key in 'abc')

    def login(self, username):
        c=self.app.test_client()
        r=c.post('/api/login',json={'username':username,'password':'Test-only-Quiniela-1234'})
        self.assertEqual(r.status_code,200,r.json)
        return c

    def read(self, c):
        r=c.get('/api/state?round='+RID)
        self.assertEqual(r.status_code,200,r.json)
        self.assertIn('no-store', r.headers['Cache-Control'])
        return r.json

    def verify_sealed(self, c, own_id, own_picks):
        payload=self.read(c)
        self.assertTrue(payload['data']['picksHidden'])
        people={p['id']:p for p in payload['data']['participants']}
        self.assertEqual(people['tester-a']['submissionStatus'],'registered')
        self.assertEqual(people['tester-b']['submissionStatus'],'partial')
        self.assertEqual(people['tester-c']['submissionStatus'],'pending')
        for uid in ('tester-a','tester-b','tester-c'):
            self.assertEqual(people[uid]['choices'], own_picks if uid==own_id else {})
        self.assertEqual(payload['history']['events'],[])
        return payload

    def test_exact_reveal_and_own_choices(self):
        first=self.verify_sealed(self.a,'tester-a',{A:'NE',B:'KC'})
        self.assertEqual(ts(first['data']['picksRevealAt']),ts(REVEAL))
        self.assertEqual(ts(first['data']['deadline']),ts(CLOSE))
        self.verify_sealed(self.b,'tester-b',{A:'MIN'})
        self.now=ts('2026-12-10T19:29:59-06:00')
        self.verify_sealed(self.c,'tester-c',{})
        self.now=ts(REVEAL)
        open_=self.read(self.c)
        self.assertFalse(open_['data']['picksHidden'])
        self.assertEqual(next(p for p in open_['data']['participants'] if p['id']=='tester-a')['choices'],{A:'NE',B:'KC'})

    def test_no_inference_from_live_history_or_final_scores(self):
        self.now=ts('2026-12-10T19:25:00-06:00')
        with self.app.qf['db']() as db:
            db.execute("UPDATE games SET status='final', away_score=3, home_score=7 WHERE id=?",(A,))
            self.app.qf['record'](db,self.app.qf['state'](db,RID))
        payload=self.verify_sealed(self.b,'tester-b',{A:'MIN'})
        self.assertNotIn('tester-a',{p['id'] for p in payload['historicalScores']})
        self.now=ts(REVEAL)
        self.assertIn('tester-a',{p['id'] for p in self.read(self.b)['historicalScores']})

    def test_extended_player_remains_blind_while_they_can_edit(self):
        with self.app.qf['db']() as db:
            self.app.qf['cache_set'](db,'capture_extension:'+RID+':tester-b',{
              'userId':'tester-b','id':'test-authorized-extension','roundId':RID,'authorizedBy':'luis',
              'authorizedAt':'2026-12-10T19:00:00-06:00','deadline':'2026-12-10T20:00:00-06:00','initialClosedGames':[]})
        self.now=ts(REVEAL)
        self.assertFalse(self.read(self.a)['data']['picksHidden'])
        extended=self.verify_sealed(self.b,'tester-b',{A:'MIN'})
        self.assertEqual(ts(extended['data']['picksRevealAt']),ts('2026-12-10T20:00:00-06:00'))
        self.now=ts('2026-12-10T20:00:00-06:00')
        self.assertFalse(self.read(self.b)['data']['picksHidden'])

    def test_general_late_closing_extends_reveal(self):
        self.now=ts(REVEAL)
        deadline='2026-12-10T19:40:00-06:00'
        with self.app.qf['db']() as db:self.app.qf['cache_set'](db,'round_deadline:'+RID,deadline)
        body=self.verify_sealed(self.a,'tester-a',{A:'NE',B:'KC'})
        self.assertEqual(ts(body['data']['picksRevealAt']),ts(deadline))

    def test_window_helper_historic_or_missing(self):
        self.assertIsNone(picks_reveal_at({'opensAt':OPEN,'deadline':None}))
        self.assertEqual(picks_reveal_at({'opensAt':None,'deadline':CLOSE}),ts(CLOSE))


if __name__=='__main__':
    unittest.main()
