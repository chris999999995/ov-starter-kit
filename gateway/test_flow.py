import base64, hashlib, logging, tempfile, time, unittest
from pathlib import Path
from unittest.mock import call, patch
from urllib.parse import urlsplit, parse_qs
from starlette.testclient import TestClient
import gateway
from auth_provider import digest

logging.getLogger('httpx').setLevel(logging.WARNING)

class OAuthFlowTest(unittest.TestCase):
    def test_registered_google_callback_then_authenticated_ov_read(self):
        with tempfile.TemporaryDirectory() as td:
            # Keep the OAuth and MCP stack real, isolate the external OV process.
            self.enterContext(patch.object(gateway, "MANIFEST", Path(td) / "manifest.json"))
            read = self.enterContext(patch.object(gateway, "ov", return_value="Example workspace rules"))
            p=gateway.Provider(Path(td)/'state.db',gateway.BASE)
            p.put('control','enrol',{'until':time.time()+90})
            callback='https://oauth-redirect.googleusercontent.com/r/local-smoke'
            verifier='V'*48
            challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            with TestClient(gateway.build(p),base_url=gateway.BASE) as c:
                r=c.post('/register',json={'redirect_uris':[callback],'token_endpoint_auth_method':'client_secret_post','grant_types':['authorization_code','refresh_token'],'response_types':['code']})
                self.assertEqual(r.status_code,201)
                registration=r.json()
                a=c.get('/authorize',params={'client_id':registration['client_id'],'response_type':'code','redirect_uri':callback,'code_challenge_method':'S256','code_challenge':challenge,'state':'smoke'},follow_redirects=False)
                self.assertEqual(a.status_code,302)
                consent=a.headers['location']; nonce=consent.rsplit('/',1)[-1]
                page=c.get(consent); self.assertEqual(page.status_code,200)
                completion='/cloud-ov/continue/'+nonce
                self.assertIn(completion,page.text)
                key=digest(nonce); request=p.get('pending',key)
                request['approved']=True; p.put('pending',key,request)
                self.assertEqual(c.get(completion,follow_redirects=False).status_code,403)
                b=c.get(completion,headers={'sec-fetch-site':'same-origin'},follow_redirects=False)
                self.assertEqual(b.status_code,302)
                url=urlsplit(b.headers['location']); self.assertEqual(url.hostname,'oauth-redirect.googleusercontent.com')
                query=parse_qs(url.query); self.assertEqual(query['state'],['smoke'])
                t=c.post('/token',data={'grant_type':'authorization_code','client_id':registration['client_id'],'client_secret':registration['client_secret'],'code':query['code'][0],'code_verifier':verifier,'redirect_uri':callback})
                self.assertEqual(t.status_code,200)
                h={'Authorization':'Bearer '+t.json()['access_token'],'Accept':'application/json, text/event-stream'}
                result=c.post('/cloud-ov/mcp',headers=h,json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'get_context','arguments':{'key':'rules'}}})
                self.assertEqual(result.status_code,200)
                self.assertNotIn('error',result.json())
                self.assertFalse(result.json()['result'].get('isError'))
                self.assertIn('Example workspace rules',result.text)
                self.assertEqual(t.json()['expires_in'],86400*7)
                rt=t.json()['refresh_token']
                r1=c.post('/token',data={'grant_type':'refresh_token','client_id':registration['client_id'],'client_secret':registration['client_secret'],'refresh_token':rt})
                self.assertEqual(r1.status_code,200)
                self.assertEqual(r1.json()['refresh_token'],rt)
                self.assertEqual(r1.json()['expires_in'],86400*7)
                r2=c.post('/token',data={'grant_type':'refresh_token','client_id':registration['client_id'],'client_secret':registration['client_secret'],'refresh_token':rt})
                self.assertEqual(r2.status_code,200)
                self.assertEqual(r2.json()['refresh_token'],rt)
                h2={'Authorization':'Bearer '+r2.json()['access_token'],'Accept':'application/json, text/event-stream'}
                res2=c.post('/cloud-ov/mcp',headers=h2,json={'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'get_context','arguments':{'key':'rules'}}})
                self.assertEqual(res2.status_code,200)
                self.assertFalse(res2.json()['result'].get('isError'))
                self.assertIn("Example workspace rules", res2.text)
                self.assertEqual(read.call_args_list, [call("read", gateway.RULE)] * 2)

if __name__=='__main__': unittest.main()
