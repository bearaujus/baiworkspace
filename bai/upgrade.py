"""The explicit schema 1 -> 2 upgrade. Ordinary commands never run conversions."""
from __future__ import annotations

from .core import Error, SCHEMA, identity, read_json, validate_record, validate_workspace, write_json
from .memory import metadata_hash

SOURCE = 1
TARGET = 2
IN_PROGRESS = 'upgrading-1-to-2'


def convert_record(old, kind, name):
    if not isinstance(old, dict) or type(old.get('schema_version')) is not int or old['schema_version'] != SOURCE:
        raise Error(f'Expected a schema 1 {kind} record: {name}.')
    if old.get('id') != name or type(old.get('revision')) is not int or old['revision'] < 1:
        raise Error(f'Invalid identity or revision in {kind}: {name}.')
    new = {**old, 'schema_version': TARGET, 'revision': old['revision'] + 1}
    if kind != 'topics':
        new.setdefault('origin', {})
        new.setdefault('historical', False)
    if kind == 'tasks':
        new.setdefault('related_tasks', [])
        new.setdefault('topic', None)
        new.setdefault('done_when', '')
        new.setdefault('waiting_on', 'unknown')
    # Translate only a matching structural fingerprint. Evidence and narrative
    # hashes retain their original attestation, including any existing drift.
    reviewed = old.get('reviewed')
    if isinstance(reviewed, dict) and reviewed.get('metadata') == metadata_hash(old):
        new['reviewed'] = {**reviewed, 'metadata': metadata_hash(new)}
    return validate_record(new, kind)


def upgrade(ws):
    if TARGET != SCHEMA or TARGET != SOURCE + 1:
        raise Error('This release needs an upgrader for its immediately preceding workspace schema.')
    if not ws.path('workspace.json').is_file():
        raise Error('No existing workspace to upgrade. Use init for a new workspace.')
    with ws.write_lock():
        config_path = ws.path('workspace.json')
        cfg = read_json(config_path)
        version = cfg.get('schema_version') if isinstance(cfg, dict) else None
        if type(version) is int and version == TARGET:
            ws.require()
            return {'schema_version': TARGET, 'upgraded': False}
        resuming = version == IN_PROGRESS
        if not resuming and (type(version) is not int or version != SOURCE):
            if type(version) is int and 0 < version < SOURCE:
                raise Error(f'Use the release for workspace schema {version + 1} and run upgrade there first.')
            raise Error('This release upgrades only workspace schema 1 to 2. Use the matching release.')
        target = validate_workspace({**cfg, 'schema_version': TARGET, 'topics': cfg.get('topics', {})})
        target['topics'] = dict(target['topics'])
        bindings_path = ws.path('bindings.json')
        bindings = read_json(bindings_path)
        allowed = (SOURCE, TARGET) if resuming else (SOURCE,)
        if (not isinstance(bindings, dict) or type(bindings.get('schema_version')) is not int
                or bindings['schema_version'] not in allowed or not isinstance(bindings.get('paths'), dict)
                or any(k not in target['repositories'] or not isinstance(v, str) for k, v in bindings['paths'].items())):
            raise Error('Invalid repository bindings. Repair them before upgrading.')

        # Preflight every active record and every history destination before
        # making the workspace unavailable. History files are never replaced.
        changes = []
        counts = {}
        knowledge_ids = set()
        for kind in ('tasks', 'knowledge', 'topics'):
            if kind == 'topics':
                names = sorted(target['topics'])
            else:
                if not ws.path(kind).is_dir():
                    raise Error(f'Missing record directory: {kind}.')
                names = sorted(p.stem for p in ws.path(kind).glob('*.json'))
            counts[kind] = len(names)
            if kind == 'knowledge':
                knowledge_ids.update(names)
            for name in names:
                identity(name)
                path = None if kind == 'topics' else ws.record_path(kind, name)
                if path and not ws.path(f'{kind}/{name}.md').is_file():
                    raise Error(f'Missing narrative for {kind}/{name}.')
                old = read_json(path) if path else cfg['topics'][name]
                if resuming and path and isinstance(old, dict) and old.get('schema_version') == TARGET:
                    new = validate_record(old, kind)
                    previous = ws.path(f'history/{kind}-{name}-r{new["revision"] - 1}.json')
                    if convert_record(read_json(previous), kind, name) != new:
                        raise Error(f'Converted record conflicts with its history: {kind}/{name}.')
                else:
                    new = convert_record(old, kind, name)
                    history = ws.path(f'history/{kind}-{name}-r{old["revision"]}.json')
                    if history.exists() and read_json(history) != old:
                        raise Error(f'Revision history conflicts with {kind}/{name}.')
                    changes.append((path, history, old, new))
                if kind == 'topics':
                    if set(new['requirements']) - knowledge_ids:
                        raise Error(f'Topic {name} references missing knowledge. Repair it before upgrading.')
                    repos = new['reference_repos'] + new['implementation_repos']
                    target['topics'][name] = new
                else:
                    repos = new['repos']
                if set(repos) - target['repositories'].keys():
                    raise Error(f'{kind}/{name} references an unregistered repository. Repair it before upgrading.')
                if kind == 'tasks' and new['topic'] is not None and new['topic'] not in target['topics']:
                    raise Error(f'Task {name} references a missing topic. Repair it before upgrading.')

        cache = ws.path('cache/index.json')
        if cache.exists() and not cache.is_file():
            raise Error('Invalid cache/index.json. Repair the disposable cache before upgrading.')
        if not resuming:
            write_json(config_path, {**cfg, 'schema_version': IN_PROGRESS})
        for path, history, old, new in changes:
            if not history.exists():
                write_json(history, old)
            if path:
                write_json(path, new)
        write_json(bindings_path, {**bindings, 'schema_version': TARGET})
        cache.unlink(missing_ok=True)
        # Publishing the workspace registry last also commits all embedded topics.
        write_json(config_path, target)
        return {'schema_version': TARGET, 'upgraded': True, 'records': counts}
