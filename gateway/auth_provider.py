import hashlib, json, logging, re, secrets, sqlite3, time
from contextlib import closing
from mcp.server.auth.provider import (AccessToken, RefreshToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RegistrationError, TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

# The official Google Connected Apps callback patterns, without URL normalisation.
PATTERN=re.compile(r'https://oauth-redirect(?:-sandbox|-test)?\.googleusercontent\.com/[ra]/[A-Za-z0-9_-]{1,512}')
SCOPE='ov-cloud'
ACTORS=('muse',)
# In active service through OAuth (no static key). Never treat its grants as retired leftovers.
OAUTH_ACTORS=('gemini-web',)
ACCESS_TTL=86400*7
REFRESH_TTL=86400*365
ACCESS_GRACE=300
MAX_FAMILY_ACCESS=5
logger=logging.getLogger('cloudov')

def callback_actor(uri):
    if PATTERN.fullmatch(uri): return 'gemini-web'
    return None

def callback_ok(uri):
    return callback_actor(uri) is not None

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def rnd():
    return secrets.token_urlsafe(32)

class Provider:
    def __init__(self,path,base):
        self.path=path
        self.base=base.rstrip('/')
        self.resource=self.base+'/cloud-ov/mcp'
        with closing(self.db()) as db:
            db.execute('CREATE TABLE IF NOT EXISTS state (kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY (kind,id))')
            db.commit()

    def db(self):
        return sqlite3.connect(self.path,timeout=5)

    def put(self,kind,key,body):
        with closing(self.db()) as db:
            db.execute('INSERT OR REPLACE INTO state VALUES (?,?,?)',(kind,key,json.dumps(body)))
            db.commit()

    def get(self,kind,key):
        with closing(self.db()) as db:
            row=db.execute('SELECT body FROM state WHERE kind=? AND id=?',(kind,key)).fetchone()
        return json.loads(row[0]) if row else None

    def remove(self,kind,key):
        with closing(self.db()) as db:
            row=db.execute('DELETE FROM state WHERE kind=? AND id=? RETURNING body',(kind,key)).fetchone()
            db.commit()
        return json.loads(row[0]) if row else None

    async def get_client(self,client_id):
        data=self.get('client',client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self,client_info):
        actors={callback_actor(str(u)) for u in client_info.redirect_uris or []}
        if len(actors)!=1 or None in actors:
            raise RegistrationError('invalid_redirect_uri','Only registered platform callback addresses from one platform are allowed')
        with closing(self.db()) as db:
            db.execute('BEGIN IMMEDIATE')
            # Bound storage; the operator enables DCR for a short enrolment window.
            enabled=db.execute("SELECT body FROM state WHERE kind='control' AND id='enrol' ").fetchone()
            if not enabled or json.loads(enabled[0])['until']<time.time() or db.execute("SELECT count(*) FROM state WHERE kind='client'").fetchone()[0]>=48:
                raise RegistrationError('invalid_client_metadata','Enrolment is closed')
            db.execute('INSERT INTO state VALUES (?,?,?)',('client',client_info.client_id,client_info.model_dump_json()))
            db.commit()

    async def authorize(self,client,params):
        if not callback_ok(str(params.redirect_uri)) or str(params.resource or self.resource)!=self.resource:
            raise AuthorizeError('invalid_request','Invalid callback or resource')
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}',params.code_challenge):
            raise AuthorizeError('invalid_request','S256 PKCE required')
        # Only a short local enrolment window can create consent transactions.
        enabled=self.get('control','enrol') or {}
        if enabled.get('until',0)<time.time():
            raise AuthorizeError('access_denied','Enrolment is closed')
        nonce=rnd()
        self.put('pending',digest(nonce),{'client':client.client_id,'params':params.model_dump(mode='json'),'expires':time.time()+300,'ref':secrets.token_hex(8)})
        return self.base+'/cloud-ov/consent/'+nonce

    def finish(self,nonce,cookie):
        key=digest(nonce)
        pending=self.get('pending',key)
        if not pending or pending['expires']<time.time() or not cookie or not secrets.compare_digest(pending.get('browser',''),digest(cookie)):
            return None
        with closing(self.db()) as db:
            db.execute('BEGIN IMMEDIATE')
            item=db.execute("SELECT body FROM state WHERE kind='pending' AND id=?",(key,)).fetchone()
            if not item or not json.loads(item[0]).get('approved'):
                return None
            db.execute("DELETE FROM state WHERE kind='pending' AND id=?",(key,))
            db.commit()
        p=AuthorizationParams.model_validate(pending['params'])
        code=rnd()
        subject=callback_actor(str(p.redirect_uri))
        if subject is None: return None
        item=AuthorizationCode(code=code,client_id=pending['client'],scopes=[SCOPE],expires_at=time.time()+120,code_challenge=p.code_challenge,redirect_uri=p.redirect_uri,redirect_uri_provided_explicitly=p.redirect_uri_provided_explicitly,resource=self.resource,subject=subject)
        self.put('code',digest(code),item.model_dump(mode='json',exclude={'code'}))
        return construct_redirect_uri(str(p.redirect_uri),code=code,state=p.state)

    async def load_authorization_code(self,client,authorization_code):
        data=self.get('code',digest(authorization_code))
        if data and data.get('subject')=='gemini-web' and data['client_id']==client.client_id and data['expires_at']>time.time():
            return AuthorizationCode(code=authorization_code,**data)

    def issue(self,client_id,family=None,subject='gemini-web',refresh_token=None):
        now=int(time.time())
        a=rnd()
        r=refresh_token or rnd()
        new_family=family is None
        family=family or rnd()
        meta={'client_id':client_id,'scopes':[SCOPE],'resource':self.resource,'subject':subject}
        with closing(self.db()) as db:
            db.execute('BEGIN IMMEDIATE')
            if new_family:
                db.execute('INSERT INTO state VALUES (?,?,?)',('family',family,'{}'))
            elif not db.execute("SELECT 1 FROM state WHERE kind='family' AND id=?",(family,)).fetchone():
                raise TokenError('invalid_grant','Token family revoked')
            else:
                recent=[]
                grace_cutoff=now+ACCESS_TTL-ACCESS_GRACE
                for key,body in db.execute("SELECT id, body FROM state WHERE kind='access'").fetchall():
                    item=json.loads(body)
                    if item.get('family')!=family:
                        continue
                    exp=item.get('expires_at',0)
                    if exp<=now or exp<grace_cutoff:
                        db.execute("DELETE FROM state WHERE kind='access' AND id=?",(key,))
                    else:
                        recent.append((exp,key))
                recent.sort(reverse=True)
                for _,key in recent[MAX_FAMILY_ACCESS-1:]:
                    db.execute("DELETE FROM state WHERE kind='access' AND id=?",(key,))
            db.executemany('INSERT OR REPLACE INTO state VALUES (?,?,?)',[(kind,digest(token),json.dumps(dict(meta,expires_at=now+ttl,family=family))) for kind,token,ttl in [('access',a,ACCESS_TTL),('refresh',r,REFRESH_TTL)]])
            db.commit()
        return OAuthToken(access_token=a,refresh_token=r,expires_in=ACCESS_TTL,scope=SCOPE)

    async def exchange_authorization_code(self,client,authorization_code):
        old=self.remove('code',digest(authorization_code.code))
        if not old or old['client_id']!=client.client_id or old['expires_at']<=time.time():
            raise TokenError('invalid_grant','Code expired or used')
        tok=self.issue(client.client_id,subject=old['subject'])
        logger.info('oauth code exchanged subject=%s expires_in=%d',old['subject'],ACCESS_TTL)
        return tok

    async def load_refresh_token(self,client,refresh_token):
        d=self.get('refresh',digest(refresh_token))
        if d and d.get('subject')=='gemini-web' and d['client_id']==client.client_id and d['expires_at']>time.time() and self.get('family',d['family']) is not None:
            return RefreshToken(token=refresh_token,**{k:v for k,v in d.items() if k!='family'})
        logger.warning('oauth refresh load rejected client=%s',client.client_id[:8])

    async def exchange_refresh_token(self,client,refresh_token,scopes):
        d=self.get('refresh',digest(refresh_token.token))
        if not d or d['client_id']!=client.client_id or d['expires_at']<=time.time() or self.get('family',d['family']) is None:
            logger.warning('oauth refresh rejected client=%s reason=invalid_grant',client.client_id[:8])
            raise TokenError('invalid_grant','Refresh token expired, revoked or used')
        tok=self.issue(client.client_id,d['family'],subject=d['subject'],refresh_token=refresh_token.token)
        logger.info('oauth refresh ok subject=%s family=%s expires_in=%d',d['subject'],d['family'][:8],ACCESS_TTL)
        return tok

    async def load_access_token(self,token):
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}',token):
            return None
        h=digest(token)
        for actor in ACTORS:
            s=self.get('static',actor)
            if s and secrets.compare_digest(h,s['digest']):
                return AccessToken(token=token,client_id=actor,scopes=[SCOPE],subject=actor,resource=self.resource)
        d=self.get('access',h)
        if d and d.get('subject')=='gemini-web' and d['expires_at']>time.time() and self.get('family',d['family']) is not None:
            return AccessToken(token=token,**{k:v for k,v in d.items() if k!='family'})

    async def revoke_token(self,token):
        h=digest(token.token)
        d=self.get('access',h) or self.get('refresh',h)
        if d:
            self.remove('family',d['family'])
