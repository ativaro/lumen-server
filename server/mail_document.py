"""The formatted mail body and its plain-text alternative share one source."""

from html import escape
from html.parser import HTMLParser
from urllib.parse import urlsplit
import re

CID=re.compile(r"cid:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})@lumen\.invalid")

def image_ids(value):
    return set(re.findall(r'<img src="'+CID.pattern+r'"',value or ""))


class MailDocument(HTMLParser):
    tags = {'p', 'br', 'strong', 'em', 'u', 's', 'a', 'ul', 'ol', 'li',
            'img', 'blockquote', 'pre', 'code', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr'}
    void = {'br', 'hr', 'img'}
    blocks = {'p', 'img', 'blockquote', 'pre', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.html, self.text, self.stack = [], [], []
        self.nodes = 0

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if tag not in self.tags or self.nodes > 10000:
            raise ValueError('Nicht unterstützter Nachrichteninhalt.')
        attributes = ''
        if tag == 'a':
            href = dict(attrs).get('href') or ''
            url = urlsplit(href)
            if url.scheme not in ('http', 'https', 'mailto') or any(ord(c) < 32 for c in href):
                raise ValueError('Ungültige Linkadresse in der Nachricht.')
            if url.scheme in ('http', 'https') and not url.hostname:
                raise ValueError('Ungültige Linkadresse in der Nachricht.')
            attributes = ' href="' + escape(href, quote=True) + '"'
        if tag=='img':
            src=dict(attrs).get('src','')
            if not CID.fullmatch(src):
                raise ValueError('Bilder müssen als geprüfte Anhänge eingefügt werden.')
            alt=dict(attrs).get('alt','Bild')[:300]
            attributes=' src="'+escape(src,quote=True)+'" alt="'+escape(alt,quote=True)+'"'
            self.text.append('[Bild: '+alt+']')
        self.html.append('<' + tag + attributes + '>')
        if tag in self.void:
            self.text.append('\n' if tag == 'br' else '\n\n')
        else:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.void:
            return
        if not self.stack or self.stack.pop() != tag:
            raise ValueError('Ungültige Nachrichtenformatierung.')
        self.html.append('</' + tag + '>')
        if tag in self.blocks:
            self.text.append('\n' if 'li' in self.stack else '\n\n')
        elif tag == 'li' and (not self.text or not self.text[-1].endswith('\n')):
            self.text.append('\n')

    def handle_data(self, data):
        if '\0' in data:
            raise ValueError('Ungültiger Nachrichteninhalt.')
        self.html.append(escape(data))
        self.text.append(data)


def document(value):
    parser = MailDocument()
    parser.feed(value)
    parser.close()
    if parser.stack:
        raise ValueError('Ungültige Nachrichtenformatierung.')
    text = ''.join(parser.text).removesuffix('\n\n')
    if len(text) > 60000:
        raise ValueError('Die Nachricht ist zu lang.')
    return ''.join(parser.html), text
