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

os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

srcdir = os.environ.get('BABBLE_SRCDIR') or os.path.dirname(
    os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(srcdir))
sys.path.insert(0, os.path.join(os.path.dirname(srcdir), 'bench'))

from src.testkit.feedchefkit import check, finish  # noqa: E402
from feedchefaudit import fuzz  # noqa: E402
from src.feedchef import audit as auditmod  # noqa: E402
from src.feedchef import decisionlog as logmod  # noqa: E402
from src.feedchef import health as healthmod, history  # noqa: E402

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
