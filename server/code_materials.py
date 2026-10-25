"""Explicit Code references are paginated; a chosen copy captures the complete text."""
import hashlib
from .context import read


def prepare(db, refs, *, destination):
    result = []
    for ref in refs:
        value = ref.model_dump(mode='json')
        content = read(db, value, destination=destination, metadata_only=ref.mode == 'reference')
        row = {**value, 'title': content['title']}
        if ref.mode == 'copy':
            parts = [content['text']]
            offset = content.get('next_offset')
            while offset is not None:
                content = read(db, value, destination=destination, offset=offset)
                parts.append(content['text'])
                following = content.get('next_offset')
                if following is not None and following <= offset:
                    raise RuntimeError('Der Dokumentleser hat die Auswahl nicht fortgesetzt.')
                offset = following
            row['text'] = ''.join(parts)
            row['evidence'] = {**content.get('evidence', {}), 'snapshot_sha256': hashlib.sha256(row['text'].encode()).hexdigest()}
        result.append(row)
    return result
