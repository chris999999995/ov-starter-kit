import asyncio, tempfile, time, unittest
from pathlib import Path
from auth_provider import Provider, callback_actor
from mcp.shared.auth import OAuthClientInformationFull

class OAuthCallbacksTest(unittest.TestCase):
    def test_retired_callbacks_cannot_register(self):
        a='https://www.cursor.com/agents/mcp/oauth/callback'
        b='cursor://anysphere.cursor-mcp/oauth/callback'
        c='http://localhost:8787/callback'
        for uri in (a,b,c): self.assertIsNone(callback_actor(uri))
        self.assertIsNone(callback_actor(a+'?redirect=https://example.test'))
        g='https://oauth-redirect.googleusercontent.com/r/synthetic'
        self.assertEqual(callback_actor(g),'gemini-web')
        def make(cid,uris):
            return OAuthClientInformationFull(client_id=cid,redirect_uris=uris,token_endpoint_auth_method='none')
        with tempfile.TemporaryDirectory() as t:
            p=Provider(Path(t)/'db','https://example.test')
            p.put('control','enrol',{'until':time.time()+60})
            with self.assertRaises(Exception): asyncio.run(p.register_client(make('one',[a,b,c])))
            with self.assertRaises(Exception): asyncio.run(p.register_client(make('mixed',[a,g])))
            client=make('google',[g])
            asyncio.run(p.register_client(client))
            retired=p.issue('google',subject='grok-a')
            self.assertIsNone(asyncio.run(p.load_access_token(retired.access_token)))
            self.assertIsNone(asyncio.run(p.load_refresh_token(client,retired.refresh_token)))
            google=p.issue('google')
            self.assertEqual(asyncio.run(p.load_access_token(google.access_token)).subject,'gemini-web')

if __name__=='__main__': unittest.main()
