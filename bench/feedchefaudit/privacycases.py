# SPDX-License-Identifier: GPL-3.0-or-later
"""The audit self-test's privacy cases: what a record may hold.

A server's error can quote the request it refused, its ``Authorization``
header included, and the audit record is a file a reader may export. So
``redact`` hides a secret however it is written (a JSON string, single
quotes, a quoted key, a whole ``Authorization`` value including a Digest
challenge), and the recomposition's ``soft_errors`` are redacted where the
record is built, before any writer sees them.

These cases drive the **real engine**: one recomposition whose hashtag
fetch fails softly, and one cook whose scope fetch fails hard. Both write a
log; the record in memory and the file on disk are read back, so a green
check is a statement about persisted bytes, not about code reading.
"""

import json
import os

from feedchefaudit import fuzz
from feedchefaudit.records import expand, load
from src.feedchef import audit as auditmod
from src.feedchef import candidates as candmod
from src.feedchef import decisionlog
from src.feedchef import kitchen as kitchenmod
from src.feedchef import network_reach as reachmod
from src.feedchef.engine import FeedEngine
from src.feedchef.recipe import default_recipe

# The shapes an error string takes on its way into a record, and the one
# value in each that must not survive.
REDACTIONS = (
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
    ('Digest inside a quoted message', '{"Authorization":"Digest '
     'username="x", response="DIGEST13"} for /a', 'DIGEST13'),
    ('bare bearer', 'sent bearer SECRET8 twice', 'SECRET8'),
    ('password pair', 'password=SECRET9&x=1', 'SECRET9'),
    ('URL query', 'GET https://h.example/a?access_token=SECRET10&b=2',
     'SECRET10'),
)

# What a server's refusal quotes back, in the two paths the audit writes:
# the hashtag's soft error of a recomposition, and the scope error of a
# cook that failed.
SOFT_ERROR = ('hashtag:gnome:HTTP 401 authorization: Digest username="x", '
              'response="DIGEST12"; {"password": "SECRET7"} for '
              'https://h.example/a?access_token=SECRET123')
FAILED_ERROR = ('HTTP 500 {"password": "SECRET123"} and '
                'authorization: Digest username="x", response="SECRET7" '
                'for https://h.example/a?q=SECRET9')
SECRETS = ('DIGEST12', 'SECRET7', 'SECRET123', 'SECRET9')


def _status(sid):
    return {'id': str(sid), 'created_at': fuzz.NOW.isoformat(),
            'content': '<p>post</p>', 'sensitive': False,
            'favourites_count': 0, 'reblogs_count': 0, 'replies_count': 0,
            'account': {'id': 'a1', 'url': 'https://ex.test/@a1'},
            'tags': [], 'media_attachments': []}


def _engine(*, tags=None, scope=None):
    engine = FeedEngine(
        account_key='privacy#%s' % fuzz.ME, self_account_id=fuzz.ME,
        fetch_scope=scope or (lambda max_id, count: []),
        fetch_newer_scope=lambda min_id, count: [],
        fetch_newer_hashtag=tags or (lambda tag, min_id, count: []),
        search_statuses=lambda query, timeout=None: [],
        fetch_trends=lambda: kitchenmod.EMPTY_TRENDS,
        fetch_following_page=lambda max_id: ([], None))
    engine.clock = lambda: fuzz.NOW
    engine.search_stagger_ms = 0
    engine.init_preload()
    return engine


def _stop(engine):
    engine.shutdown()
    engine._reach_executor.shutdown(wait=True)


def _only_log(folder):
    paths = expand([folder])
    return paths[0] if len(paths) == 1 else None


def _leaks(*texts):
    """The secrets any of *texts* still holds."""
    blob = '\n'.join(texts)
    return sorted(secret for secret in SECRETS if secret in blob)


def _file_text(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


def redaction_cases(checks):
    """``redact`` hides a secret however it is written."""
    for label, text, secret in REDACTIONS:
        out = auditmod.redact(text)
        checks('redact %s: %r' % (label, out), secret not in out)
    kept = auditmod.redact('HTTP 500 {"token":"x"} done')
    checks('redact keeps the rest of the text',
           kept.startswith('HTTP 500 ') and kept.endswith(' done'))


def soft_error_cases(checks, folder):
    """A soft error of a recomposition never reaches the record or its file."""
    root = os.path.join(folder, 'privacy-soft')
    old = (decisionlog._root, reachmod._root)
    decisionlog.set_root(os.path.join(root, 'logs'))
    reachmod.set_root(os.path.join(root, 'reach'))
    try:
        recipe = default_recipe('privacy soft')
        recipe.pantry.hashtags_include = ['gnome']
        recipe.kitchen.modifiers = []
        pool = candmod.CandidatePool()
        pool.extend([_status(1), _status(2)], 'cache')

        def failing_tag(tag, min_id, count):
            raise RuntimeError(SOFT_ERROR)

        engine = _engine(tags=failing_tag)
        try:
            result = engine.refresh_candidates_sync(
                recipe, candidates=pool, visible_ids={'1', '2'},
                newest_scope_id='2', cursor='2', has_more=True, count=40,
                cook_id='privacy-soft')
        finally:
            _stop(engine)
        record = result.result.logger.record
        errors = record['recomposition']['soft_errors']
        checks('a recomposition records its hashtag soft error (%d)'
               % len(errors), len(errors) == 1)
        checks('the soft error of the record is redacted, not dropped (%s)'
               % (errors,), all('…' in error for error in errors))
        checks('the soft error of the record holds no secret (%s)'
               % _leaks(*errors), not _leaks(*errors))
        path = _only_log(os.path.join(root, 'logs'))
        checks('the soft-error recomposition wrote one log', path is not None)
        if path is not None:
            text = _file_text(path)
            checks('the persisted soft error holds no secret (%s)'
                   % _leaks(text), not _leaks(text))
            loaded = load(path)
            checks('the reloaded record carries the redacted soft error it '
                   'was written with',
                   loaded.record['recomposition']['soft_errors'] == errors)
            checks('the redacted message is the one serialized (%d bytes)'
                   % len(text),
                   json.dumps(errors[0], ensure_ascii=False)[1:-1]
                   in text.replace('\\"', '"'))
    finally:
        decisionlog.set_root(old[0])
        reachmod.set_root(old[1])


def failed_cook_cases(checks, folder):
    """A cook that failed persists its error redacted, and nothing else."""
    root = os.path.join(folder, 'privacy-failed')
    old = (decisionlog._root, reachmod._root)
    decisionlog.set_root(os.path.join(root, 'logs'))
    reachmod.set_root(os.path.join(root, 'reach'))
    try:
        recipe = default_recipe('privacy failed')
        recipe.kitchen.modifiers = []

        def failing_scope(max_id, count):
            raise RuntimeError(FAILED_ERROR)

        engine = _engine(scope=failing_scope)
        try:
            engine.process_feed_sync(recipe, count=40, cook_id='privacy-hard')
        except Exception:
            pass
        finally:
            _stop(engine)
        path = _only_log(os.path.join(root, 'logs'))
        checks('the failed cook wrote one log', path is not None)
        if path is None:
            return
        text = _file_text(path)
        checks('the persisted failed cook holds no secret (%s)'
               % _leaks(text), not _leaks(text))
        record = load(path).record
        checks('the failed cook says it failed (%s)'
               % record['outcome']['status'],
               record['outcome']['status'] == 'failed')
        error = record['outcome']['error']
        checks('the failed cook kept its error message (%d chars)'
               % len(error), bool(error))
        checks('the failed cook\'s error holds no secret (%s)' % _leaks(error),
               not _leaks(error))
    finally:
        decisionlog.set_root(old[0])
        reachmod.set_root(old[1])


def privacy_cases(checks, folder):
    redaction_cases(checks)
    soft_error_cases(checks, folder)
    failed_cook_cases(checks, folder)
