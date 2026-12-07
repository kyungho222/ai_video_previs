"""Pure model-input section normalization; execution/source data are never changed."""
from copy import deepcopy


def normalize_sections(sections):
    """Put the speech contract before visual prose without rewriting any source text."""
    names = [row['name'] for row in sections]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate model prompt section names')
    priority = {'references': 0, 'voice_dialogue': 1, 'performance_notes': 2}
    return sorted(deepcopy(sections), key=lambda row: priority.get(row['name'], 3))


def cast_reference_summary(subjects, cast, bindings):
    """Distinguish registered characters from unverified execution-only human slots.

    Do not delete a role or infer an actor count from asset count. Unbound roles
    may be legitimate characters without assets and remain in execution data.
    """
    humans = {row['id'] for row in subjects if row.get('kind') == 'human'}
    characters = {row['character_id'] for row in cast}
    resolved = {ident for row in bindings if row.get('characterId') in characters
                for ident in row.get('objectIds', []) if ident in humans}
    unbound = sorted(humans - resolved)
    details = {'registeredCharacters': len(characters), 'boundExecutionHumans': sorted(resolved),
               'unboundExecutionHumans': unbound, 'executionHumanCandidates': len(humans),
               'sourceObjectsRemoved': False}
    if not unbound:
        text = (f'Cast: {len(humans)} people, including hidden/offscreen ones. '
                'Unresolved references use these slots; never add actors to resolve them.')
    else:
        text = (f'Registered characters: {len(characters)}; additional execution human slots are unverified. '
                'Use CAST ASSETS for registered roles. Keep source-required unbound roles; '
                'an unverified slot alone never authorizes another person, voice or narrator.')
    return text, details
