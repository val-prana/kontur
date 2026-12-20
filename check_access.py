"""Проверки реального HTTP и правил доступа. Используют временную базу."""
import http.client
import json
import secrets
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from server import PortalServer, connect, initialize


class PortalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.db=Path(cls.tmp.name)/'portal.sqlite3'
        cls.password=secrets.token_urlsafe(18)
        initialize(cls.db,cls.password)
        cls.start_server()

    @classmethod
    def start_server(cls):
        cls.http=PortalServer(('127.0.0.1',0),cls.db,Path(__file__).parent/'web')
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown();cls.http.server_close();cls.thread.join();cls.tmp.cleanup()

    def setUp(self):
        with connect(self.db) as con:
            con.execute('DELETE FROM attempts')
        self.a=self.login('client-a');self.b=self.login('client-b');self.operator=self.login('operator')

    def call(self,path,body=None,cookie=None,origin=True,raw=None,method=None,host=None):
        h={'Host':host or self.http.authority}
        if origin:h['Origin']=self.http.origin
        if cookie:h['Cookie']=cookie
        if body is not None or raw is not None:h['Content-Type']='application/json'
        payload=raw if raw is not None else json.dumps(body,ensure_ascii=False).encode() if body is not None else None
        client=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=10)
        client.request(method or ('POST' if payload is not None else 'GET'),path,body=payload,headers=h)
        response=client.getresponse();text=response.read();headers=dict(response.getheaders());status=response.status;client.close()
        data=json.loads(text) if headers.get('Content-Type','').startswith('application/json') else text.decode()
        return status,data,headers

    def login(self,name):
        status,data,h=self.call('/api/login',{'login':name,'password':self.password})
        self.assertEqual(status,200)
        return h['Set-Cookie'].split(';')[0]

    def create(self,**overrides):
        status,data,_=self.call('/api/requests',{'title':'Учебная заявка','body':'Вымышленное описание новой задачи.',**overrides},self.a)
        self.assertEqual(status,201);return data['id']

    def test_anonymous_blocked(self):
        for path in ['/api/me','/api/requests','/api/requests/1']:
            self.assertEqual(self.call(path)[0],401)
        self.assertEqual(self.call('/api/requests',{'title':'Запрос','body':'Новая учебная заявка.'})[0],401)

    def test_login_and_cookie(self):
        status,data,h=self.call('/api/login',{'login':'client-a','password':self.password})
        self.assertEqual(status,200);self.assertEqual(data['user']['role'],'client')
        self.assertIn('HttpOnly',h['Set-Cookie']);self.assertIn('SameSite=Strict',h['Set-Cookie'])
        self.assertNotIn('password',json.dumps(data))
        self.assertEqual(self.call('/api/login',{'login':'missing','password':self.password})[0],401)
        self.assertEqual(self.call('/api/login',{'login':'client-a','password':'incorrect-training-input'})[0],401)

    def test_sql_injection_login(self):
        self.assertEqual(self.call('/api/login',{'login':"' OR 1=1 --",'password':self.password})[0],401)

    def test_owner_and_lists(self):
        rid=self.create()
        for cookie,seen in [(self.a,True),(self.b,False),(self.operator,True)]:
            status,data,_=self.call('/api/requests?user_id=1',cookie=cookie)
            self.assertEqual(status,200);self.assertEqual(rid in [r['id'] for r in data['requests']],seen)
        self.assertEqual(self.call(f'/api/requests/{rid}',cookie=self.a)[0],200)
        self.assertEqual(self.call(f'/api/requests/{rid}',cookie=self.b)[0],404)
        self.assertEqual(self.call('/api/requests/999999',cookie=self.b)[1],self.call(f'/api/requests/{rid}',cookie=self.b)[1])

    def test_cannot_forge_owner_or_role(self):
        for extra in [{'user_id':2},{'role':'operator'},{'status':'done'}]:
            self.assertEqual(self.call('/api/requests',{'title':'Тест','body':'Вымышленная учебная заявка.',**extra},self.a)[0],400)

    def test_boundaries(self):
        rid=self.create(title='а'*80,body='б'*2000)
        self.assertEqual(self.call(f'/api/requests/{rid}',cookie=self.a)[1]['request']['title'],'а'*80)
        for title,body in [('  ','Текст длиной больше десяти.'),('аа','Текст длиной больше десяти.'),('а'*81,'Описание для проверки'),('Тема',' '),('Тема','а'*9),('Тема','а'*2001),([], 'Учебное описание.')]:
            self.assertEqual(self.call('/api/requests',{'title':title,'body':body},self.a)[0],400)
        self.create(title=' абв ',body='  абвгдежзик  ')

    def test_messages_ownership_and_author(self):
        rid=self.create()
        self.assertEqual(self.call(f'/api/requests/{rid}/messages',{'text':'Чужое сообщение'},self.b)[0],404)
        self.assertEqual(self.call(f'/api/requests/{rid}/messages',{'text':'Ответ оператора'},self.operator)[0],201)
        self.assertEqual(self.call(f'/api/requests/{rid}/messages',{'text':'  Уточнение клиента  '},self.a)[0],201)
        data=self.call(f'/api/requests/{rid}',cookie=self.a)[1]
        self.assertEqual([m['author_role'] for m in data['messages']],['operator','client'])
        self.assertEqual(data['messages'][-1]['text'],'Уточнение клиента')
        self.assertEqual(self.call(f'/api/requests/{rid}/messages',{'text':'Текст','author_id':3},self.a)[0],400)

    def test_message_limits_and_xss_literal(self):
        rid=self.create()
        for text in ['', '  ', 'а'*1001, 5]:
            self.assertEqual(self.call(f'/api/requests/{rid}/messages',{'text':text},self.a)[0],400)
        for text in ['а','б'*1000,'<img src=x onerror=alert(1)>']:
            self.assertEqual(self.call(f'/api/requests/{rid}/messages',{'text':text},self.a)[0],201)
        self.assertEqual(self.call(f'/api/requests/{rid}',cookie=self.a)[1]['messages'][-1]['text'],'<img src=x onerror=alert(1)>')

    def test_status_server_restriction(self):
        rid=self.create()
        for cookie,status in [(self.a,403),(self.b,404)]:
            self.assertEqual(self.call(f'/api/requests/{rid}/status',{'status':'in_progress'},cookie)[0],status)
        self.assertEqual(self.call(f'/api/requests/{rid}/status',{'status':'done'},self.operator)[0],409)
        self.assertEqual(self.call(f'/api/requests/{rid}/status',{'status':[]},self.operator)[0],400)
        for value in ['in_progress','done']:
            self.assertEqual(self.call(f'/api/requests/{rid}/status',{'status':value},self.operator)[0],200)
        data=self.call(f'/api/requests/{rid}',cookie=self.a)[1]
        self.assertEqual([h['status'] for h in data['history']],['new','in_progress','done'])
        self.assertEqual(self.call(f'/api/requests/{rid}/messages',{'text':'Позднее уточнение'},self.a)[0],409)
        self.assertEqual(self.call(f'/api/requests/{rid}/status',{'status':'new'},self.operator)[0],409)

    def test_logout_revokes_session(self):
        self.assertEqual(self.call('/api/logout',{},self.a)[0],200)
        self.assertEqual(self.call('/api/me',cookie=self.a)[0],401)
        self.assertEqual(self.call('/api/me',cookie=self.b)[0],200)

    def test_expired_session(self):
        with connect(self.db) as con:con.execute('UPDATE sessions SET expires=? WHERE user_id=1',(int(time.time())-1,))
        self.assertEqual(self.call('/api/me',cookie=self.a)[0],401)

    def test_origin_and_host(self):
        self.assertEqual(self.call('/api/requests',{'title':'Тест','body':'Учебное описание'},self.a,origin=False)[0],403)
        self.assertEqual(self.call('/api/health',host='evil.example')[0],403)

    def test_private_files_and_invalid_json(self):
        for path in ['/server.py','/.env','/runtime/portal.sqlite3','/../server.py','/%2e%2e/server.py']:
            self.assertEqual(self.call(path)[0],404)
        self.assertEqual(self.call('/api/login',raw=b'{broken')[0],400)
        self.assertEqual(self.call('/api/login',raw=b'[]')[0],400)
        self.assertEqual(self.call('/api/login',raw=b'x'*17000)[0],413)
        self.assertEqual(self.call('/api/requests',cookie=self.a,method='DELETE')[0],405)

    def test_login_rate_limit(self):
        for _ in range(9):self.assertEqual(self.call('/api/login',{'login':'missing','password':self.password})[0],401)
        self.assertEqual(self.call('/api/login',{'login':'client-a','password':self.password})[0],429)

    def test_restart_preserves_data_and_session(self):
        rid=self.create()
        self.http.shutdown();self.http.server_close();self.thread.join()
        type(self).start_server()
        self.assertEqual(self.call(f'/api/requests/{rid}',cookie=self.a)[0],200)
        self.assertEqual(self.call('/api/me',cookie=self.a)[0],200)

    def test_duplicate_init_keeps_data(self):
        with self.assertRaises(ValueError):initialize(self.db,secrets.token_urlsafe(15))
        self.assertEqual(self.call('/api/me',cookie=self.a)[0],200)


if __name__=='__main__':unittest.main(verbosity=2)
