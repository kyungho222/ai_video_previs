"""Keep source design and execution verdicts aligned with unresolved required actions."""
import re

from ..scene.scene_intent import source_scene_sections

_SEQUENCES = (
    ('acquire_before_drink',
     re.compile(r'(?:집(?:어|은|고)\s*(?:들|든)?|\b(?:pick\w* up|lift\w*)\b)[^.!?]{0,60}(?:마신|마시|\b(?:drink|sip)\w*\b)', re.I),
     'hold', ('drink',)),
    ('close_before_gaze',
     re.compile(r'(?:책|공책|노트|앨범)(?:을|를)\s*덮[^.!?]{0,75}(?:바라보|바라본|응시|시선|고개를\s*돌)|'
                r'\bclos\w*\s+(?:the\s+)?book\b[^.!?]{0,65}\b(?:look|gaze|turn)\w*\b', re.I),
     'close_book', ('look_forward', 'look_around', 'turn', 'avert_gaze')),
)


def source_order_issues(source, plan, *, execution=False):
    """Check source-authored before/after pairs without choosing or moving an action."""
    if execution:
        rows = [(step.get('sourceCard'), step, step.get('start'), step.get('end'))
                for step in plan.get('tracks', ())]
    else:
        rows = [(beat.get('card'), step, slot, slot + 1)
                for slot, beat in enumerate(plan.get('beats', ())) for step in beat.get('actions', ())]
    issues = []
    for index, card in enumerate(source_scene_sections(source) or [{'text': source}]):
        for reason, pattern, first, second in _SEQUENCES:
            match = pattern.search(card['text'])
            if not match:
                continue
            left = [(step, start, end) for number, step, start, end in rows
                    if number == index and step.get('action') == first and
                    (first != 'hold' or step.get('ownership') in (None, 'keep'))]
            right = [(step, start, end) for number, step, start, end in rows
                     if number == index and step.get('action') in second]
            pairs = [(a, end, b, start) for a, _, end in left for b, start, _ in right
                     if a.get('subject') == b.get('subject') and
                     (first != 'hold' or a.get('target') and a['target'] == b.get('target'))]
            if not any(type(end) in (int, float) and type(start) in (int, float) and end <= start + 1e-6
                       for _, end, _, start in pairs):
                issues.append({'kind': 'required_action_order', 'reason': reason, 'sourceCard': index,
                               'sourceQuote': match[0], 'status': 'mismatch' if pairs else 'missing',
                               'stage': 'execution' if execution else 'authored_projection'})
    return issues


def _design_issues(job):
    state = job.get('eventStateDesign') or {}
    explicit = (state.get('actionEventLinks') or {}).get('afterPythonRepair') or {}
    return [*job.get('initialEventActionProjectionIssues', ()), *job.get('authoredEventOrderIssues', ()),
            *state.get('remainingIssues', state.get('issues', ())), *explicit.get('issues', ())]


def keep_semantic_status_honest(job):
    issues = _design_issues(job)
    if issues:
        report = job.setdefault('semanticFinalization', {})
        report['status'] = 'unresolved'
        report['requiredEventIssues'] = issues
        report['remainingIssues'] = [*report.get('remainingIssues', ()),
                                     *(issue for issue in issues if issue not in report.get('remainingIssues', ()))]


def keep_coverage_status_honest(job, source, design):
    coverage = job.get('designCoverage')
    if coverage is None:
        return
    unresolved = [*source_order_issues(source, design, execution=True), *_design_issues(job)]
    for row in coverage.get('requiredEvents', ()):
        if row.get('execution') in ('missing', 'mismatch') or row.get('executionPossession') == 'missing':
            unresolved.append({'kind': 'required_event_unresolved', 'eventId': row['eventId'],
                               'sourceCard': row['sourceCard'], 'sourceQuote': row['sourceQuote'],
                               'status': 'missing'})
    coverage['unresolvedEvents'] = unresolved
    if unresolved:
        coverage['status'] = 'issues_found'
