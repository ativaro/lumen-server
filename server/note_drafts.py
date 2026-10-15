"""Source-preserving draft transformations shared with desktop tag semantics."""
import json
import yaml
from .note_tags import identity, tags, frontmatter, yaml_tags, body_mask, TAG

def tr(message):
    return message

def add_tag(text, tag):
    tag = identity(tag)
    if tag in tags(text): return text
    if len(tags(text)) >= 100: raise ValueError(tr('Maximal 100 Tags pro Notiz.'))
    match, pair = frontmatter(text)
    if text.startswith('---\n') and not match:
        raise ValueError(tr('Ungültige Notizeigenschaften.'))
    if not match: return '---\ntags: '+json.dumps([tag], ensure_ascii=False)+'\n---\n'+text
    if not pair:
        node = yaml.compose(match[1], Loader=yaml.SafeLoader)
        if node is not None and node.flow_style:
            raise ValueError(tr('Tags in kompakten Notizeigenschaften zuerst im Quelltext anlegen.'))
        return text[:match.start(1)]+'tags: '+json.dumps([tag], ensure_ascii=False)+'\n'+text[match.start(1):]
    key, value = pair
    if value.start_mark.index < key.end_mark.index or '&' in match[1][key.end_mark.index:value.start_mark.index+1]:
        raise ValueError(tr('Verankerte Tags zuerst in unabhängige Werte umwandeln.'))
    current = yaml_tags(pair)
    changed = sorted({identity(item) for item in current} | {tag})
    start, end = value.start_mark.index, value.end_mark.index
    suffix = '\n' if match[1][start:end].endswith('\n') else ''
    padding = ' ' if text[match.start(1)+start-1:match.start(1)+start] == ':' else ''
    return text[:match.start(1)+start]+padding+json.dumps(changed, ensure_ascii=False)+suffix+text[match.start(1)+end:]

def rename_tag(text, old, new, *, descendants=True):
    old = identity(old); new = identity(new) if new else ''
    def replacement(value):
        value = identity(value)
        if value==old or (descendants and value.startswith(old+'/')):
            return new+value[len(old):] if new else ''
        return value
    match, pair = frontmatter(text)
    edits = []
    if pair:
        key, value = pair
        if value.start_mark.index < key.end_mark.index or '&' in match[1][key.end_mark.index:value.start_mark.index+1]:
            raise ValueError(tr('Verankerte Tags zuerst in unabhängige Werte umwandeln.'))
        current = yaml_tags(pair)
        changed = sorted({replacement(tag) for tag in current if replacement(tag)})
        if changed != sorted({identity(tag) for tag in current}):
            start, end = value.start_mark.index, value.end_mark.index
            suffix = '\n' if match[1][start:end].endswith('\n') else ''
            edits.append((match.start(1)+start, match.start(1)+end, json.dumps(changed, ensure_ascii=False)+suffix))
    for token in TAG.finditer(body_mask(text)):
        try: result = replacement(token[1])
        except ValueError: continue
        if result != identity(token[1]): edits.append((token.start(), token.end(), '#'+result if result else ''))
    for start, end, value in sorted(edits, reverse=True): text = text[:start]+value+text[end:]
    return text
