#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Feed Chef audit privacy: what a log may hold, and Clear Audit Logs.

Display-free. `redact` hides the value of a token, a secret or an
authorization header however it is written (JSON, single quotes, Basic,
Bearer, Digest, a URL query); and Clear Audit Logs is final: a logger made
before it never writes again (flush, the writer job, persist), a logger made
after it does, and a file that cannot be deleted is reported.
"""

import os
import sys
import tempfile
import time

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, finish
from feedchefaudit import fuzz
from src.feedchef import audit as auditmod
from src.feedchef import decisionlog as logmod
from src.feedchef import health as healthmod, history

TMP = tempfile.mkdtemp(prefix='feedchef-audit-privacy-')


def fresh_logs(name):
    root = os.path.join(TMP, name)
    logmod.set_root(root)
    return root


def persist(recipe_id, cook_id, account_key=None):
    rec = auditmod.Recorder(fuzz.default_recipe(recipe_id), cook_id=cook_id)
    logmod.FeedDecisionLogger(recipe_id, rec, cook_id,
                              account_key=account_key).persist()


# redaction: a quoted key, a quoted value, any scheme, a URL query.
for label, text, secret in (
        ('JSON double-quoted', '{"access_token":"SECRET1"}', 'SECRET1'),
        ('JSON with a space in the value', '{"token": "SEC RET2"}', 'RET2'),
        ('single-quoted', "{'refresh_token': 'SECRET3'}", 'SECRET3'),
        ('escaped quotes in a string',
         '{\\"access_token\\":\\"SECRET4\\"}', 'SECRET4'),
        ('Basic', 'Authorization: Basic SECRET5', 'SECRET5'),
        ('Bearer', 'Authorization: Bearer SECRET6', 'SECRET6'),
        ('Authorization in JSON', '{"Authorization":"Bearer SECRET7"}',
         'SECRET7'),
        ('Digest in JSON', '{"Authorization":"Digest username=x, '
         'response=DIGEST11"}', 'DIGEST11'),
        ('Digest header', 'authorization: Digest username="x", '
         'response="DIGEST12"', 'DIGEST12'),
        ('bare bearer', 'sent bearer SECRET8 twice', 'SECRET8'),
        ('password pair', 'password=SECRET9&x=1', 'SECRET9'),
        ('URL query', 'GET https://h.example/a?access_token=SECRET10&b=2',
         'SECRET10')):
    out = auditmod.redact(text)
    check('redact %s: %r' % (label, out), secret not in out)
for label, text, secret in (
        ('URL userinfo', 'GET https://user:SECRET20@host/api', 'SECRET20'),
        ('URL user only', 'GET ftp://SECRET21@host/api', 'SECRET21'),
        ('uppercase scheme query', 'HTTPS://host/api?x=SECRET22', 'SECRET22'),
        ('wss query', 'wss://host/stream?x=SECRET23', 'SECRET23'),
        ('URL fragment', 'see https://host/cb#state=SECRET24', 'SECRET24'),
        ('relative path query', 'GET /api/v1/x?code=SECRET25', 'SECRET25'),
        ('relative path other key', 'GET /api/v1/x?page=SECRET26', 'SECRET26'),
        ('api_key', 'api_key=SECRET27', 'SECRET27'),
        ('apikey', 'apikey=SECRET28', 'SECRET28'),
        ('api-key', 'api-key: SECRET29', 'SECRET29'),
        ('secret', 'secret=SECRET30', 'SECRET30'),
        ('JSON clientSecret', '{"clientSecret": "SECRET31"}', 'SECRET31'),
        ('JSON refreshToken', '{"refreshToken": "SECRET32"}', 'SECRET32'),
        ('accessToken', 'accessToken=SECRET33', 'SECRET33'),
        ('idToken', 'idToken=SECRET34', 'SECRET34'),
        ('id_token', 'id_token=SECRET35', 'SECRET35'),
        ('uppercase key', 'PASSWORD=SECRET36 API_KEY=SECRET37',
         'SECRET36'),
        ('uppercase key 2', 'PASSWORD=SECRET36 API_KEY=SECRET37',
         'SECRET37'),
        ('passwd', 'passwd=SECRET38', 'SECRET38'),
        ('code parameter', 'redirect ?x=1&code=SECRET39 failed', 'SECRET39'),
        ('code form', 'code=SECRET40&state=y', 'SECRET40'),
        ('session', 'session=SECRET41', 'SECRET41'),
        ('sessionid', 'sessionid=SECRET42', 'SECRET42'),
        ('session-id', 'session-id: SECRET43', 'SECRET43'),
        ('auth', 'auth=SECRET44', 'SECRET44'),
        ('Cookie header', 'Cookie: session=SECRET45; other=SECRET46',
         'SECRET46'),
        ('Cookie header first', 'Cookie: a=SECRET47; b=2', 'SECRET47'),
        ('Set-Cookie header', 'Set-Cookie: sid=SECRET48; Path=/; HttpOnly',
         'SECRET48'),
        ('Cookie in JSON', '{"Cookie":"a=SECRET49; b=1"}', 'SECRET49'),
        ('csrf_token glued prefix', 'csrf_token=SECRET50', 'SECRET50'),
        ('my_api_key glued prefix', 'my_api_key=SECRET51', 'SECRET51'),
        ('x_auth_token glued prefix', 'x_auth_token=SECRET52', 'SECRET52'),
        ('user_password glued prefix', 'user_password=SECRET53', 'SECRET53'),
        ('x_auth glued prefix', 'x_auth=SECRET54', 'SECRET54'),
        ('session=', 'session=SECRET55', 'SECRET55'),
        ('auth=', 'auth=SECRET56', 'SECRET56'),
        ('JSON "session"', '{"session": "SECRET57"}', 'SECRET57'),
        ('JSON "auth"', '{"auth":"SECRET58"}', 'SECRET58'),
        ('JSON "code"', '{"code": "SECRET59"}', 'SECRET59'),
        ('secret_key', 'secret_key=SECRET60', 'SECRET60'),
        ('private_key', 'private_key=SECRET61', 'SECRET61'),
        ('secretKey', 'secretKey=SECRET62', 'SECRET62'),
        ('authToken', 'authToken=SECRET63', 'SECRET63'),
        ('JSON sessionToken', '{"sessionToken":"SECRET64"}', 'SECRET64'),
        ('sessionKey', 'sessionKey=SECRET65', 'SECRET65'),
        ('apiToken', 'apiToken=SECRET66', 'SECRET66'),
        ('csrftoken', 'csrftoken=SECRET67', 'SECRET67'),
        ('xsrfToken', 'xsrfToken=SECRET68', 'SECRET68'),
        ('botToken', 'bot_token: SECRET69', 'SECRET69')):
    out = auditmod.redact(text)
    check('redact %s: %r' % (label, out), secret not in out)
blob = auditmod.redact(
    '{"clientSecret":"BLOB1","refreshToken":"BLOB2","user":"kept",'
    '"Cookie":"sid=BLOB3","url":"https://u:BLOB4@h/x?code=BLOB5"}')
check('redact a JSON blob with several secrets: %r' % blob,
      not any('BLOB%d' % n in blob for n in range(1, 6))
      and '"user"' in blob and 'kept' in blob)
for label, text in (
        ('question mark', 'what? is it ok?#1 really'),
        ('hashtag', 'a post about #gnome and #1'),
        ('URL with no query', 'GET https://host/api/v1/x done'),
        ('relative path with no query', 'GET /api/v1/x done'),
        ('and/or with a question', 'this and/or that? yes'),
        ('word code', 'the code of the secret was wrong, no password given'),
        ('word secret', 'we keep a secret in this sentence'),
        ('word token', 'a token of thanks'),
        ('word session', 'the session ended'),
        ('key as a word', 'the author is auth-less'),
        ('oauth is not auth', 'oauth=on'),
        ('author is not auth', 'author=someone'),
        ('session prose', 'session: started'),
        ('auth prose', 'auth: none'),
        ('code prose', 'code: 5 ok'),
        ('status_code is a number', 'status_code=500'),
        ('tokens', 'tokens: 5'),
        ('tokenizer', 'tokenizer: x'),
        ('secrets', 'secrets: abc'),
        ('author with a name', 'author=bob')):
    out = auditmod.redact(text)
    check('redact leaves %s alone: %r' % (label, out), out == text)
# Linear time: the text is unbounded (an exception, a server's reply), so
# no input may make a pattern rescan the rest of it from every start.
HOSTILE = (('x://' * 30000), ('a+.-' * 30000 + '://'), ('/' * 100000),
           '"' + '\\"' * 50000, 'token=' * 20000, '=/' * 50000,
           'a?' + 'x://' * 30000, 'cookie="' * 15000, 'secret_key' * 10000)
for sample in HOSTILE:
    began = time.perf_counter()
    auditmod.redact(sample)
    took = time.perf_counter() - began
    check('redact of %r… (%d chars) takes %.3f s, under 0.5 s'
          % (sample[:12], len(sample), took), took < 0.5)
# The input bound alone does not make a slow pattern fast: each pattern, on
# 100,000 characters, stays linear.
for name, pattern in (('_URL_USER', auditmod._URL_USER),
                      ('_AUTH', auditmod._AUTH),
                      ('_SECRET', auditmod._SECRET),
                      ('_AMBIGUOUS', auditmod._AMBIGUOUS),
                      ('_BEARER', auditmod._BEARER)):
    for sample in HOSTILE:
        sample = (sample * 4)[:100000]
        began = time.perf_counter()
        pattern.sub('', sample)
        took = time.perf_counter() - began
        check('%s on %r… (100k chars) takes %.3f s, under 0.5 s'
              % (name, sample[:10], took), took < 0.5)
for name, cutter in (('_cut_url_query', auditmod._cut_url_query),
                     ('_cut_path_query', auditmod._cut_path_query)):
    for sample in HOSTILE:
        began = time.perf_counter()
        cutter((sample * 4)[:100000])
        took = time.perf_counter() - began
        check('%s on %r… takes %.3f s, under 0.5 s'
              % (name, sample[:10], took), took < 0.5)
check('redact keeps the key name visible',
      auditmod.redact('clientSecret=abc').startswith('clientSecret'))
check('redact still cuts at the limit',
      len(auditmod.redact('x' * 500)) == 300)
kept = auditmod.redact('HTTP 500 {"token":"x"} done')
check('redact keeps the rest of the text',
      kept.startswith('HTTP 500 ') and kept.endswith(' done'))

# clear stops every writer of an older logger, and says what it
# could not delete.
root = fresh_logs('generation')
rec = auditmod.Recorder(fuzz.default_recipe('gen'), cook_id='g1')
old = logmod.FeedDecisionLogger('gen', rec, 'g1')
old.persist()
job = old.writer()
check('the logger wrote a log before the clear', bool(os.listdir(root)))
logmod.clear()
check('clear leaves the folder empty', not os.listdir(root))
old.flush()
job()
old.persist()
check('after clear, flush, the writer job and persist write nothing',
      not os.listdir(root))
new = logmod.FeedDecisionLogger('gen', auditmod.Recorder(
    fuzz.default_recipe('gen'), cook_id='g2'), 'g2')
new.persist()
check('a logger made after the clear writes again', bool(os.listdir(root)))
logmod.clear()
if os.geteuid() == 0:
    print('ok - (skipped: undeletable file check needs a non-root user)')
else:
    root = fresh_logs('undeletable')
    persist('stuck', 'dead')
    os.chmod(root, 0o500)
    try:
        removed, undeleted = logmod.clear()
    finally:
        os.chmod(root, 0o700)
    check('clear reports files it could not delete (%d)' % undeleted,
          undeleted > 0 and os.listdir(root))
    logmod.clear()

# Two accounts cooking the same recipe id (an id is a name, not an owner)
# keep their histories apart; a log from before the folders is nobody's.
root = fresh_logs('accounts')
persist('shared', 'old')
OLD = [n for n in os.listdir(root) if n.startswith('session_')]
KEY_A, KEY_B = 'https://a.example#42', 'https://b.example#42'
persist('shared', 'a1', KEY_A)
persist('shared', 'a2', KEY_A)
persist('shared', 'b1', KEY_B)
check('the first account write removed the flat logs of before the folders',
      len(OLD) == 2 and not [n for n in os.listdir(root)
                              if n.startswith('session_')])
persist('shared', 'legacy')
check('each account has a folder of its own under the root',
      logmod.log_dir(KEY_A) != logmod.log_dir(KEY_B)
      and os.path.dirname(logmod.log_dir(KEY_A)) == root
      and os.path.isdir(logmod.log_dir(KEY_A))
      and os.path.isdir(logmod.log_dir(KEY_B)))
check('the folder name does not carry the account key',
      'example' not in os.path.basename(logmod.log_dir(KEY_A)))
check('load_records sees the records of its own account only',
      len(history.load_records('shared', account_key=KEY_A)) == 2
      and len(history.load_records('shared', account_key=KEY_B)) == 1
      and not history.load_records(
          'shared', account_key='https://c.example#42'))
check('merged counts only the account\'s own logs',
      len(history.merged('shared', account_key=KEY_A)) == 2
      and len(history.merged('shared', account_key=KEY_B)) == 1)
EMPTY = healthmod.assess([])
check('health_of and health_map of an account without logs are Unknown',
      history.health_of('shared', account_key='https://c.example#42') == EMPTY
      and history.health_map(
          ['shared'], account_key='https://c.example#42')['shared']
      == EMPTY)
check('recent_cooks_many reads the folder of the account asked',
      len(logmod.recent_cooks_many(['shared'], account_key=KEY_A)
          ['shared']) == 2)
logmod.clear()
check('clear removes every account folder and the legacy files',
      not os.listdir(root))

finish()
