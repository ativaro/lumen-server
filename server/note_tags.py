"""Read-only Markdown tag rules; kept in parity with desktop note_tags.py."""
import re
import unicodedata

import yaml
from fastapi import HTTPException

# shortcut: scan at most 64 MiB per tagged search; replace with an index for LN08.
SCAN_LIMIT = 64 * 1024 * 1024

FRONT = re.compile(r'\A---\r?\n([\s\S]*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)')
TAG = re.compile(r'(?<![\w/#\\])#([\w/-]+)')


def identity(value):
    value = unicodedata.normalize('NFC', value.strip().lstrip('#')).casefold()
    if not re.fullmatch(r'[\w/-]+', value) or not any(not c.isdigit() and c!='/' for c in value) or any(not part for part in value.split('/')):
        raise ValueError('Ungültiger Tag.')
    return value


def frontmatter(text):
    match = FRONT.match(text)
    if not match: return None, None
    if len(match[1]) > 65536: raise ValueError('Notizeigenschaften sind zu groß.')
    try: node = yaml.compose(match[1], Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError) as error: raise ValueError('Ungültige Notizeigenschaften.') from error
    if node is not None and not isinstance(node, yaml.MappingNode): raise ValueError('Notizeigenschaften benötigen benannte Felder.')
    pairs = [(key, value) for key, value in node.value if key.value=='tags'] if node else []
    if len(pairs)>1: raise ValueError('Das Tags-Feld ist mehrfach vorhanden.')
    return match, pairs[0] if pairs else None


def yaml_tags(pair):
    if not pair: return []
    _, value = pair
    values = value.value if isinstance(value, yaml.SequenceNode) else [value]
    result = []
    for node in values:
        if not isinstance(node, yaml.ScalarNode): raise ValueError('Tags müssen Text oder eine Liste aus Text sein.')
        if node.tag.endswith(':null'): continue
        result.extend(node.value.split(',') if not isinstance(value, yaml.SequenceNode) else [node.value])
    return result


def body_mask(text):
    # Retain offsets while excluding literal code, link destinations and metadata.
    chars = list(text)
    front = FRONT.match(text)
    if front: chars[:front.end()] = ' ' * front.end()
    offset = 0; fence = ''
    for line in text.splitlines(keepends=True):
        marker = re.match(r' {0,3}(`{3,}|~{3,})', line)
        was_fenced = bool(fence)
        if marker:
            if not fence: fence = marker[1]
            elif marker[1][0]==fence[0] and len(marker[1])>=len(fence) and not line[marker.end():].strip(): fence = ''
        if was_fenced or marker: chars[offset:offset+len(line)] = ' '*len(line)
        offset += len(line)
    masked = ''.join(chars)
    return re.sub(r'(`+)[\s\S]*?\1|\]\([^\n)]*\)', lambda match:' '*len(match[0]), masked)


def tags(text):
    values = [match[1] for match in TAG.finditer(body_mask(text))]
    try: values += yaml_tags(frontmatter(text)[1])
    except ValueError: pass  # Invalid metadata remains editable and is never rewritten here.
    result = set()
    for value in values:
        try: result.add(identity(value))
        except ValueError: continue
    return sorted(result)[:100]


def matches_tags(values, selected):
    normalized = {identity(value) for value in values}
    wanted_tags = {identity(value) for value in selected}
    return all(any(tag==wanted or tag.startswith(wanted+'/') for tag in normalized) for wanted in wanted_tags)


def search_terms(query):
    selected = []
    words = []
    for word in query.split():
        if word.startswith('#') and len(word) > 1:
            try: selected.append(identity(word))
            except ValueError as error: raise HTTPException(422, str(error)) from error
        else:
            words.append(word)
    return (' '.join(words) if selected else query), selected


def annotated(row):
    return {**row, 'tags': tags(row['body'])} if row['kind'] == 'note' else row


def page(rows, selected, offset):
    found = []
    scanned = 0
    skipped = 0
    for row in rows:
        scanned += len(row['body'].encode('utf-8'))
        if scanned > SCAN_LIMIT:
            raise HTTPException(422, 'Die Tag-Suche ist zu groß. Bitte mit Text oder einer Sammlung eingrenzen.')
        row = annotated(row)
        if not matches_tags(row['tags'], selected): continue
        if skipped < offset:
            skipped += 1
            continue
        found.append(row)
        if len(found) == 100: break
    return found

