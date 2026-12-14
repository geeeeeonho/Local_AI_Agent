"""Structure the model catalog by role and tier without UI or install actions.

One model may belong to several roles. This describes its presentation only;
selection and install/remove state continue to be keyed by the unique tag.
"""


def group_catalog(catalog):
    """Return role groups with their primary and optional models, plus unassigned models."""
    by_tag = {entry['tag']: entry for entry in catalog['models']}
    assigned = set()
    groups = []
    for role in catalog.get('role_tiers', ()):
        tiers = []
        seen_options = set()
        for tier in role.get('tiers', ()):
            primary = by_tag.get(tier['primary'])
            if primary is not None:
                assigned.add(primary['tag'])
            options = []
            for tag in tier.get('alts', ()):
                entry = by_tag.get(tag)
                if entry is None or tag == tier['primary'] or tag in seen_options:
                    continue
                options.append(entry)
                seen_options.add(tag)
                assigned.add(tag)
            # Featured options are still normal optional models, but the
            # corresponding task-specific recommendation is shown beside the
            # tier's primary card rather than hidden under "extra options".
            featured = [entry for entry in options
                        if entry.get('spotlight_for') == role['key']]
            tiers.append({
                'number': tier['number'],
                'level_label': tier['level_label'],
                'recommended': primary,
                'featured': featured,
                'options': options,
            })
        groups.append({
            'key': role['key'],
            'title': role['title'],
            'desc': role.get('desc', ''),
            'tiers': tiers,
            'optional_count': sum(len(tier['options']) - len(tier['featured'])
                                  for tier in tiers),
        })
    return {
        'roles': groups,
        'extra': [entry for entry in catalog['models']
                  if entry['tag'] not in assigned],
    }


def search_text(model, *extra):
    """Lower-cased text a catalogue search looks in for one model."""
    parts = [model.get('tag', ''), model.get('desc', ''), model.get('note', ''),
             model.get('role', ''), model.get('level_label', '')]
    parts.extend(extra)
    return ' '.join(str(part) for part in parts if part).lower()


def matches_filter(text, query, view, *, installed, selected):
    """Whether a model card stays visible under a search and a view.

    ``text`` is the model's ``search_text``. Every whitespace-separated word of
    ``query`` must appear in it (case-insensitive). ``view`` is 'all',
    'installed' (on disk now) or 'changes' (applying would install or remove
    it, i.e. its checkbox differs from what is on disk).
    """
    words = str(query or '').lower().split()
    if any(word not in text for word in words):
        return False
    if view == 'installed':
        return bool(installed)
    if view == 'changes':
        return bool(installed) != bool(selected)
    return True
