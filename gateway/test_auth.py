import asyncio, hashlib, tempfile, time, unittest
from pathlib import Path
from auth_provider import ACCESS_TTL, REFRESH_TTL, Provider, callback_ok, digest
from mcp.server.auth.provider import TokenError
from mcp.shared.auth import OAuthClientInformationFull

def make_client(cid="client-1"):
    return OAuthClientInformationFull(
        client_id=cid,
        redirect_uris=["https://oauth-redirect.googleusercontent.com/r/example"],
    )

class AuthTests(unittest.TestCase):
    def test_exact_google_callbacks_only(self):
        self.assertTrue(callback_ok("https://oauth-redirect.googleusercontent.com/r/example"))
        for s in ["https://oauth-redirect.googleusercontent.com.evil.test/r/foo","https://oauth-redirect.googleusercontent.com:444/r/foo","https://oauth-redirect.googleusercontent.com/r/../anything","https://oauth-redirect.googleusercontent.com/r/foo?x=y","https://oauth-redirect.googleusercontent.com@evil.test/r/foo","http://oauth-redirect.googleusercontent.com/r/foo"]:
            self.assertFalse(callback_ok(s),s)

    def test_muse_static_and_retired_actor_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            p=Provider(Path(td)/"state.db","https://example.test")
            key1="a"*64; key2="b"*64
            for actor,key in [("muse",key1),("grok-a",key2)]:
                p.put("static",actor,{"digest":hashlib.sha256(key.encode()).hexdigest()})
            self.assertEqual(asyncio.run(p.load_access_token(key1)).subject,"muse")
            p.remove("static","muse")
            self.assertIsNone(asyncio.run(p.load_access_token(key1)))
            self.assertIsNone(asyncio.run(p.load_access_token(key2)))
            self.assertIsNone(asyncio.run(p.load_access_token("x"*64)))

    def test_refresh_token_reused_sequentially_and_extends_ttl(self):
        with tempfile.TemporaryDirectory() as td:
            p=Provider(Path(td)/"state.db","https://example.test")
            client=make_client()
            tok0=p.issue(client.client_id,subject="gemini-web")
            self.assertEqual(tok0.expires_in,ACCESS_TTL)
            self.assertEqual(ACCESS_TTL,86400*7)
            self.assertEqual(REFRESH_TTL,86400*365)

            # Simulate 10 days elapsed on the stored refresh token
            rkey=digest(tok0.refresh_token)
            stored=p.get("refresh",rkey)
            earlier=int(time.time())+REFRESH_TTL-86400*10
            stored["expires_at"]=earlier
            p.put("refresh",rkey,stored)

            async def run():
                rt1=await p.load_refresh_token(client,tok0.refresh_token)
                self.assertIsNotNone(rt1)
                tok1=await p.exchange_refresh_token(client,rt1,rt1.scopes)
                self.assertEqual(tok1.refresh_token,tok0.refresh_token)
                self.assertEqual(tok1.expires_in,ACCESS_TTL)
                self.assertNotEqual(tok1.access_token,tok0.access_token)

                # Retry with the exact same refresh token (e.g. after timeout)
                rt2=await p.load_refresh_token(client,tok0.refresh_token)
                self.assertIsNotNone(rt2)
                tok2=await p.exchange_refresh_token(client,rt2,rt2.scopes)
                self.assertEqual(tok2.refresh_token,tok0.refresh_token)
                self.assertEqual(tok2.expires_in,ACCESS_TTL)
                self.assertIsNotNone(await p.load_access_token(tok2.access_token))

            asyncio.run(run())
            extended=p.get("refresh",rkey)["expires_at"]
            self.assertGreater(extended,earlier+86400*9)

    def test_refresh_token_concurrent_exchange_keeps_recent_access_and_prunes_old(self):
        with tempfile.TemporaryDirectory() as td:
            p=Provider(Path(td)/"state.db","https://example.test")
            client=make_client()
            tok0=p.issue(client.client_id,subject="gemini-web")

            # Age tok0 access token beyond grace window so it should be pruned
            akey0=digest(tok0.access_token)
            a0=p.get("access",akey0)
            a0["expires_at"]=int(time.time())+3600
            p.put("access",akey0,a0)

            async def run():
                rt=await p.load_refresh_token(client,tok0.refresh_token)
                results=await asyncio.gather(
                    p.exchange_refresh_token(client,rt,rt.scopes),
                    p.exchange_refresh_token(client,rt,rt.scopes),
                    p.exchange_refresh_token(client,rt,rt.scopes),
                )
                for tok in results:
                    self.assertEqual(tok.refresh_token,tok0.refresh_token)
                    self.assertEqual(tok.expires_in,ACCESS_TTL)
                    self.assertIsNotNone(await p.load_access_token(tok.access_token))
                self.assertIsNone(await p.load_access_token(tok0.access_token))

            asyncio.run(run())

    def test_revoking_family_rejects_refresh_and_access(self):
        with tempfile.TemporaryDirectory() as td:
            p=Provider(Path(td)/"state.db","https://example.test")
            client=make_client()
            tok0=p.issue(client.client_id,subject="gemini-web")

            async def run():
                rt=await p.load_refresh_token(client,tok0.refresh_token)
                tok1=await p.exchange_refresh_token(client,rt,rt.scopes)
                await p.revoke_token(rt)
                self.assertIsNone(await p.load_access_token(tok0.access_token))
                self.assertIsNone(await p.load_access_token(tok1.access_token))
                self.assertIsNone(await p.load_refresh_token(client,tok0.refresh_token))
                with self.assertRaises(TokenError) as ctx:
                    await p.exchange_refresh_token(client,rt,rt.scopes)
                self.assertEqual(ctx.exception.error,"invalid_grant")

            asyncio.run(run())

if __name__=="__main__": unittest.main()
