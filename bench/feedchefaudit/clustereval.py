# SPDX-License-Identifier: GPL-3.0-or-later
"""Reading a record's similarity grouping for evaluation.

The grouping record names its groups and medoids; the D4 bound lets a
recomposition group only the first 500 posts and pass the rest through.
These helpers rebuild what the strategy kept (including the protected
posts it spared) and read the recomposition facts evaluate needs, so
``evaluate.py`` stays a checker rather than a second grouping.
"""

from src.feedchef import cluster as clustermod
from src.feedchef import kitchen as kitchenmod
from src.feedchef.auditconst import REV_CLUSTER_SMOOTH


def protected_ids(rebuilt):
    """The ids a recomposition protected (empty for an ordinary page)."""
    metadata = rebuilt.record.get('recomposition') or {}
    return {str(sid) for sid in metadata.get('protected_ids') or ()}


def cluster_limit(rebuilt):
    """The D4 grouping bound the record names, or None for a page that
    predates it or an ordinary cook."""
    metadata = rebuilt.record.get('recomposition') or {}
    limit = metadata.get('cluster_limit')
    return limit if isinstance(limit, int) and not isinstance(limit, bool) \
        else None


def clustered_entries(rebuilt):
    """(grouped, ungrouped) scored posts of a record.

    A D4 recomposition groups at most its limit and lets the rest pass
    through, so only the posts with a ``cluster`` belong to the grouping's
    universe."""
    scored = [entry for entry in rebuilt.entries()
              if entry['score'] is not None]
    return ([entry for entry in scored if 'cluster' in entry],
            [entry for entry in scored if 'cluster' not in entry])


def cluster_keep(rebuilt):
    """The ids of the posts the grouping's strategy keeps, chosen again
    from the groups the record names; None when they cannot be.

    Protected posts the strategy would cut are added back (the grouping
    spares them), and the posts outside a D4 subset pass through
    ungrouped. ``rebuilt.cluster_spared`` keeps what was added back, so
    the check can allow exactly that overrun per group."""
    if rebuilt.keep_known:
        return rebuilt.keep
    rebuilt.keep_known = True
    rebuilt.cluster_spared = set()
    rebuilt.cluster_selected = set()
    page = rebuilt.record.get('cluster')
    mods = [mod for mod in rebuilt.recipe.kitchen.modifiers
            if mod.type == 'similarity_cluster']
    if not mods or not page or page.get('status') != 'ok' \
            or not rebuilt.words_whole():
        return None
    entries, ungrouped = clustered_entries(rebuilt)
    if not entries:
        return None
    where = {entry['id']: index for index, entry in enumerate(entries)}
    labels = [entry['cluster']['id'] for entry in entries]
    medoids = {}
    for entry in entries:
        medoids[entry['cluster']['id']] = where.get(
            entry['cluster']['medoid'], -1)
    if sorted(medoids) != list(range(len(medoids))) or -1 in medoids.values():
        return None
    statuses = [rebuilt.statuses[entry['id']] for entry in entries]
    # Selection ranks by the score the cook computed from engine
    # revision 10 (the modified score, recorded as score.final);
    # earlier records selected by raw engagement (base_score).
    finals = {entry['id']: (entry.get('score') or {}).get('final')
              for entry in entries}
    if (rebuilt.record.get('engine_rev') or 0) >= 10 \
            and all(v is not None for v in finals.values()):
        def score_of(status, _finals=finals):
            return _finals.get(str(status.get('id') or ''),
                               kitchenmod.base_score(status))
    else:
        score_of = kitchenmod.base_score
    # Revision 16 and earlier stopped at one share per group. A missing
    # revision is that older record: the current engine always writes one.
    rev = rebuilt.record.get('engine_rev') or 0
    keep = clustermod.select(
        statuses, labels, [medoids[group] for group in sorted(medoids)],
        clustermod.strategy_of(mods[0].cluster_strategy),
        clustermod.max_per_cluster(mods[0].max_per_cluster),
        score_of, kitchenmod._tie_key,
        legacy=isinstance(rev, int) and rev < REV_CLUSTER_SMOOTH)
    selected = {entries[index]['id'] for index in keep}
    protected = protected_ids(rebuilt)
    spared = {entry['id'] for entry in entries
              if entry['id'] in protected and entry['id'] not in selected}
    rebuilt.cluster_selected = selected
    rebuilt.cluster_spared = spared
    rebuilt.keep = (selected | spared
                    | {entry['id'] for entry in ungrouped})
    return rebuilt.keep
