"""Bounded retrieval and explicit review of file-backed evidence."""
from __future__ import annotations

import hashlib
import json
import math
import collections
import re
import shutil

from .core import SCHEMA, Error, PRIVATE_NAMES, UNFINISHED_STATES, clean, contained, digest, encoded, now, read_json, write_json


WORD_FORMS = {
    'tests': 'test', 'tested': 'test', 'testing': 'test',
    'verification': 'verify', 'verifies': 'verify', 'verified': 'verify', 'verifying': 'verify',
    'checks': 'check', 'checked': 'check', 'checking': 'check',
    'scripts': 'script', 'files': 'file',
}
RESUME_QUERIES = {
    'continue', 'continue work', 'continue yesterday s work', 'resume', 'resume work',
    'continue where we left off', 'pick up where we left off', 'ongoing', 'ongoing work',
    'current work', 'active tasks', 'what were we working on', 'use the scope i gave you last time',
}
BRIEF_STOP = set('a an are as at be can could did do does get give had has have here i in is it last left me my need now of on off or our s some still take tell there to up us was we were where which who will work would you your yesterday again'.split())
CONTINUATION = {'continue', 'resume', 'revisit', 'ongoing', 'unfinished', 'active', 'open', 'remaining'}
WAIT_ORDER = {'user': 0, 'external': 1, 'unknown': 2}
INPUT_ACTIONS = r'provides?|sends?|uploads?|shares?|supplies|supply|opens?|selects?|confirms?|grants?|reviews?|connects?|attach(?:es)?|enters?|runs?|chooses?'


def terms(text):
    stop = {'the', 'and', 'for', 'with', 'from', 'this', 'that', 'what', 'how', 'please', 'repo',
            'current', 'state', 'ongoing', 'continue', 'implementation', 'review', 'show'}
    return {WORD_FORMS.get(word, word) for word in words(text) if word not in stop}


def excerpt(text, limit):
    return text if len(text) <= limit else text[:limit - 3] + '...'


def words(value):
    return re.findall(r'[^\W_]+', clean(value).casefold())


def brief_intent(query):
    query_words = words(query)
    tokens = set(query_words)
    phrase = ' '.join(query_words).removeprefix('please ').removesuffix(' please')
    if re.search(r'\b(?:how (?:do|can|should|to)|what do (?:i|we) need to do to)\b', phrase):
        return 'procedure'
    if re.search(r'\b(?:what did we (?:agree|decide)|what was (?:agreed|decided)|agreed (?:rule|style))\b', phrase):
        return 'preference'
    inventory_request = bool(tokens & {'any', 'what', 'which', 'anything', 'show', 'list', 'status', 'where'})
    if (tokens & {'waiting', 'blocked', 'blocking', 'blocker', 'blockers', 'pending', 'awaiting'}
            and (inventory_request or len(tokens - BRIEF_STOP) <= 2)) or (
                inventory_request and tokens & {'me', 'i', 'my'} and tokens & {'need', 'needs', 'needed', 'required'}):
        return 'waiting'
    if (not tokens or phrase in RESUME_QUERIES or (tokens & CONTINUATION and (
            tokens & {'continue', 'resume', 'revisit', 'ongoing', 'unfinished'} or inventory_request or 'tasks' in tokens))
            or {'pick', 'up'} <= tokens
            or (inventory_request and tokens & {'working', 'doing', 'left', 'handoff'})):
        return 'resume'
    return 'search'


def brief_body(ws, kind, name):
    try:
        with ws.path(f'{kind}/{name}.md').open(encoding='utf-8') as stream:
            return clean(stream.read(16000))
    except (Error, OSError, UnicodeError):
        return ''


def current_passages(narrative):
    """Omit historical Markdown sections, including their nested headings."""
    history_level = 0
    for line in narrative.splitlines():
        heading = re.match(r'^ {0,3}(#{1,6})\s+(.*)', line)
        if heading:
            level = len(heading[1])
            if level <= history_level:
                history_level = 0
            if not history_level and re.match(r'(history|historical|earlier|previous|superseded)\b',
                                              heading[2], re.IGNORECASE):
                history_level = level
        if not history_level:
            yield line


def body(ws, kind, name):
    path = ws.path(f'{kind}/{name}.md')
    if not path.is_file():
        raise Error(f'Missing narrative: {kind}/{name}.md')
    return clean(path.read_text(encoding='utf-8'))


def metadata_hash(record):
    return hashlib.sha256(encoded({k: v for k, v in record.items() if k not in {'revision', 'updated', 'reviewed'}})).hexdigest()


def source_path(ws, ref):
    if ':' not in ref:
        raise Error('Sources use workspace:knowledge/name.md or repo-id:path/to/source.')
    repo, name = ref.split(':', 1)
    # Evidence documents may legitimately discuss credentials. Reject secret file
    # formats, not Markdown task folders named credential-validation.
    credential_file = PRIVATE_NAMES.search(name.split('/')[-1]) and not name.endswith('.md')
    if credential_file or any(part in {'.git', 'private'} or part.startswith('.env') for part in name.lower().split('/')):
        raise Error('Credential and Git-internal paths cannot be memory sources.')
    if repo == 'evidence':
        return ws.path('artifacts/' + name)
    if repo == 'workspace':
        if not name.startswith(('tasks/', 'knowledge/', 'repos/')) and name != 'preferences.md':
            raise Error('Workspace memory sources must be narratives or repository briefs.')
        if not name.endswith('.md'):
            raise Error('Workspace memory sources must be Markdown.')
        return ws.path(name)
    return contained(ws.repo_path(repo), name)


def review_hashes(ws, kind, record):
    result = {'narrative': digest(ws.path(f'{kind}/{record["id"]}.md')), 'metadata': metadata_hash(record)}
    if kind == 'knowledge':
        for ref in record['sources']:
            path = source_path(ws, ref)
            if not path.is_file():
                raise Error('A cited memory source is unavailable.')
            result[ref] = digest(path)
    return result


def evidence_issue(ws, record):
    try:
        if review_hashes(ws, 'knowledge', record) != record.get('reviewed'):
            return 'Narrative, metadata or cited source changed since review (or has never been reviewed).'
    except (Error, OSError):
        return 'A narrative or cited source is unavailable; inspect it before relying on this memory.'
    return None


def review(ws, repo=None, include_historical=False):
    ws.require()
    records, warnings = ws.records('knowledge')
    ids = {r['id'] for r in records}
    findings = []
    historical_pending = 0
    for record in records:
        if repo and repo not in record['repos']:
            continue
        if record.get('historical') and not include_historical:
            historical_pending += 1
            continue
        reasons = []
        if record['status'] == 'uncertain':
            reasons.append('Understanding is marked uncertain.')
        issue = evidence_issue(ws, record)
        if issue:
            reasons.append(issue)
        if any(x not in ids or x == record['id'] for x in record['links'] + record['supersedes']):
            reasons.append('Missing or self-referencing knowledge link.')
        if any(x not in ws.require()['repositories'] for x in record['repos']):
            reasons.append('Unregistered repository reference.')
        if record['kind'] == 'system' and not record['relationships']:
            reasons.append('System map needs explicit relationships and normal/alternate flow explanations.')
        if not record['sources']:
            reasons.append('Add a source, including a task narrative for user explanations.')
        if reasons:
            findings.append({'id': record['id'], 'reasons': reasons})
    # Candidate overlaps are review hints, never automatically resolved facts.
    current = [r for r in records if r['status'] == 'current' and (include_historical or not r.get('historical')) and (not repo or repo in r['repos'])]
    for i, first in enumerate(current):
        for second in current[i + 1:]:
            explicitly_related = second['id'] in first['links'] or first['id'] in second['links']
            if first['kind'] == second['kind'] and not explicitly_related and set(first['aliases']) & set(second['aliases']) and not ({first['id']} & set(second['supersedes']) or {second['id']} & set(first['supersedes'])):
                findings.append({'id': first['id'], 'reasons': [f'Shared aliases with {second["id"]}; check for duplicate or conflicting claims.']})
    return {'findings': findings, 'warnings': warnings, 'historical_pending': historical_pending,
            'note': 'Structural review only. Historical imports require evidence review on use; use --include-historical for the full audit.'}


def inventory(ws, *, include_records=False, task_records=None):
    cfg = ws.require()
    entries, warnings = [], []
    for kind in ('tasks', 'knowledge'):
        records, problems = task_records if kind == 'tasks' and task_records is not None else ws.records(kind)
        warnings.extend(problems)
        for r in records:
            routing_text = ' '.join([r['id'], r['title'], *r['aliases'], r['summary'], r.get('scope', ''),
                                     r.get('next_step', ''), r.get('done_when', ''), r.get('verification', '')])
            entries.append({'kind': 'task' if kind == 'tasks' else r['kind'], 'id': r['id'], 'title': clean(r['title']),
                            'summary': clean(r['summary'])[:500], 'repos': r['repos'], 'status': r['status'], 'updated': r['updated'],
                            'path': f'.bai/{kind}/{r["id"]}.json', 'narrative': f'.bai/{kind}/{r["id"]}.md',
                            'links': r.get('links', []), 'supersedes': r.get('supersedes', []),
                            'provenance': r.get('provenance'), 'historical': r['historical'], 'aliases': r['aliases'],
                            'related_tasks': r.get('related_tasks', []), 'tools': r.get('tools', []),
                            'learnings': r.get('learnings', []), 'terms': sorted(terms(routing_text))})
            if include_records:
                entries[-1]['record'] = r
    for repo, data in cfg['repositories'].items():
        entries.append({'kind': 'repo', 'id': repo, 'title': repo, 'summary': clean(data['summary'])[:500], 'repos': [repo],
                        'path': f'.bai/repos/{repo}.md', 'status': 'current', 'updated': data['registered'],
                        'aliases': data['aliases'],
                        'terms': sorted(terms(repo + ' ' + data['summary'] + ' ' + ' '.join(data['aliases']) ))})
    from .tooling import manifests, search_terms
    tools, problems = manifests(ws)
    warnings.extend(problems)
    for tool in tools:
        entries.append({'kind': 'tool', 'id': tool['id'], 'title': tool['id'], 'summary': clean(tool['description'])[:500],
                        'repos': [tool['repo']] if tool.get('repo') else [], 'path': tool['_path'],
                        'status': 'superseded' if tool.get('replaced_by') else 'current', 'updated': '',
                        'aliases': tool.get('aliases', []), 'terms': sorted(search_terms(tool)),
                        'secrets': list(tool['secrets']), 'effects': tool['effects']})
    return {'schema_version': SCHEMA, 'entries': entries, 'warnings': warnings}


def name_matches(phrase, entry):
    names = [' '.join(words(value)) for value in (entry['id'], entry['title'], *entry.get('aliases', []))]
    return {name for name in names if name and f' {name} ' in phrase}


def named_entries(phrase, entries):
    hits = [(entry, name) for entry in entries for name in name_matches(phrase, entry)]
    return [entry for entry in entries if any(
        match is entry and not any(f' {name} ' in f' {other} ' and name != other for _, other in hits)
        for match, name in hits)]


def brief_rank(entry):
    return entry['search_score'], entry['updated'], entry['id']


def relevant(entries):
    ranked = sorted(entries, key=brief_rank, reverse=True)
    if not ranked:
        return []
    threshold = max(1, ranked[0]['search_score'] * .55)
    return [e for e in ranked if e['search_score'] >= threshold]


def brief_scores(entries, phrase, query_words):
    frequency = collections.Counter(word for entry in entries for word in entry['terms'])
    weights = {word: 1 + math.log((len(entries) + 1) / (frequency[word] + 1)) for word in query_words}
    for entry in entries:
        names = name_matches(phrase, entry)
        # Imported aliases often consist of a single generic word. Treat these
        # as ordinary terms; reserve phrase bonuses for names with more context.
        phrase_bonus = max((10 * len(name.split()) for name in names if ' ' in name), default=0)
        entry['exact_id'] = ' '.join(words(entry['id'])) in names
        title_terms = terms(entry['title'])
        matched = query_words.intersection(entry['terms'])
        text_score = sum(weights[word] for word in sorted(matched))
        title_score = sum(weights[word] for word in sorted(matched & title_terms))
        entry['search_score'] = phrase_bonus + text_score + 3 * title_score
        if entry['exact_id']:
            entry['search_score'] += 60
    return weights


def score_narrative_fallback(ws, entries, query_words, repo, intent):
    scoped = [e for e in entries if e.get('narrative') and not e['historical'] and (not repo or repo in e['repos'])]
    if intent == 'resume':
        scoped = [e for e in scoped if e['kind'] == 'task' and e['status'] in UNFINISHED_STATES]
    if any(e['search_score'] for e in scoped):
        return False
    scoped.sort(key=brief_rank, reverse=True)
    for entry in scoped[:24]:
        kind = 'tasks' if entry['kind'] == 'task' else 'knowledge'
        passages = current_passages(brief_body(ws, kind, entry['id']))
        if any(query_words & terms(line) for line in passages):
            entry['search_score'] = max(1, entry['search_score'])
    return len(scoped) > 24


def select_guides(ws, guides, weights, linked):
    # Bound prose reads after narrowing to the topic or repository. A whole
    # passage can describe a corrected rule that only has a generic title.
    guides.sort(key=brief_rank, reverse=True)
    if weights:
        for entry in guides[:24]:
            passages = current_passages(brief_body(ws, 'knowledge', entry['id']))
            matches = (weights.keys() & terms(line) for line in passages)
            entry['search_score'] += max((sum(weights[w] for w in sorted(hit)) for hit in matches), default=0)
    supported = [e for e in guides if e['search_score'] > 0 or e['id'] in linked]
    if not supported:
        return []
    # A later edit establishes recency, not which of two rules was requested.
    def relevance(entry):
        return entry['search_score'], entry['id'] in linked

    best = max(map(relevance, supported))
    return [entry for entry in supported if relevance(entry) == best]


def brief_task_row(entry):
    record = entry['record']
    row = {k: entry[k] for k in ('kind', 'id', 'title', 'status', 'narrative')}
    row.update(revision=record['revision'], updated=entry['updated'], summary=clean(record['summary']),
               scope=clean(record['scope']), done_when=clean(record['done_when']),
               verification=clean(record['verification']), deployment=clean(record['deployment']),
               next_step=clean(record['next_step']),
               topic=record['topic'], repos=entry['repos'], related_tasks=entry['related_tasks'])
    if record['status'] in UNFINISHED_STATES and not entry['historical']:
        if record['status'] == 'waiting':
            row['waiting_on'] = record['waiting_on']
    else:
        row['historical'] = True
    return row


def brief_memory_row(ws, entry, requirement, superseded):
    record = entry['record']
    row = {k: entry[k] for k in ('kind', 'id', 'title', 'status', 'narrative', 'provenance')}
    row.update(summary=clean(record['summary']), sources=record['sources'])
    if requirement:
        row['requirement'] = True
    if entry['id'] in superseded:
        row['status'] = 'superseded'
    if entry['historical'] or row['status'] == 'superseded':
        row['historical'] = True
    if row['status'] == 'current' and not row.get('historical'):
        row['review_needed'] = (evidence_issue(ws, record) if record['sources']
                                else 'No source is recorded. Review before relying on this record.')
    elif requirement:
        row['review_needed'] = 'Review the requirement and identify a current source.'
    return row


def brief_topic_row(topic):
    return {'kind': 'topic', 'id': topic['id'], 'title': clean(topic['title']), 'purpose': clean(topic['purpose']),
            'reference_repos': topic['reference_repos'], 'implementation_repos': topic['implementation_repos']}


def context_brief(ws, query, repo, topic, limit, budget):
    task_records = ws.records('tasks')
    topics, topic_warnings = ws.records('topics')
    bundle = inventory(ws, include_records=True, task_records=task_records)
    warnings = [*bundle['warnings'], *topic_warnings]
    entries = bundle['entries']
    repos = [entry for entry in entries if entry['kind'] == 'repo']
    tasks = [entry for entry in entries if entry['kind'] == 'task']
    tools = [entry for entry in entries if entry['kind'] == 'tool' and entry['status'] == 'current']
    memories = [entry for entry in entries if entry['kind'] not in {'task', 'tool', 'repo'}]
    memory_by_id = {entry['id']: entry for entry in memories}
    topics_by_id = {item['id']: item for item in topics}
    selected_repo = ws.resolve_repo(repo) if repo else None
    if repo and not selected_repo:
        warnings.append('Repository not registered. Searching by query.')
    phrase = ' ' + ' '.join(words(query)) + ' '
    repo_hits = named_entries(phrase, repos)
    if selected_repo is None and len(repo_hits) == 1:
        selected_repo = repo_hits[0]['id']
    intent = brief_intent(query)
    q = terms(query) - BRIEF_STOP
    if intent in {'resume', 'waiting'}:
        q -= CONTINUATION | {'anything', 'awaiting', 'blocked', 'blocking', 'blocker', 'blockers', 'doing', 'handoff',
                             'needs', 'pending', 'pick', 'required', 'status', 'task', 'tasks', 'waiting', 'working'}
    if intent == 'resume' and phrase.strip().removeprefix('please ').removesuffix(' please') in RESUME_QUERIES:
        q.clear()
    if intent == 'waiting':
        q -= {'any', 'action', 'actions', 'before', 'complete', 'completion', 'else', 'finish', 'needed', 'side'}
        if re.search(r'\b(?:i|me|my|you)\b', phrase):
            q = {word for word in q if not re.fullmatch(INPUT_ACTIONS, word)}
    if intent in {'procedure', 'preference'}:
        q -= {'agree', 'agreed', 'decide', 'decided', 'about', 'should'}
    if selected_repo and intent not in {'procedure', 'preference'}:
        q -= terms(' '.join([selected_repo, *(alias for e in repo_hits for alias in e['aliases'])]))
    if topic is not None:
        selected_id = ws.resolve_topic(topic)
        if selected_id is None:
            raise Error('Topic is not registered. Use topic list to see available topics.')
        topic_hits = [topics_by_id[selected_id]]
    else:
        topic_hits = named_entries(phrase, topics)
    if intent == 'waiting' and len(topic_hits) == 1:
        q -= terms(' '.join(name_matches(phrase, topic_hits[0])))
    weights = brief_scores([*tasks, *memories, *tools], phrase, q)
    if q and not topic_hits and intent in {'resume', 'search'}:
        if score_narrative_fallback(ws, [*tasks, *memories], q, selected_repo, intent):
            warnings.append('Narrative search was limited to 24 eligible records.')
    if not topic_hits and q:
        scope_hits = relevant([e for e in tasks if selected_repo and selected_repo in e['repos']])
        hits = scope_hits or relevant(tasks)
        if hits and hits[0]['search_score'] >= 8:
            best = hits[0]['search_score']
            topic_ids = dict.fromkeys(e['record']['topic'] for e in hits if e['search_score'] == best)
            if all(name in topics_by_id for name in topic_ids):
                topic_hits = [topics_by_id[name] for name in topic_ids]
    selected = topic_hits[0] if len(topic_hits) == 1 else None
    role_repos = set(selected['implementation_repos'] + selected['reference_repos']) if selected else set()
    focus_repos = role_repos if selected else {selected_repo} - {None}

    def in_scope(entry):
        return not focus_repos or bool(focus_repos.intersection(entry['repos']))

    if selected:
        eligible = [e for e in tasks if e['record']['topic'] == selected['id']]
    elif len(topic_hits) > 1:
        choice_ids = {item['id'] for item in topic_hits}
        eligible = [e for e in tasks if e['record'].get('topic') in choice_ids]
    else:
        eligible = [e for e in tasks if in_scope(e)]
        if q and intent != 'waiting' and not relevant(eligible):
            eligible = relevant(tasks)
    superseded = {name for e in memories if e['status'] == 'current' and not e['historical'] for name in e['supersedes']}
    guide = None
    guide_choices = []
    if intent in {'procedure', 'preference'} and len(topic_hits) <= 1:
        anchors = relevant([e for e in eligible if not e['historical']])
        linked = {name for task in anchors for name in task['learnings']}
        if selected:
            topic_refs = set(selected['requirements']) | {name for task in eligible for name in task['learnings']}
            guides = [e for e in memories if e['id'] in topic_refs or role_repos.intersection(e['repos'])]
        else:
            guides = [e for e in memories if in_scope(e) or e['id'] in linked]
        guides = [e for e in guides if e['kind'] == intent and e['status'] == 'current'
                  and not e['historical'] and e['id'] not in superseded]
        guide_choices = select_guides(ws, guides, weights, linked)
        if len(guide_choices) == 1:
            guide = guide_choices[0]
        elif guide_choices:
            eligible = []
        if weights and len(guides) > 24:
            warnings.append('Narrative search was limited to 24 eligible records.')
        if guide:
            # An explicit topic also bounds which handoffs can explain the rule.
            candidates = eligible if selected else tasks
            eligible = [e for e in candidates if guide['id'] in e['learnings'] and not e['historical']
                        and (selected or in_scope(e) or e in anchors)]
    current_tasks = [e for e in eligible if not e['historical']]
    opened = [e for e in current_tasks if e['status'] in UNFINISHED_STATES]
    if intent == 'waiting':
        # Identify the subject before filtering by status. Otherwise a
        # completed task can borrow a weaker matching task's blocker.
        matches = relevant(current_tasks) if q else current_tasks
        coverage = {e['id']: len(q.intersection(e['terms'])) for e in matches}
        best = max(coverage.values(), default=0)
        opened = [e for e in matches if e['status'] == 'waiting'
                  and (not q or e['exact_id'] or (best and coverage[e['id']] == best))]
        opened.sort(key=brief_rank, reverse=True)
    elif q and not topic_hits and not guide:
        matches = relevant(opened)
        linked = {link for e in matches for link in e['related_tasks']}
        opened = [*matches, *(e for e in opened if e not in matches and (e['id'] in linked
                  or any(match['id'] in e['related_tasks'] for match in matches)))]
    else:
        opened.sort(key=brief_rank, reverse=True)
    if intent == 'waiting' and not topic_hits and opened:
        waiting_topics = {e['record'].get('topic') for e in opened}
        if len(waiting_topics) == 1:
            selected = topics_by_id.get(next(iter(waiting_topics)))

    task_rows = [brief_task_row(entry) for entry in opened]
    if intent == 'waiting':
        task_rows.sort(key=lambda row: WAIT_ORDER[row['waiting_on']])

    closed = []
    topic_terms = terms(' '.join(name_matches(phrase, selected))) if selected else set()
    targeted = bool(q - topic_terms)
    if guide:
        closed = sorted((e for e in eligible if e['status'] not in UNFINISHED_STATES), key=brief_rank, reverse=True)
    elif targeted and intent != 'waiting':
        history = bool(q & {'history', 'historical', 'previous', 'superseded'})
        finished = [e for e in eligible if e['status'] not in UNFINISHED_STATES or e['historical']]
        if history:
            closed = relevant([e for e in finished if e['historical']]) or relevant(finished)
        else:
            closed = relevant([e for e in finished if not e['historical'] or e['exact_id']])
            if not closed and not opened:
                closed = relevant(finished)
        best_open = max((e['search_score'] for e in opened), default=0)
        if task_rows and not history:
            closed = [e for e in closed if e['exact_id'] or (e['search_score'] >= 8
                      and e['search_score'] > best_open * 1.5)]
    candidates = (relevant(opened) if targeted else []) or opened
    choice_ids = set()
    if intent in {'resume', 'search'} and not closed and len(topic_hits) <= 1 and len(candidates) > 1:
        choice_ids = {entry['id'] for entry in candidates}
        task_rows.sort(key=lambda row: row['id'] not in choice_ids)
    # A recurrence can match a closed outcome while another outcome in the same
    # topic is still pending. Preserve that distinction in the lead row.
    closed_rows = [brief_task_row(entry) for entry in closed]
    rows = task_rows + closed_rows if guide else closed_rows + task_rows
    requirements = (selected['requirements'] if selected else [])
    requirement_rows = []
    requirement_warnings = []
    for name in requirements:
        if name in memory_by_id:
            row = brief_memory_row(ws, memory_by_id[name], True, superseded)
            requirement_rows.append(row)
            if row.get('review_needed'):
                requirement_warnings.append(f'Review topic requirement {name} before relying on it.')
        else:
            requirement_warnings.append(f'Missing topic requirement: {name}.')
    warnings = [*requirement_warnings, *warnings]
    if selected:
        # Show available choices before spending rows on supporting context.
        position = (len(rows) if intent == 'waiting' else len(choice_ids) or min(1, len(rows)))
        rows[position:position] = [brief_topic_row(selected), *requirement_rows]
        if guide and guide['id'] in requirements:
            answer = next(row for row in requirement_rows if row['id'] == guide['id'])
            rows.remove(answer)
            rows.insert(0, answer)
    elif topic_hits:
        rows[0:0] = [brief_topic_row(item) for item in topic_hits]

    if len(guide_choices) > 1:
        existing = {row['id']: row for row in requirement_rows}
        alternatives = []
        for entry in guide_choices:
            row = existing.get(entry['id']) or brief_memory_row(ws, entry, False, superseded)
            if row in rows:
                rows.remove(row)
            row['repos'] = entry['repos']
            alternatives.append(row)
        rows = alternatives + rows
    elif (q or focus_repos) and intent != 'waiting' and len(topic_hits) <= 1:
        handoffs = opened + closed if guide else closed + opened
        lead_memories = handoffs[0]['learnings'] if handoffs else []
        lead_tools = handoffs[0]['tools'] if handoffs else []
        declared_memories = {name for task in handoffs for name in task['learnings']}
        declared_tools = {name for task in handoffs for name in task['tools']}
        current_memories = [e for e in memories if e['id'] not in requirements and e['id'] not in superseded
                            and e['status'] in {'current', 'uncertain'} and not e['historical']]
        related_memories = [e for e in current_memories if e['id'] in declared_memories]
        matching_memories = [] if guide else relevant([e for e in current_memories
                                                        if in_scope(e) and e not in related_memories])
        if guide and guide['id'] not in requirements and guide not in related_memories:
            matching_memories.append(guide)
        if focus_repos and not q:
            matching_memories = [e for e in current_memories if in_scope(e) and e['kind'] in {'system', 'preference'}
                                 and e not in related_memories]
        systems = [e for e in related_memories + matching_memories if e['kind'] == 'system']
        neighbors = {name for system in systems for name in system['links']}
        matching_memories.extend(e for e in current_memories if e['id'] in neighbors
                                 and e not in related_memories and e not in matching_memories)
        if q & {'history', 'historical', 'superseded'}:
            matching_memories.extend(relevant([e for e in memories if in_scope(e)
                                               and (e['historical'] or e['status'] == 'superseded' or e['id'] in superseded)
                                               and e['id'] not in requirements]))
        referenced_repos = focus_repos | {r for row in task_rows for r in row['repos']}
        referenced_repos.update(repo for system in systems for repo in system['repos'])
        repo_rows = [{k: e[k] for k in ('kind', 'id', 'summary', 'path')} for e in repos if e['id'] in referenced_repos]
        if selected_repo and not selected and not q and not choice_ids:
            rows[0:0] = repo_rows
            repo_rows = []
        tool_hits = [] if guide else relevant([e for e in tools if in_scope(e)])
        support = [*related_memories, *matching_memories,
                   *(e for e in tools if e['id'] in declared_tools or e in tool_hits)]

        def linked_to_lead(entry):
            return entry['id'] in (lead_tools if entry['kind'] == 'tool' else lead_memories)

        def support_rank(entry):
            declared = declared_tools if entry['kind'] == 'tool' else declared_memories
            return linked_to_lead(entry), entry['id'] in declared, *brief_rank(entry)

        support.sort(key=support_rank, reverse=True)
        # Preserve topic requirements and ambiguous task choices at the front.
        prioritize = q and not selected and not choice_ids
        lead_rows = []
        for entry in support:
            if entry['kind'] == 'tool':
                row = {k: entry[k] for k in ('kind', 'id', 'summary', 'effects', 'path', 'status')}
            else:
                row = brief_memory_row(ws, entry, False, superseded)
            if entry is guide:
                rows.insert(0, row)
            elif prioritize and linked_to_lead(entry):
                lead_rows.append(row)
            else:
                rows.append(row)
        position = 2 if guide else 1
        rows[position:position] = lead_rows
        rows.extend(repo_rows)

    selected_id = selected['id'] if selected else None
    output = {'query': excerpt(clean(query), 150), 'repo': selected_repo, 'topic': selected_id,
              'open_set': ws.open_set(task_records[0], selected_id), 'results': [], 'omitted': len(rows),
              'warnings': [], 'warning_count': len(warnings), 'truncated': 0,
              'preferences': '.bai/preferences.md',
              'note': ('Use this packet for recorded status, verification and ownership follow-ups. Role IDs identify '
                       'the checkouts. Reopen details as needed. Verify current state and authority before making changes.'),
              'resume': {'candidate_count': len(opened),
                         'needs_choice': bool(choice_ids) or len(topic_hits) > 1}}
    if len(guide_choices) > 1:
        output['guidance'] = {'candidate_count': len(guide_choices), 'needs_choice': True}
    if requirements:
        output['requirements'] = {'count': len(requirements)}
        if requirement_warnings:
            output['requirements']['review_needed'] = len(requirement_warnings)
    if len(topic_hits) > 1:
        output['topic_candidate_count'] = len(topic_hits)
    if intent == 'waiting':
        counts = collections.Counter(row['waiting_on'] for row in task_rows)
        output['waiting_on_counts'] = {party: counts[party] for party in WAIT_ORDER}
    return fit_brief(output, rows, warnings, limit, budget, choice_ids=choice_ids)


def fit_brief(output, rows, warnings, limit, budget, *, choice_ids):
    def size():
        return len(json.dumps(output, ensure_ascii=False, indent=2)) + 1

    def compact_row(row, width):
        row = {k: v for k, v in row.items() if v not in ('', [], None)}
        if not width and row['kind'] == 'task' and row['id'] in choice_ids:
            choice = {k: row[k] for k in ('kind', 'id', 'title', 'status')}
            choice['title'] = excerpt(choice['title'], 75)
            distinction = next((k for k in ('done_when', 'scope', 'next_step', 'summary') if k in row), None)
            if distinction:
                choice[distinction] = excerpt(row[distinction], 75)
            return choice, choice != row
        width = width or 40
        prose = {'title': max(width, 75), 'scope': width, 'summary': width, 'purpose': width,
                 'done_when': max(width, 75), 'verification': max(width, 75), 'deployment': max(width, 100),
                 'next_step': max(width, 120)}
        compact = {key: excerpt(value, prose[key]) if key in prose else value for key, value in row.items()}
        if width <= 90:
            for key in ('related_tasks', 'sources', 'repos', 'reference_repos', 'implementation_repos'):
                if len(compact.get(key, [])) > 2:
                    compact[key] = compact[key][:2]
            compact.pop('updated', None)
        if width <= 40:
            if row['kind'] == 'task':
                compact.pop('summary', None)
            compact.pop('related_tasks', None)
            if 'guidance' not in output:
                compact.pop('repos', None)
        return compact, compact != row

    # Reserve a warning when present, even under a one-row limit.
    output['warnings'] = [excerpt(warnings[0], 180)] if warnings else []
    # Keep the largest ordered set of rows the budget can represent. Compact
    # every row before dropping a lower-ranked row entirely.
    widths = (360, 180, 90, 40, 0) if choice_ids else (360, 180, 90, 40)
    for count in range(min(limit, len(rows)), -1, -1):
        for width in widths:
            compact = [compact_row(row, width) for row in rows[:count]]
            output['results'] = [row for row, _ in compact]
            output['omitted'] = len(rows) - count
            output['truncated'] = sum(short for _, short in compact)
            visible = sum(row['kind'] == 'task' and not row.get('historical') for row, _ in compact)
            hidden = output['resume']['candidate_count'] - visible
            if hidden:
                output['resume']['omitted_candidates'] = hidden
            else:
                output['resume'].pop('omitted_candidates', None)
            requirements = output.get('requirements')
            if requirements:
                complete = sum(bool(row.get('requirement')) and not short for row, short in compact)
                if requirements.get('review_needed') or complete < requirements['count']:
                    requirements['inspect'] = f'topic show {output["topic"]}'
                else:
                    requirements.pop('inspect', None)
            if size() <= budget:
                for warning in warnings[1:]:
                    output['warnings'].append(excerpt(warning, 180))
                    if size() > budget:
                        output['warnings'].pop()
                        break
                return output
    return output


def context(ws, query='', repo=None, limit=5, budget=4000, *, topic=None):
    if not 1 <= limit <= 20 or budget < 2000:
        raise Error('Context limit must be 1..20 and budget at least 2000 characters.')
    if query.strip().lower().strip('.!?') in {'hi', 'hello', 'hey'}:
        return {'message': 'Workspace ready. State a task to retrieve context; no historical operations resumed.'}
    return context_brief(ws, query, repo, topic, limit, budget)


def checkpoint(ws, kind, name, expected):
    with ws.lock():
        record = ws.record(kind, name)
        if record['revision'] != expected:
            raise Error('Revision changed; review the latest record before checkpointing.')
        if kind == 'tasks':
            if not record['scope'].strip() or not record['reuse_decision'].strip():
                raise Error('Record scope and reuse_decision before checkpointing (use not applicable when appropriate).')
            from .tooling import manifests
            tools, _ = manifests(ws)
            if set(record['tools']) - {t['id'] for t in tools}:
                raise Error('Task references an unregistered tool.')
            for learning in record['learnings']:
                ws.record('knowledge', learning)
            for related in record.get('related_tasks', []):
                ws.record('tasks', related)
        first = review_hashes(ws, kind, record)
        if first != review_hashes(ws, kind, record):
            raise Error('Evidence changed during checkpoint; review again.')
        revised = {**record, 'reviewed': first, 'revision': expected + 1, 'updated': now()}
        ws.commit_revision(kind, record, revised)
        result = {'id': name, 'revision': revised['revision'], 'checkpointed': True,
                  'cache_refreshed': False, 'warnings': []}
        # Cache is derived and disposable; context always reads current records.
        try:
            bundle = inventory(ws)
            result['warnings'].extend(bundle['warnings'])
            write_json(ws.path('cache/index.json'), bundle)
        except Exception:
            result['warnings'].append('Checkpoint saved. The derived cache could not be refreshed.')
        else:
            result['cache_refreshed'] = True
    if kind == 'tasks':
        try:
            result['memory_review'] = review(ws)
        except Exception:
            result['memory_review_completed'] = False
            result['warnings'].append('Checkpoint saved. Memory review could not run; use memory review to retry it.')
        else:
            result['memory_review_completed'] = True
    return result


def doctor(ws):
    cfg = ws.require()
    errors, warnings = [], []
    for repo in cfg['repositories']:
        try:
            ws.repo_path(repo)
        except Error:
            warnings.append(f'Repository unavailable; rebind before use: {repo}')
    topics, invalid = ws.records('topics')
    errors.extend(invalid)
    topic_ids = {topic['id'] for topic in topics}
    for topic in topics:
        try:
            ws.validate_topic(topic)
        except Error:
            errors.append(f'Topic references unavailable repositories or requirements: {topic["id"]}')
    historical_tasks = 0
    for kind in ('tasks', 'knowledge'):
        records, invalid = ws.records(kind)
        errors.extend(invalid)
        for record in records:
            if kind == 'tasks' and record.get('topic') is not None and record['topic'] not in topic_ids:
                errors.append(f'Task references an unregistered topic: {record["id"]}')
            try:
                body(ws, kind, record['id'])
                if kind == 'tasks' and review_hashes(ws, kind, record) != record.get('reviewed'):
                    if record.get('historical'):
                        historical_tasks += 1
                    else:
                        warnings.append(f'Task needs handoff review and checkpoint: {record["id"]}')
            except (Error, OSError):
                errors.append(f'Missing narrative: {kind}/{record["id"]}')
    from .tooling import manifests, inspect_tool
    tools, invalid = manifests(ws)
    errors.extend(invalid)
    for tool in tools:
        warnings.extend(inspect_tool(ws, tool)['warnings'])
    bundle = inventory(ws)
    cache = ws.path('cache/index.json')
    if cache.exists():
        try:
            if read_json(cache) != bundle:
                warnings.append('Derived cache is stale; context remains current. Next checkpoint will refresh it.')
        except Error:
            warnings.append('Derived cache is unreadable; next checkpoint will replace it.')
    findings = review(ws)
    if findings['findings']:
        warnings.append(f'{len(findings["findings"])} memory review finding(s); run memory review.')
    if historical_tasks or findings['historical_pending']:
        warnings.append(f'{historical_tasks} historical task(s) and {findings["historical_pending"]} historical memory record(s) retain imported evidence; review on use, not freshly verified.')
    if not shutil.which('age'):
        warnings.append('age is not installed; encrypted backup/restore unavailable until installed.')
    for path in ws.data.rglob('*'):
        if path.is_symlink():
            errors.append('Personal workspace contains a symlink; replace it with an explicit external repository binding.')
            break
    ignore = ws.root / '.gitignore'
    if ignore.exists() and '/.bai/' not in ignore.read_text(encoding='utf-8').splitlines():
        warnings.append('The clone .gitignore lacks /.bai/; restore this ignore rule before staging files.')
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'tasks': len(ws.records('tasks')[0]), 'tools': len(tools)}
